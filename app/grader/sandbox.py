"""
Sandboxed execution of untrusted Python.

READ THIS BEFORE DEPLOYING. This module runs code written by other people on
your machine. That is the single most dangerous thing this application does,
and how well it's contained depends entirely on which backend is active.

Four backends:

  DisabledRunner     — runs NOTHING. For a deployment that has no safe place
                       to execute code yet (see below). Every run comes back as
                       a grader error, so no trainee is ever marked wrong.

  DockerRunner       — the one to deploy with. Each submission runs in a
                       throwaway container: no network, read-only root
                       filesystem, non-root user, dropped capabilities, capped
                       memory/CPU/PIDs, killed on timeout.

  KubernetesJobRunner — the one to deploy with inside a cluster (the portal).
                       In sandbox_k8s.py, which is part of this file in every
                       sense that matters: one locked-down Job per submission
                       in a walled-off namespace. Read that module's header.

  SubprocessRunner   — for local development only. Runs the code as a child
                       process of the web server, hardened with POSIX resource
                       limits (RLIMIT_CPU / RLIMIT_AS / RLIMIT_NPROC /
                       RLIMIT_FSIZE), a scratch working directory, a scrubbed
                       environment, and a hard wall-clock kill.

WHAT THE SUBPROCESS BACKEND DOES *NOT* PROTECT AGAINST — it runs as your own
user, so submitted code can read any file your user can read (including this
app's database and source), and can open network connections. It stops
runaway CPU, memory exhaustion, fork bombs, and huge file writes. It does NOT
stop a deliberately malicious submission from stealing data. It is fine for
running your own trainees' work on your own laptop; it is NOT fine on a public
server. The app refuses to start in production with this backend unless you
explicitly override it (see config.py).

WHAT THE DOCKER BACKEND STILL DOESN'T GIVE YOU — container isolation is strong
but is not a VM. A kernel exploit escapes it. For a training platform with
known students this is a reasonable trade; if you ever open signups to the
public, move execution to a separate throwaway host that holds no data worth
stealing.
"""

from __future__ import annotations

import json
import os
import re
import resource
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from dataclasses import dataclass


# Cap captured output so a submission that prints in an infinite loop can't
# fill the disk or the database. Generous enough for any real answer.
MAX_OUTPUT_BYTES = 64 * 1024

# Hard ceiling on what the child may WRITE, enforced by the OS via RLIMIT_FSIZE.
#
# This matters more than it looks. Output is captured to files, not pipes.
# Capturing through a pipe seems natural, but communicate() drains the pipe as
# fast as the child fills it, so `while True: print(...)` never blocks on a full
# buffer — it streams hundreds of MB into the GRADER's memory before we ever get
# to truncate it. That's a way to take the server down with a three-line
# submission. Writing to a file instead means the OS kills the child with
# SIGXFSZ the moment it crosses this line, and we read back only the first
# MAX_OUTPUT_BYTES. Bounded memory, bounded disk, and the runaway dies early.
MAX_WRITE_BYTES = 8 * 1024 * 1024


@dataclass
class RunResult:
    stdout: str
    stderr: str
    exit_code: int
    runtime_ms: int
    timed_out: bool
    # Set only when the sandbox itself failed (Docker missing, image absent).
    # Distinguished from student error so nobody is marked wrong for our bug.
    internal_error: str | None = None

    @property
    def ok(self) -> bool:
        return self.exit_code == 0 and not self.timed_out and not self.internal_error


def _truncate(raw: bytes) -> str:
    text = raw[:MAX_OUTPUT_BYTES].decode("utf-8", errors="replace")
    if len(raw) > MAX_OUTPUT_BYTES:
        text += "\n...[output truncated — your program printed more than 64 KB]"
    return text


def _read_capped(path: str) -> str:
    """Read at most MAX_OUTPUT_BYTES + 1 from a capture file, so a large file
    never lands in memory whole."""
    try:
        with open(path, "rb") as fh:
            return _truncate(fh.read(MAX_OUTPUT_BYTES + 1))
    except OSError:
        return ""


# Where the submission is written before it runs: a throwaway temp directory
# under the subprocess backend, a mount point under Docker. Either way the
# path means nothing to the person who wrote the code, and a traceback reading
#   File "/var/folders/c0/8xk16b090q1842psscd8rrxm0000gn/T/grade-4uo443px/solution.py"
# buries the only part that matters — their line number — behind forty
# characters of the grader's plumbing.
_SANDBOX_PATH = re.compile(r'File "[^"]*solution\.py"')


def _tidy_trace(text: str) -> str:
    """Make a traceback about the trainee's code, not about where we put it.

    Cosmetic only, and deliberately narrow: it rewrites the file NAME in
    `File "..."` lines and touches nothing else, so the exception, the message
    and every line number survive exactly as Python produced them.
    """
    return _SANDBOX_PATH.sub('File "your code"', text)


class _OneCaseAtATime:
    """Backends that start a fresh sandbox per test case anyway: running a
    submission's cases is just running each one."""

    def run_many(self, code: str, stdins: list[str], time_limit_sec: float,
                 memory_limit_mb: int) -> list[RunResult]:
        return [self.run(code, stdin, time_limit_sec, memory_limit_mb)
                for stdin in stdins]


# ---------------------------------------------------------------------------
# Local development backend
# ---------------------------------------------------------------------------

class SubprocessRunner(_OneCaseAtATime):
    """Runs the submission as a limited child process. Development only."""

    name = "subprocess"
    safe_for_production = False

    def run(
        self,
        code: str,
        stdin: str,
        time_limit_sec: float,
        memory_limit_mb: int,
    ) -> RunResult:
        workdir = tempfile.mkdtemp(prefix="grade-")
        script = os.path.join(workdir, "solution.py")
        try:
            with open(script, "w", encoding="utf-8") as fh:
                fh.write(code)

            def apply_limits() -> None:
                # CPU seconds — stops a busy loop even if it produces no output.
                # +1 so the wall-clock timeout usually fires first and we can
                # report "timed out" rather than an opaque SIGXCPU kill.
                cpu = int(time_limit_sec) + 1
                resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu))

                # Address space — stops `[0] * 10**12`.
                mem = memory_limit_mb * 1024 * 1024
                try:
                    resource.setrlimit(resource.RLIMIT_AS, (mem, mem))
                except (ValueError, OSError):
                    # macOS enforces RLIMIT_AS inconsistently; the wall-clock
                    # kill and the container backend cover this in production.
                    pass

                # Max bytes any single file can be written to. Also bounds
                # stdout/stderr, since those are files here — see MAX_WRITE_BYTES.
                resource.setrlimit(
                    resource.RLIMIT_FSIZE, (MAX_WRITE_BYTES, MAX_WRITE_BYTES)
                )

                # Process count — stops fork bombs.
                try:
                    resource.setrlimit(resource.RLIMIT_NPROC, (64, 64))
                except (ValueError, OSError):
                    pass

                # No core dumps.
                resource.setrlimit(resource.RLIMIT_CORE, (0, 0))

                # New session, so we can kill the whole process group on timeout
                # and an orphaned grandchild can't survive the reaper.
                os.setsid()

            # Scrubbed environment — don't leak the server's env (which holds
            # SECRET_KEY, database paths, and anything else) into student code.
            env = {
                "PATH": "/usr/bin:/bin",
                "HOME": workdir,
                "LANG": "C.UTF-8",
                "PYTHONIOENCODING": "utf-8",
                "PYTHONDONTWRITEBYTECODE": "1",
                # -I: isolated mode. Ignores PYTHON* env vars and, importantly,
                # keeps the script's directory off sys.path.
            }

            # stdin is a real file too, so the child can't block us on a write.
            in_path = os.path.join(workdir, ".stdin")
            out_path = os.path.join(workdir, ".stdout")
            err_path = os.path.join(workdir, ".stderr")
            with open(in_path, "w", encoding="utf-8") as fh:
                fh.write(stdin)

            started = time.perf_counter()
            timed_out = False
            with open(in_path, "rb") as fin, \
                 open(out_path, "wb") as fout, \
                 open(err_path, "wb") as ferr:
                proc = subprocess.Popen(
                    [sys.executable, "-I", "-B", script],
                    stdin=fin,
                    stdout=fout,
                    stderr=ferr,
                    cwd=workdir,
                    env=env,
                    preexec_fn=apply_limits,
                )
                try:
                    proc.wait(timeout=time_limit_sec)
                except subprocess.TimeoutExpired:
                    timed_out = True
                    # Kill the whole group — the child may have spawned others.
                    try:
                        os.killpg(os.getpgid(proc.pid), 9)
                    except (ProcessLookupError, PermissionError):
                        proc.kill()
                    proc.wait(timeout=5)

            runtime_ms = int((time.perf_counter() - started) * 1000)

            return RunResult(
                stdout=_read_capped(out_path),
                stderr=_tidy_trace(_read_capped(err_path)),
                exit_code=proc.returncode if proc.returncode is not None else -1,
                runtime_ms=runtime_ms,
                timed_out=timed_out,
            )
        finally:
            shutil.rmtree(workdir, ignore_errors=True)


# ---------------------------------------------------------------------------
# Production backend
# ---------------------------------------------------------------------------

# The same pipe hole, one level up. Running `docker run` with
# capture_output=True looks safe because the container has a --memory cap, but
# that caps the CONTAINER, not the grader reading the docker CLI's stdout.
# Measured on a real daemon (Docker 29.5, Colima), `while True: print("x"*10000)`
# with a 3s limit pushed the grader process from 16 MB to 1.2-1.6 GB peak RSS
# and took 14.5-15.3s before _truncate() ever ran. So output is bounded at
# BOTH ends:
#
#   * In the container, the submission does not own the container's stdout.
#     PID 1 is _LAUNCHER (below), which runs the submission with stdout/stderr
#     sent to memfd files capped by RLIMIT_FSIZE, kills it at the time limit,
#     and only then forwards the first MAX_OUTPUT_BYTES+1 of each. Whatever the
#     submission does, the container emits ~130 KB per test case.
#
#   * In the grader, the docker CLI writes to temp files, not pipes, under its
#     own RLIMIT_FSIZE, and we read back with _read_capped(). Even if the first
#     layer were bypassed, memory stays flat and disk stays bounded.
#
# --log-driver=none keeps the daemon from also spooling the stream to disk.

#: First line of the container's stdout. Written by the launcher after the
#: submission is dead; anything before or instead of it means the launcher
#: didn't get to finish.
_STATUS_MARK = b"ROUNDS-SANDBOX-STATUS "

# Runs as PID 1 inside the container, as the same uid as the submission. It
# must be impossible for the submission to talk past it or speak for it:
#
#   * PR_SET_DUMPABLE=0 — without it, a same-uid child can open /proc/1/fd/1
#     and write straight into the container's stdout, around every cap here.
#     (Verified: it can, and after the prctl it gets EACCES.) It also closes
#     ptrace and /proc/1/mem. If the prctl fails we refuse to run.
#   * PID 1 of a pid namespace ignores signals from inside it that it has no
#     handler for, SIGKILL included, so the submission cannot kill it.
#   * kill(-1, SIGKILL) from PID 1 reaches every other process in the
#     container, so a grandchild that setsid()'d away is gone before we read
#     its output back.
#
# The status line is how the grader tells "the sandbox broke" (a grader error,
# NOT SCORED) from "the program failed". It must not be forgeable: if a
# submission could print it, it could turn every wrong answer into an unscored
# one. It can't — it never touches the container's stdout — and its own exit
# code is reported inside the status, never as the container's.
#
# Two modes, one body, so the containment is written once:
#
#   docker      one test case. stdin is the container's; the status line, then
#               the capped stdout, go to stdout; capped stderr to stderr.
#   kubernetes  every test case of a submission in one pod (a pod costs
#               seconds to start). Inputs arrive in PID 1's ENVIRONMENT —
#               readable through /proc/1/environ only by something that can
#               ptrace us, which the non-dumpable flag rules out — so a case
#               never sees another case's input, hidden ones included. Before
#               each case the scratch dir is wiped and every process killed, so
#               no case sees another's leftovers. The pod log merges stdout and
#               stderr, so each case is one base64-framed line.
#
# Limits the launcher sets on the child itself (Kubernetes has no per-pod
# ulimit): RLIMIT_FSIZE on every file it writes, no core dumps, and — where
# the runtime has no per-pod pid cap — RLIMIT_NPROC as a fork-bomb backstop.
_LAUNCHER = r"""
import base64, ctypes, json, os, resource, shutil, signal, socket, subprocess, sys, time
mode, limit, cap = sys.argv[1], float(sys.argv[2]), int(sys.argv[3])
fsize, nproc = int(sys.argv[4]), int(sys.argv[5])
canary = sys.argv[6] if len(sys.argv) > 6 else ""
script = "/sandbox/solution.py"
# Where the program may write. Docker mounts /tmp noexec. Kubernetes can mount
# nothing noexec, so there /tmp stays read-only and the runtime's own /dev/shm
# (noexec, charged to the pod's memory limit) is the only writable place.
scratch = "/tmp" if mode == "docker" else "/dev/shm"
stdout = sys.stdout.buffer

def emit(data):
    stdout.write(data)
    stdout.flush()

def fail(error):
    emit(b"ROUNDS-SANDBOX-STATUS " + json.dumps({"error": error}).encode() + b"\n")
    sys.exit(0)

if ctypes.CDLL(None, use_errno=True).prctl(4, 0, 0, 0, 0) != 0:   # PR_SET_DUMPABLE
    fail("sandbox launcher could not make itself non-dumpable")
if not os.path.isfile(script):
    # Seen on Colima: the daemon can't see the host temp dir, so Docker mounts
    # an empty directory here. Without this the trainee gets "can't find
    # __main__" and is marked wrong for our misconfiguration.
    fail("submission was not mounted into the container (Docker: the daemon "
         "cannot see the grader's temp directory)")

def reachable(addr):
    host, port = addr.rsplit(":", 1)
    try:
        socket.create_connection((host.strip("[]"), int(port)), timeout=1).close()
        return True
    except OSError:
        return False

if mode == "kubernetes":
    # NETWORK GATE. A NetworkPolicy is enforced asynchronously: measured on
    # k3s, a new pod had open network for ~1s before the deny-all applied. So
    # no submission code runs until the canary — the cluster API's service
    # address, reachable from any pod the policy doesn't cover — is refused
    # twice running. If it never is, the CNI isn't enforcing the policy at all,
    # and we refuse to run rather than run with network.
    if not canary:
        fail("no network canary given: cannot confirm the pod is isolated")
    gate_until, blocked = time.monotonic() + 20, 0
    while blocked < 2:
        if time.monotonic() > gate_until:
            fail("network isolation is not in effect: this grading pod can "
                 "still reach " + canary + ". The cluster's CNI is not "
                 "enforcing the deny-all NetworkPolicy.")
        blocked = 0 if reachable(canary) else blocked + 1
        time.sleep(0.1)

env = {"PATH": "/usr/local/bin:/usr/bin:/bin", "LANG": "C.UTF-8",
       "PYTHONIOENCODING": "utf-8", "HOME": scratch, "TMPDIR": scratch}

def limits():
    resource.setrlimit(resource.RLIMIT_FSIZE, (fsize, fsize))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    if nproc:
        resource.setrlimit(resource.RLIMIT_NPROC, (nproc, nproc))

def memfile(name):
    # memfd: not on any mount the program can write to, so it can't be found,
    # swapped, or starved of space by filling the scratch dir. RLIMIT_FSIZE
    # still applies to it (verified).
    return os.fdopen(os.memfd_create(name), "w+b")

def wipe():
    # Directories first: a program can chmod its own dir to 000 so that a
    # plain rmtree can't get in, leaving the next case its files.
    for root, dirs, files in os.walk(scratch):
        for d in dirs:
            try:
                os.chmod(os.path.join(root, d), 0o700)
            except OSError:
                pass
    for name in os.listdir(scratch):
        path = os.path.join(scratch, name)
        try:
            if os.path.isdir(path) and not os.path.islink(path):
                shutil.rmtree(path, ignore_errors=True)
            else:
                os.unlink(path)
        except OSError:
            pass

def run_case(stdin):
    out, err = memfile("stdout"), memfile("stderr")
    started = time.monotonic()
    child = subprocess.Popen([sys.executable, "-I", "-B", script], stdin=stdin,
                             stdout=out, stderr=err, cwd=scratch, env=env,
                             start_new_session=True, preexec_fn=limits)
    timed_out = False
    try:
        child.wait(timeout=limit)
    except subprocess.TimeoutExpired:
        timed_out = True
    ms = int((time.monotonic() - started) * 1000)
    try:
        os.kill(-1, signal.SIGKILL)             # everything but us, escaped or not
    except ProcessLookupError:
        pass                                    # nothing else was left
    child.wait()
    # Orphans are re-parented to us, PID 1. Killed but unreaped they stay
    # in /proc as zombies, and the next case would see them.
    while True:
        try:
            os.waitpid(-1, 0)
        except ChildProcessError:
            break
    out.seek(0); err.seek(0)
    status = {"rc": child.returncode, "timed_out": timed_out, "ms": ms}
    return status, out.read(cap + 1), err.read(cap + 1)

if mode == "docker":
    status, out, err = run_case(None)            # the container's own stdin
    emit(b"ROUNDS-SANDBOX-STATUS " + json.dumps(status).encode() + b"\n" + out)
    sys.stderr.buffer.write(err)
    sys.stderr.buffer.flush()
    sys.exit(0)

cases = []
for i in range(int(os.environ.pop("ROUNDS_CASES"))):
    parts, j = [], 0
    while "ROUNDS_CASE_%d_%d" % (i, j) in os.environ:
        parts.append(os.environ.pop("ROUNDS_CASE_%d_%d" % (i, j)))
        j += 1
    cases.append(base64.b64decode("".join(parts)))
for stdin in cases:
    wipe()
    feed = memfile("stdin")
    feed.write(stdin)
    feed.seek(0)
    status, out, err = run_case(feed)
    feed.close()
    status["out"] = base64.b64encode(out).decode()
    status["err"] = base64.b64encode(err).decode()
    emit(b"ROUNDS-SANDBOX-CASE " + json.dumps(status).encode() + b"\n")
emit(b"ROUNDS-SANDBOX-DONE\n")
"""


def _limit_cli_writes() -> None:
    """preexec_fn for the docker CLI: it writes only to our capture files, so
    cap them. A Go binary ignores SIGXFSZ and gets EFBIG instead."""
    resource.setrlimit(resource.RLIMIT_FSIZE, (MAX_WRITE_BYTES, MAX_WRITE_BYTES))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))


def _split_status(path: str) -> tuple[dict | None, str]:
    """Read the launcher's status line and the capped stdout after it."""
    try:
        with open(path, "rb") as fh:
            first = fh.readline(4096)
            if not first.startswith(_STATUS_MARK):
                return None, _truncate(first + fh.read(MAX_OUTPUT_BYTES + 1))
            try:
                status = json.loads(first[len(_STATUS_MARK):])
            except ValueError:
                status = None
            return status, _truncate(fh.read(MAX_OUTPUT_BYTES + 1))
    except OSError:
        return None, ""


class DockerRunner(_OneCaseAtATime):
    """Runs each submission in a locked-down throwaway container.

    Build the image once on the server:
        docker build -t rounds-grader:latest rounds/grader-image/
    """

    name = "docker"
    safe_for_production = True
    uid = 65534

    def __init__(self, image: str = "rounds-grader:latest", docker_bin: str = "docker"):
        self.image = image
        self.docker_bin = docker_bin

    def available(self) -> tuple[bool, str]:
        """Check the daemon is reachable and the image exists, so we can fail
        with a real explanation instead of marking a trainee wrong."""
        if not shutil.which(self.docker_bin):
            return False, f"'{self.docker_bin}' not found on PATH"
        try:
            probe = subprocess.run(
                [self.docker_bin, "image", "inspect", self.image],
                capture_output=True, timeout=15,
            )
        except (subprocess.TimeoutExpired, OSError) as exc:
            return False, f"docker not responding: {exc}"
        if probe.returncode != 0:
            return False, (
                f"image '{self.image}' missing — build it with: "
                f"docker build -t {self.image} rounds/grader-image/"
            )
        return True, ""

    def run(
        self,
        code: str,
        stdin: str,
        time_limit_sec: float,
        memory_limit_mb: int,
    ) -> RunResult:
        workdir = tempfile.mkdtemp(prefix="grade-")
        script = os.path.join(workdir, "solution.py")
        container = f"grade-{uuid.uuid4().hex[:12]}"
        try:
            with open(script, "w", encoding="utf-8") as fh:
                fh.write(code)
            os.chmod(script, 0o644)

            cmd = [
                self.docker_bin, "run", "--rm", "--interactive",
                "--name", container,

                # No network at all. Nothing to exfiltrate to, nothing to fetch.
                "--network", "none",

                # Resources.
                f"--memory={memory_limit_mb}m",
                f"--memory-swap={memory_limit_mb}m",   # equal => swap disabled
                "--cpus=1.0",
                "--pids-limit=64",                     # fork bombs

                # Privileges.
                "--user", "65534:65534",               # nobody
                "--cap-drop=ALL",
                "--security-opt=no-new-privileges",

                # Filesystem: root is read-only; the only writable spot is a
                # small in-memory scratch dir that vanishes with the container.
                "--read-only",
                "--tmpfs", "/tmp:rw,noexec,nosuid,size=32m",
                # /dev/shm is a second writable tmpfs Docker adds by default
                # (64 MB), outside the /tmp cap. 1 MB still leaves room for
                # multiprocessing's semaphores, the only thing that needs it.
                "--shm-size=1m",

                # Output: any one file the program writes — its captured
                # stdout/stderr included — dies at MAX_WRITE_BYTES, and the
                # daemon keeps no log of the stream. See the note above.
                "--ulimit", f"fsize={MAX_WRITE_BYTES}:{MAX_WRITE_BYTES}",
                "--ulimit", "core=0:0",
                "--log-driver=none",

                # The submission, mounted read-only so it can't rewrite itself.
                "--volume", f"{script}:/sandbox/solution.py:ro",
                "--workdir", "/tmp",

                self.image,
                "python3", "-I", "-B", "-c", _LAUNCHER, "docker",
                str(time_limit_sec), str(MAX_OUTPUT_BYTES),
                str(MAX_WRITE_BYTES), "0",   # --pids-limit covers fork bombs here
            ]

            # stdin, stdout and stderr are all files: nothing the container
            # does can make the grader buffer it in memory.
            in_path = os.path.join(workdir, ".stdin")
            out_path = os.path.join(workdir, ".stdout")
            err_path = os.path.join(workdir, ".stderr")
            with open(in_path, "w", encoding="utf-8") as fh:
                fh.write(stdin)

            started = time.perf_counter()
            backstop_hit = False
            with open(in_path, "rb") as fin, \
                 open(out_path, "wb") as fout, \
                 open(err_path, "wb") as ferr:
                proc = subprocess.Popen(
                    cmd, stdin=fin, stdout=fout, stderr=ferr,
                    preexec_fn=_limit_cli_writes,
                )
                try:
                    # The launcher enforces the real limit in the container;
                    # this only covers a daemon that hangs or is slow to start.
                    proc.wait(timeout=time_limit_sec + 10)
                except subprocess.TimeoutExpired:
                    backstop_hit = True
                    proc.kill()
                    proc.wait(timeout=5)
            rc = proc.returncode
            wall_ms = int((time.perf_counter() - started) * 1000)

            status, out = _split_status(out_path)
            err = _read_capped(err_path)

            if status is None:
                # The launcher never reported, so the container did not run to
                # completion. Make sure it is gone, then say why.
                subprocess.run([self.docker_bin, "kill", container],
                               capture_output=True, timeout=15)
                if backstop_hit:
                    return RunResult(out, "", -1, wall_ms, timed_out=True)
                if rc == 137:
                    # The whole container was OOM-killed, launcher and all.
                    return RunResult(out, "Killed - exceeded the memory limit.",
                                     rc, wall_ms, False)
                # 125: docker itself failed; 126/127: it couldn't start the
                # command. Neither is the trainee's doing.
                return RunResult("", "", rc if rc is not None else -1, wall_ms,
                                 False, internal_error=err.strip()
                                 or f"docker exited {rc} without running the submission")

            if status.get("error"):
                return RunResult("", "", -1, wall_ms, False,
                                 internal_error=status["error"])

            code_rc = status["rc"]
            if code_rc == -9 and not status["timed_out"]:
                # SIGKILL that wasn't ours: the memory cgroup's OOM killer.
                err = err or "Killed - exceeded the memory limit."
            elif code_rc == -25:
                err = err or "Killed - wrote more than the output limit."

            return RunResult(
                stdout=out,
                stderr=_tidy_trace(err),
                exit_code=code_rc,
                runtime_ms=status.get("ms", wall_ms),
                timed_out=bool(status["timed_out"]),
            )
        except OSError as exc:
            return RunResult("", "", -1, 0, False, internal_error=str(exc))
        finally:
            shutil.rmtree(workdir, ignore_errors=True)


# ---------------------------------------------------------------------------
# No backend at all
# ---------------------------------------------------------------------------

class DisabledRunner(_OneCaseAtATime):
    """Executes nothing, ever. For a deployment with no safe sandbox yet.

    WHY THIS EXISTS. Inside the training portal's Kubernetes cluster there is,
    today, nowhere safe to run a submission: the pods have no Docker daemon,
    and the alternatives (a job per submission, gVisor) are a decision for the
    team that has not been made. Without this backend the only choices were:

      * SANDBOX_BACKEND=docker  — the app (correctly) refuses to start in prod
                                  without a working daemon, so the pod crash-
                                  loops and every deploy fails;
      * SANDBOX_BACKEND=subprocess with ALLOW_UNSAFE_SANDBOX_IN_PROD — runs
                                  trainees' code as the web server, with the
                                  database credentials in its environment.

    The first blocks everything else (sign-in, the portal button, cohorts)
    behind the one unsolved problem. The second is unacceptable. This is the
    third option: deploy everything EXCEPT execution, and say so plainly.

    It is safe for production in the only sense that matters — it cannot run
    untrusted code because it cannot run any code. Submissions are still
    saved, so nobody loses work; they are recorded as grader errors, which the
    UI already presents as "not your fault, not scored".
    """

    name = "disabled"
    safe_for_production = True

    #: Shown to trainees (dry runs) and recorded on submissions.
    MESSAGE = (
        "Grading isn't switched on for this site yet. Your code can be written "
        "and submitted, but it won't be run or scored until it is."
    )

    def run(
        self,
        code: str,
        stdin: str,
        time_limit_sec: float,
        memory_limit_mb: int,
    ) -> RunResult:
        return RunResult("", "", -1, 0, False, internal_error=self.MESSAGE)


def get_runner(backend: str):
    if backend == "docker":
        return DockerRunner()
    if backend == "kubernetes":
        # Its own module: the API plumbing is long, and none of it is needed by
        # the other backends. The pod spec in it is as security-critical as
        # anything in this file.
        from app.config import settings
        from .sandbox_k8s import KubernetesJobRunner
        return KubernetesJobRunner(
            namespace=settings.k8s_namespace,
            image=settings.k8s_grader_image,
            api_url=settings.k8s_api_url,
            runtime_class=settings.k8s_runtime_class,
        )
    if backend == "subprocess":
        return SubprocessRunner()
    if backend == "disabled":
        return DisabledRunner()
    raise ValueError(
        f"unknown sandbox backend: {backend!r} "
        "(use 'docker', 'kubernetes', 'subprocess' or 'disabled')"
    )

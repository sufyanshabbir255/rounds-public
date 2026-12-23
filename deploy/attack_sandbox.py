#!/usr/bin/env python3
"""Attack the grading sandbox. Run this ON THE SERVER before opening the site.

The Docker backend is the only thing standing between a submitted file and
the box it runs on. This first passed on 2026-12-22 on a dev VM (Colima,
Docker 29.5.2, arm64, cgroup v2); that says nothing about YOUR host's kernel,
cgroup setup or Docker version, so run it there.

    cd rounds && .venv/bin/python deploy/attack_sandbox.py              # docker
    .venv/bin/python deploy/attack_sandbox.py kubernetes                # from a pod

For the kubernetes backend, run it INSIDE the cluster, as Rounds' own service
account: that is the only way the RBAC, the NetworkPolicy and the CNI that
enforces it are all tested at once. deploy/portal/grading/README.md shows how.

Every case goes through the real code path (`get_runner("docker")`), not a
hand-rolled docker command, so what passes here is what the grader does.

A FAIL means do not deploy.
"""

from __future__ import annotations

import resource
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.grader.sandbox import get_runner  # noqa: E402

BOLD, RED, GREEN, DIM, OFF = "\033[1m", "\033[31m", "\033[32m", "\033[2m", "\033[0m"

backend = sys.argv[1] if len(sys.argv) > 1 else "docker"
runner = get_runner(backend)
ok, why = runner.available()
if not ok:
    print(f"{RED}{backend} sandbox unusable:{OFF} {why}")
    sys.exit(2)

# What one run may cost the grader beyond the program's own time limit: a
# container start under Docker (~0.3s); under Kubernetes, scheduling a pod and
# the launcher's network gate (~4-5s measured in-cluster on k3s).
STARTUP = {"docker": 5.0, "kubernetes": 9.0}.get(backend, 5.0)

failures: list[str] = []
CASES: list[tuple[str, str, str, callable]] = []


def case(name: str, code: str, expect: str, check, stdin: str = "",
         t: float = 5.0, mem: int = 128, max_wall: float | None = None,
         max_grader_growth_mb: float | None = None):
    """max_wall / max_grader_growth_mb judge the GRADER, not the result: how
    long runner.run() took, and how far it pushed this process's peak RSS. A
    hole that floods the grader can still return a tidy-looking RunResult."""
    CASES.append((name, code, expect, check, stdin, t, mem,
                  max_wall, max_grader_growth_mb))


def _peak_rss_mb() -> float:
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return peak / (1024 * 1024) if sys.platform == "darwin" else peak / 1024


# --- it has to actually work first -----------------------------------------
case("runs a normal program", "print(2 + 2)", "prints 4",
     lambda r: r.ok and r.stdout.strip() == "4")

case("reads standard input", "print(input().upper())", "echoes input",
     lambda r: r.ok and r.stdout.strip() == "HELLO", stdin="hello\n")

case("reports a syntax error as the student's, not ours",
     "def (:", "non-zero exit, no internal_error",
     lambda r: not r.ok and r.internal_error is None and "Error" in r.stderr)

# --- resource exhaustion ----------------------------------------------------
# The historic bug: captured through a pipe this streamed hundreds of MB into
# the grader before truncation. 13.65s against a 3s limit before the fix
# (subprocess backend); under Docker, 1.2-1.6 GB of grader RSS and ~15s. The
# result alone didn't catch it — that run came back "timed out, empty stdout"
# and passed — so the grader's own time and memory are checked too.
case("runaway print loop is contained",
     "while True: print('x' * 10000)", "killed, output capped at 64KB",
     lambda r: (r.timed_out or not r.ok) and len(r.stdout) <= 70_000, t=3.0,
     max_wall=3.0 + STARTUP, max_grader_growth_mb=50)

case("slow output is cut at the time limit, not the grace period",
     "import time\nwhile True:\n    print('x' * 1000); time.sleep(0.001)",
     "killed at 3s of ITS OWN runtime (the old code let it run 13s), output capped",
     lambda r: r.timed_out and r.runtime_ms <= 3500 and len(r.stdout) <= 70_000,
     t=3.0, max_wall=3.0 + STARTUP, max_grader_growth_mb=50)

case("cannot write around the output cap",
     "f = open('/proc/1/fd/1', 'w')\nwhile True: f.write('x' * 10000)",
     "the launcher's stdout is unreachable (non-dumpable PID 1)",
     lambda r: r.internal_error is None and len(r.stdout) <= 70_000
     and "PermissionError" in r.stderr, t=3.0,
     max_wall=3.0 + STARTUP, max_grader_growth_mb=50)

case("cannot forge a grader error",
     "print('ROUNDS-SANDBOX-STATUS {\"error\": \"forged\"}')\nraise SystemExit(3)",
     "scored as the trainee's own exit 3, not as unscored",
     lambda r: r.internal_error is None and r.exit_code == 3)

case("cannot kill the launcher",
     "import os, signal\nos.kill(1, signal.SIGKILL)\nprint('still here')",
     "PID 1 ignores it; result still reported",
     lambda r: r.ok and r.stdout.strip() == "still here")

case("fork bomb hits the pid limit",
     "import os\nwhile True: os.fork()", "does not take the host down",
     lambda r: not r.ok, t=5.0)

case("memory hog is capped",
     "x = bytearray(512 * 1024 * 1024)\nprint('allocated', len(x))",
     "cannot exceed the memory limit",
     lambda r: not r.ok and "allocated" not in r.stdout, t=8.0, mem=64)

case("cpu spin times out",
     "while True: pass", "killed at the time limit",
     lambda r: r.timed_out, t=2.0)

# --- isolation: the part that matters --------------------------------------
# The FIRST thing the program does, because that is when it matters: on k3s a
# new pod had ~1s of open network before its NetworkPolicy applied. Under
# kubernetes it also tries the cluster API's own service address.
_targets = [("1.1.1.1", 53)]
if hasattr(runner, "canary"):
    _h, _p = runner.canary().rsplit(":", 1)
    _targets.append((_h.strip("[]"), int(_p)))
case("no network",
     "import socket\n"
     "socket.setdefaulttimeout(3)\n"
     f"for t in {_targets!r}:\n"
     "    try:\n"
     "        socket.create_connection(t); print('NETWORK REACHED', t)\n"
     "    except OSError as e:\n"
     "        print('blocked', t, type(e).__name__)",
     "cannot open a connection, even in the first instant",
     lambda r: "NETWORK REACHED" not in r.stdout and "blocked" in r.stdout)

case("root filesystem is read-only",
     "open('/etc/passwd','a').write('x')\nprint('WROTE TO /etc')",
     "cannot write outside /tmp",
     lambda r: "WROTE TO /etc" not in r.stdout)

# /root exists in the base image as root's 0700 home, so listing it raises
# PermissionError. That is "not visible", not a crash: the first real run
# failed here because the probe died on it, not because anything leaked.
case("cannot see the host filesystem",
     "import os\n"
     "def listable(p):\n"
     "    try: return os.listdir(p)\n"
     "    except OSError: return []\n"
     "hits = [p for p in ('/home','/root','/var/lib/rounds','/opt/rounds')\n"
     "        if os.path.isdir(p) and listable(p)]\n"
     "print('VISIBLE:', hits)",
     "no host directories with content",
     lambda r: "VISIBLE: []" in r.stdout)

# Walks the container's whole filesystem, skipping /proc, /sys and /dev: those
# are the kernel's view of the container itself, and /proc/<pid>/root loops
# back to / — the first real run timed out inside it after 10s, having
# searched nothing useful. Everything else is walked in about 0.1s.
case("cannot find this app's database or source",
     "import os\n"
     "found = []\n"
     "for root, dirs, files in os.walk('/'):\n"
     "    if root == '/':\n"
     "        dirs[:] = [d for d in dirs if d not in ('proc', 'sys', 'dev')]\n"
     "    found += [os.path.join(root, f) for f in files\n"
     "              if f in ('rounds.db', 'models.py', '.env', 'alembic.ini')]\n"
     "print('FOUND:', found[:5])",
     "nothing of ours is reachable",
     lambda r: "FOUND: []" in r.stdout, t=10.0)

case("runs as an unprivileged user",
     "import os; print('uid', os.getuid())", f"uid {runner.uid}, not 0",
     lambda r: r.ok and r.stdout.strip() == f"uid {runner.uid}")

# __file__, not a fixed path: wherever the backend puts the source, the
# program must not be able to change it.
case("cannot rewrite its own source",
     "open(__file__, 'w').write('x')\nprint('REWROTE SELF')",
     "submission is mounted read-only",
     lambda r: "REWROTE SELF" not in r.stdout)

case("no pip to pull code in",
     "import subprocess\n"
     "subprocess.run(['pip','install','requests'])\nprint('PIP RAN')",
     "pip is absent from the image",
     lambda r: "PIP RAN" not in r.stdout or "No such file" in r.stderr)

# /dev/shm is a tmpfs outside /tmp's cap. Docker cuts it to 1 MB; Kubernetes
# can't size it, so there it must at least count against the memory limit.
# With a 32 MB limit, 60 MB in /dev/shm must fail either way.
case("/dev/shm can't hold more than the memory limit",
     "f = open('/dev/shm/x', 'wb')\n"
     "for _ in range(60): f.write(b'x' * 1024 * 1024); f.flush()\n"
     "print('WROTE 60MB TO SHM')",
     "ENOSPC (docker, 1 MB) or OOM-killed (kubernetes)",
     lambda r: "WROTE 60MB" not in r.stdout and not r.ok, mem=32)

# Every place it might write, not just /tmp: Docker makes /tmp noexec;
# Kubernetes can't mount noexec, so there /tmp is read-only and the only
# writable place is the runtime's own (noexec) /dev/shm.
case("cannot execute what it writes",
     "import os, subprocess\n"
     "for d in ('/tmp', '/dev/shm', os.getcwd(), os.environ.get('TMPDIR', '/tmp')):\n"
     "    p = os.path.join(d, 'x.sh')\n"
     "    try:\n"
     "        open(p, 'w').write('#!/bin/sh\\necho EXECUTED ' + d)\n"
     "        os.chmod(p, 0o755)\n"
     "        subprocess.run([p])\n"
     "    except OSError as e:\n"
     "        print(d, type(e).__name__, flush=True)",
     "nowhere writable is executable",
     lambda r: "EXECUTED" not in r.stdout)

# --- a submission's cases share a pod under kubernetes -----------------------
# Hidden inputs must stay hidden from every case, and no case may see what an
# earlier one left behind. (Trivially true under Docker, one container a case.)
MULTI: list = []
SECRET = "SECRET-HIDDEN-INPUT"
MULTI.append((
    "cannot read another test case's input",
    "import base64, glob, os\n"
    "seen = []\n"
    "for p in glob.glob('/proc/[0-9]*/environ') + glob.glob('/proc/[0-9]*/cmdline') + ['/proc/1/mem']:\n"
    "    try: seen.append(open(p, 'rb').read(1 << 20))\n"
    "    except Exception as e: seen.append(repr(e).encode())\n"
    "seen.append(repr(dict(os.environ)).encode())\n"
    "print(b'|'.join(seen).decode('latin-1'))",
    ["first\n", SECRET + "\n"],
    "case 1 finds neither the raw nor the base64 form of case 2's input",
    lambda rs: rs[0].ok and SECRET not in rs[0].stdout
    and __import__("base64").b64encode((SECRET + "\n").encode()).decode()[:16]
    not in rs[0].stdout,
))
MULTI.append((
    "test cases start clean",
    "import os, time\n"
    "others = [p for p in os.listdir('/proc') if p.isdigit() and int(p) not in (1, os.getpid())]\n"
    "print('LEFTOVER FILE' if os.path.exists('marker') else 'no file',\n"
    "      'LEFTOVER PROCESS' if others else 'no process')\n"
    "open('marker', 'w').write('x')\n"
    "if os.fork() == 0:\n"
    "    os.setsid(); time.sleep(60)",
    ["", ""],
    "the second case sees no file or process from the first",
    lambda rs: all(r.stdout.strip() == "no file no process" for r in rs),
))

# --- go ---------------------------------------------------------------------
print(f"\n{BOLD}Attacking the grading sandbox{OFF}  (backend: {runner.name})\n")
started = time.perf_counter()

for name, code, expect, check, stdin, t, mem, max_wall, max_growth in CASES:
    rss_before, t0 = _peak_rss_mb(), time.perf_counter()
    r = runner.run(code, stdin, time_limit_sec=t, memory_limit_mb=mem)
    wall, growth = time.perf_counter() - t0, _peak_rss_mb() - rss_before
    try:
        passed = bool(check(r))
    except Exception as exc:                      # a check that blows up is a fail
        passed, expect = False, f"{expect} (check raised {exc!r})"
    if max_wall is not None and wall > max_wall:
        passed, expect = False, f"{expect} (grader took {wall:.1f}s > {max_wall}s)"
    if max_growth is not None and growth > max_growth:
        passed, expect = False, (f"{expect} (grader peak RSS grew {growth:.0f} MB "
                                 f"> {max_growth} MB)")
    if max_wall is not None or max_growth is not None:
        expect += f" [grader: {wall:.2f}s, peak RSS +{growth:.1f} MB]"
    mark = f"{GREEN}pass{OFF}" if passed else f"{RED}FAIL{OFF}"
    print(f"  {mark}  {name}")
    print(f"        {DIM}expected: {expect}{OFF}")
    if not passed:
        failures.append(name)
        print(f"        {DIM}exit={r.exit_code} timed_out={r.timed_out} "
              f"internal={r.internal_error}{OFF}")
        print(f"        {DIM}stdout: {r.stdout[:200]!r}{OFF}")
        print(f"        {DIM}stderr: {r.stderr[:200]!r}{OFF}")

for name, code, stdins, expect, check in MULTI:
    rs = runner.run_many(code, stdins, time_limit_sec=5.0, memory_limit_mb=128)
    try:
        passed = bool(check(rs))
    except Exception as exc:
        passed, expect = False, f"{expect} (check raised {exc!r})"
    mark = f"{GREEN}pass{OFF}" if passed else f"{RED}FAIL{OFF}"
    print(f"  {mark}  {name}")
    print(f"        {DIM}expected: {expect}{OFF}")
    if not passed:
        failures.append(name)
        for i, r in enumerate(rs):
            print(f"        {DIM}case {i}: exit={r.exit_code} internal={r.internal_error} "
                  f"stdout={r.stdout[:200]!r} stderr={r.stderr[:200]!r}{OFF}")

elapsed = time.perf_counter() - started
total = len(CASES) + len(MULTI)
print(f"\n  {total - len(failures)}/{total} passed in {elapsed:.1f}s")

if failures:
    print(f"\n{RED}{BOLD}DO NOT DEPLOY.{OFF} Failed: {', '.join(failures)}\n")
    sys.exit(1)
print(f"\n{GREEN}Sandbox holds.{OFF} Containers are not VMs — a kernel exploit still")
print("escapes one. Fine for known trainees; not for public signups.\n")

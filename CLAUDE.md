# Rounds — working context

A training platform with automated grading: trainees log in, read a challenge, submit
code, and are graded against hidden test cases. Results are kept per batch, for as long
as the database survives. FastAPI + SQLite + Jinja, server-rendered, **no build step**.

**The site executes code written by other people.** That is the risky part of running it
and the thing to be most careful about. See `README.md` for deployment and
`deploy/README.md` for the runbook.

## The course it teaches from

Rounds does not contain the course. `seed.py` imports it from elsewhere — `topics/`,
`challenges/` and `solutions/` — generating each test case by **running the answer key**.
That path is the `COURSE_ROOT` setting in `.env` (currently the Python course inside
`fullstack-training`). It used to be "the directory above me", which stopped being true
when this repo was split out.

**A wrong `COURSE_ROOT` fails quietly** — the seeder globs for topic files, finds none,
and imports nothing. A successful-looking run against an empty course.

Re-run the seeder after a topic is added. It is safe to re-run; rows are updated.

## Hard-won rules

- **The sandbox is the security-critical code**: `app/grader/sandbox.py` and
  `app/grader/sandbox_k8s.py`. Read both headers before changing anything in either. **The
  Docker backend was first executed 2026-12-22**, on Colima (Docker 29.5.2, linux/arm64,
  cgroup v2) on a Mac. `deploy/attack_sandbox.py` (22 attacks) passes there. That is a real daemon but **not the production host**: run it again
  on whatever box will actually grade before trusting containment there.
- **Capturing a sandboxed program's stdout through a pipe is a memory-exhaustion hole.**
  `communicate()` drains the pipe as fast as the child fills it, so `while True: print(...)`
  streams hundreds of MB into the grader before truncation runs. Output goes to **files**
  bounded by `RLIMIT_FSIZE` instead. Found by attack-testing: 13.65s against a 3s limit
  before the fix, 0.08s after.
- **The Docker backend had the same hole one level up.** The container's `--memory` caps
  the container, not the grader reading the docker CLI's stdout pipe. Measured: grader RSS
  16 MB → 1.2–1.6 GB, ~15s for a 3s limit. Now bounded at both ends. In the container, PID 1
  is a launcher (`_LAUNCHER`) that sends the program's output to `RLIMIT_FSIZE`-capped
  memfd files, enforces the time limit itself (before, only the CLI's `t+10` timeout did),
  and forwards 64 KB. In the grader, the CLI writes to capped files. After the fix: +0 MB,
  0.3s. The attack suite checks the grader's own time and RSS, because the old suite
  **passed** the vulnerable code: it only looked at the `RunResult`.
- **The launcher must stay non-dumpable** (`prctl(PR_SET_DUMPABLE, 0)`). Without it, the
  same-uid submission can open `/proc/1/fd/1` and write around every cap (verified). Its
  status line is the only way to raise `internal_error` (unscored), so it must never be
  forgeable by the submission. Never report the program's exit code as the container's.
- **The portal cluster grades with `SANDBOX_BACKEND=kubernetes`**: one Job per submission
  in the `rounds-grading` namespace, built and proven 2026-12-22 on the local k3s mirror.
  It passed 22/22 run **in-cluster as Rounds' service account**. Not yet on the portal's
  own cluster: `deploy/portal/grading/README.md` is the runbook and its step 4 is the gate.
  All of a submission's cases share one pod, so the launcher wipes `/dev/shm`, kills and
  **reaps** every process between cases. Without reaping, orphans re-parented to PID 1
  stayed as zombies the next case could see (found by the suite). Hidden inputs travel in
  PID 1's environment, which the non-dumpable flag keeps unreadable.
- **NetworkPolicy is enforced asynchronously, so the launcher gates on it.** Measured on
  k3s: a new pod had ~1s of open network, enough to reach the internet and the cluster
  API, before `deny-all` applied. No submission code runs until the API's service address
  is refused twice running. A CNI that never enforces policies makes every run a grader
  error, never a leak. Never remove the gate to save the second it costs.
- **Kubernetes can't express `noexec`, `ulimit` or a per-pod pid cap.** So there `/tmp` is
  read-only and `/dev/shm` (the runtime's own, `noexec`) is the only writable place; the
  launcher sets `RLIMIT_FSIZE`/`CORE` itself; and `RLIMIT_NPROC` on the dedicated uid
  61000 stands in for `podPidsLimit`. That only works if nothing else on a node runs as
  61000.
- **Grading calls `run_many()`, never `run()` in a loop.** It sends a submission's whole
  test list at once so the Kubernetes backend can use one pod. The dry run passes only the
  **visible** cases, so hidden inputs never leave the server for a dry run.
- **The Docker daemon must be able to see the grader's temp dir.** The submission is
  bind-mounted from `tempfile.mkdtemp()`. On Colima, macOS's `/var/folders` isn't shared, so
  Docker mounts an empty directory. That used to mark every trainee wrong ("can't find
  `__main__`"); now it is a grader error. Locally, set `TMPDIR` to a path under `$HOME`.
- **Alembic owns the schema.** `create_all()` is gone; keeping both would give two sources
  of truth. `init_db()` runs `alembic upgrade head`, so no deploy can leave the schema
  behind. The old workaround — delete the database and re-seed — **destroyed real trainee
  data once**. Never do it. `render_as_batch=True` in `migrations/env.py` is load-bearing:
  SQLite's `ALTER TABLE` can add a column and almost nothing else.
- **Authorship signals** (`app/authorship.py`) record how a submission was written —
  pastes, keystrokes, time, peer similarity. They report observations, **never a verdict**:
  AI-written code cannot be reliably detected. Read its header before extending it.
- **Authorship signals are instructor-only.** Trainees are TOLD their work is measured, on
  the challenge page, but never shown the readout: someone who reads "80% pasted" retypes
  it by hand and resubmits, and the evidence is gone before review. Disclosure yes,
  scoreboard no.
- **Pasting is blocked by default** (`Challenge.allow_paste`, opt-in per challenge). The
  blocked attempt is recorded — **count and size only, never the clipboard contents** — and
  a blocked paste followed by hand-typing roughly the same number of characters is flagged.
- **Proctoring is flag-only.** The editor knows the trainee LEFT, never where they went, so
  a second screen defeats it. `Challenge.assessment_mode` (off by default) makes the count
  visible for a real test. Nothing auto-disqualifies or discards work.
- **Folding makes the code textarea a VIEW.** While a fold is shut the textarea holds less
  than the trainee wrote, and `fullText` in `editor.js` holds all of it. Two rails keep that
  off the submission path: every edit path calls `ensureWhole()` first, and submit/run read
  the full text (submit unfolds synchronously, run uses `fullValue()`). **A new edit path or
  a new reader of `textarea.value` must extend one of those**, or a trainee submits code
  with the folded lines missing.
- **Alembic must not silence the app's loggers.** `init_db()` runs migrations inside the
  web server, and `fileConfig()`'s default `disable_existing_loggers=True` then mutes
  uvicorn and every app logger for the life of the process. `migrations/env.py` passes
  `False`. Found when a pod's `kubectl logs` stopped at the last migration line.
- **Startup checks the configuration before it touches the database.** Every
  "REFUSING TO START" guard in `main.py` runs before `init_db()`, so a misconfigured pod
  never migrates a production schema on its way to crashing. Keep new guards above it.
- **`SANDBOX_BACKEND=disabled` runs nothing.** It exists so Rounds can deploy where there
  is no safe sandbox yet (the portal cluster, until its grading runbook is done) without
  either crash-looping or running code unsafely. Never "fix" a missing sandbox with `subprocess` +
  `ALLOW_UNSAFE_SANDBOX_IN_PROD`.
- **Grading is exact-match**, modulo trailing whitespace. `74.0` fails where `74.00` was
  asked — deliberately.
- **A challenge whose output isn't deterministic can't be auto-graded.** The seeder runs
  each answer key twice and refuses to author a test case if the runs differ. This caught
  the course's challenges 04 (`id()` addresses) and 08 (wall-clock timings).
- **The product never names another platform.** Rounds describes formats on its own terms
  ("standard input", "automated graders"). Naming a competitor in your own UI reads as a
  clone and sends trainees elsewhere. This covers anything that renders in the app —
  including seeded challenge text and answer-key docstrings.
- **Verify motion by sampling values, not by inspecting the transition.** `getAnimations()`
  will report a duration and easing for a property the browser is interpolating
  *discretely*. Three rounds of "make it slower" went into a fold that had never animated.

## Local development

`DEV_LOGIN_ANY_PASSWORD=true` means any password opens any account. The app **refuses to
boot** with that set in prod, and there is no override. Same for the subprocess sandbox
backend, which runs submitted code as the web server's own user.

```bash
./start.sh                                    # dev server
.venv/bin/python seed.py --admin you@...      # import the course
.venv/bin/python manage.py users              # admin CLI
```

## Known gaps before this goes live

- **Both sandboxes are proven only on dev infrastructure** (Docker on Colima, 22/22;
  Kubernetes on a local k3s mirror, 22/22 in-cluster). Hard gate: `deploy/attack_sandbox.py`
  must pass on the real grading host or cluster itself.
- **Kubernetes grading adds 3–7s per submission** (pod start + network gate), against
  ~0.3s under Docker. Fine for this class size; a pool of warm pods would be the fix.
- **The portal cluster has no per-pod pid limit decided** (`podPidsLimit`), and no gVisor.
  Both are node-level decisions for the portal team; `K8S_RUNTIME_CLASS` is ready for the
  second.
- **"Build a calculator" fails its own answer key** under every backend. That's content,
  not grading. Fix the challenge or its test before assigning it.
- **No rate limiting on login.** The 12/min limiter covers submissions only. Password
  guessing is unbounded, and argon2 being slow makes it a cheap CPU burn too.
- **No CSRF tokens.** Defence rests entirely on `samesite=lax`.
- **Backups are a script, not a schedule.** No bucket, no cron.
- **`seed.py` allows one challenge per topic** — it queries by `topic_id` and takes
  `.first()`, takes `solutions[0]`, and derives difficulty from the topic number, so
  `Difficulty.hard` is never assigned. The course's `practice-*` challenges cannot be
  imported until that changes.

# Rounds

A training platform with automated grading: trainees log in, read a challenge, submit
code, and get auto-graded against hidden test cases. You track every trainee,
batch by batch, for as long as you keep the database.

Named for teaching rounds — where a senior clinician walks trainees through real
cases and questions them on the spot.

Built with FastAPI + SQLite + server-rendered templates. No build step, no
node_modules, one language end to end — you can show the class the code running
the site they're using.

---

## How to sign in

While `DEV_LOGIN_ANY_PASSWORD=true`, the login page lists every account with a
one-click **Sign in** button, and any password works for any of them. You never
need to remember a credential locally.

Note the account still has to **exist** — dev mode relaxes the password check,
it doesn't create people. To make yourself an instructor account:

```bash
rounds/.venv/bin/python rounds/manage.py create-admin you@example.com "Your Name"
```

To see who exists:

```bash
rounds/.venv/bin/python rounds/manage.py users
```

## The admin CLI (`manage.py`)

For the things a web page can't do — chiefly creating the first instructor,
when there's nobody to log in as yet.

| Command | What it does |
|---|---|
| `manage.py users` | every account, with role, batch count and submission count |
| `manage.py batches` | every batch and its admin URL |
| `manage.py create-admin EMAIL "Name"` | new instructor account (`--password` to set one) |
| `manage.py reset-password EMAIL` | new password for someone locked out |
| `manage.py promote EMAIL` | make an existing account an instructor |
| `manage.py demote EMAIL` | back to trainee (refuses on the last instructor) |

## Where the instructor pages are

Everything is under `/admin`, which is also where you land when you sign in as
an instructor.

| Page | What it's for |
|---|---|
| `/admin` | all batches, overall counts, create a batch |
| `/admin/batch/<slug>` | **the main one** — results grid, add trainees, assign challenges |
| `/admin/content` | topics and challenges, add new ones |
| `/admin/challenge/<id>/tests` | test cases, and verify the answer key against them |
| `/admin/trainee/<id>` | one person's full history across every batch |

## Creating trainee accounts and temporary passwords

You don't set passwords by hand. On `/admin/batch/<slug>` there's an **Add
trainees** box — paste one per line:

```
Ali Khan, ali@example.com
Sara Ahmed, sara@example.com
```

Submitting it creates each account with a generated temporary password and shows
them **once**, on the next screen, in a table you can copy. They're stored hashed
and cannot be recovered afterwards — only reset, via the **Reset password** link
next to each trainee, or `manage.py reset-password`.

Each person is forced to choose their own password at first sign-in (except in
dev mode, where that prompt is skipped).

Anyone who already has an account from a previous batch is **enrolled** rather
than duplicated, so their history follows them and they keep their password.

## Status: local development

Currently built for running on your own machine while the design and feature set
settle. `DEV_LOGIN_ANY_PASSWORD=true` in `.env` means **any password opens any
account**, so you can hop between the instructor and each trainee to check a
page without juggling credentials. The app refuses to boot if that is ever set
with `ENVIRONMENT=prod`, and there is deliberately no override for it.

Two things to sort out before this goes anywhere public — both noted in the
deployment section below: the Docker sandbox, and database migrations.

## Quick start (local)

```bash
rounds/start.sh
```

First run creates the virtualenv and installs dependencies. Then seed the
database from the course files already in this repo:

```bash
rounds/.venv/bin/python rounds/seed.py --admin you@example.com
```

That imports all ten topics and challenges, generates a test case for each by
**running the answer key** and recording what it really prints, and creates your
instructor account (it prints a temporary password once — you'll be asked to
change it at first sign-in).

Then open http://127.0.0.1:8000.

---

## How you'll actually use it

1. **Create a batch** — `/admin` → "New batch". One per cohort.
2. **Add trainees** — paste `Full Name, email@example.com`, one per line.
   Temporary passwords are shown once; each person picks their own at sign-in.
   Someone who took an earlier batch keeps one account and one history.
3. **Assign challenges** — from the batch page. **Only assigned challenges are
   visible to that batch**, which is what keeps the course's no-forward-references
   rule true per cohort: a batch three topics in cannot open topic 09's challenge.
4. **After each call**, assign the new challenge. Trainees submit from home.
5. **Before the next call**, open the batch page. The results grid is every
   trainee × every challenge, colour-coded, and each cell links to the actual
   submission — including the failed attempts, which is usually where you see how
   someone got there.
6. **Archive the batch** when it ends. Nothing is deleted; it just stops
   accepting submissions and drops out of the default view. Eight batches later
   you can still open batch 1 and see exactly the same grid.

### Authoring a new challenge

`/admin/content` → "+ Challenge" on the relevant topic. Write the statement in
markdown, then add test cases.

**Fill in the reference solution**, even though no trainee ever sees it. The
tests page can then run it against your own test cases and tell you whether they
agree. That check matters more than it sounds: a test case whose expected output
is subtly wrong marks *every correct trainee* wrong, and you'd only find out when
somebody complains. It's the site's version of the course's own `verify.sh` rule.

Mark tests **hidden** to grade against them without showing the input or the
expected output — otherwise a trainee can hardcode the sample and pass.

### Authorship signals

Every submission records how it was written: keystrokes, paste count and size,
active editing time, time from opening the page to submitting, and similarity to
other trainees' submissions. It shows on the submission page under "How this was
written".

**It does not detect AI, and does not claim to.** AI-written code cannot be
reliably identified — detectors have high false-positive rates and clean
idiomatic code from a strong trainee is indistinguishable from model output. So
nothing here returns a verdict. `review_suggested` means "worth asking about",
and only fires when at least two independent observations line up.

Two limits worth knowing before you raise it with anyone:

1. **It is client-side.** A trainee who opens devtools can fake every number, or
   disable JavaScript and send none (which shows as "no editor telemetry", not as
   innocence). The peer-similarity check is the one signal computed entirely
   server-side, so it is the hardest to game — though renaming variables does
   measurably lower it.
2. **Pasting is not cheating.** People paste from their own editor, from a
   previous attempt, from the lesson file. A high paste ratio is a question, not
   an answer.

The trainee sees their own signals — it's disclosed on the challenge page, and
being open about it is the point. They do **not** see the peer-similarity match:
telling someone their code resembles a classmate's discloses a third party's
work and invites them to go and compare notes.

### Discussion threads

Every submission has a comment thread. You and the trainee can both post, and
replies nest one level. Use the instructor "summary note" for the verdict that
pins to the top of the page, and comments for the back-and-forth.

### Output matching

Output must match exactly, except trailing whitespace per line and trailing
blank lines. `74.0` still fails when `74.00` was asked for — deliberately, since
topic 10 spends a whole section on exactly that. Normalising more would quietly
teach the opposite lesson.

### Two challenges that can't be auto-graded

The seeder runs each answer key twice and compares. Challenges 04 and 08 print
`id()` addresses and wall-clock timings, so their output differs every run and
exact-match grading can never pass them. The seeder refuses to author a test case
for those rather than creating one that fails everybody. They show as "no tests"
in the admin UI. Options: review them by hand, or rewrite the challenge to print
something deterministic (e.g. `id(a) == id(b)` rather than the addresses).

---

## Deploying — read this part

The site executes code written by other people. That is the risky part of
running it, and it is worth being deliberate about.

### 1. Use the Docker sandbox

```bash
docker build -t rounds-grader:latest rounds/grader-image/
```

Then in `.env`:

```
ENVIRONMENT=prod
SANDBOX_BACKEND=docker
SECRET_KEY=<python3 -c "import secrets; print(secrets.token_urlsafe(48))">
```

**The app refuses to start with `ENVIRONMENT=prod` and the subprocess backend.**
That backend runs submissions as the web server's own user — it can read this
app's database and source. Fine on your laptop, not on the internet.

Each submission runs in a throwaway container with no network, a read-only root
filesystem, a non-root user, all capabilities dropped, and capped memory, CPU,
and process count. Containers are not VMs — a kernel exploit escapes one. For a
class of known trainees that's a reasonable trade. If you ever open signups
publicly, move execution to a separate host that holds nothing worth stealing.

### 2. Serve over HTTPS

Session cookies are marked `secure` when `ENVIRONMENT=prod`, so they will not be
sent over plain HTTP and nobody will be able to stay logged in. Put it behind a
reverse proxy with a certificate (Caddy does this with almost no config).

### 3. Add database migrations before there's data worth keeping

There is no migration tool wired up yet. `init_db()` calls `create_all()`, which
creates missing tables but **never alters existing ones** — so adding a column to
a model does nothing to a database that already exists, and the app fails at
runtime on the missing column. During local development the fix is to delete
`rounds/data/rounds.db` and re-seed, which is what happens now.

That stops being acceptable the moment there is real trainee history in there.
Add Alembic before the first deploy:

```bash
rounds/.venv/bin/pip install alembic
rounds/.venv/bin/alembic init migrations
```

### 4. Back up the database

Everything lives in `rounds/data/rounds.db`. Years of trainee history in one
file. Copy it somewhere on a schedule:

```bash
sqlite3 rounds/data/rounds.db ".backup '/somewhere/safe/platform-$(date +%F).db'"
```

Use `.backup`, not `cp` — the database runs in WAL mode, so a plain copy taken
mid-write can be inconsistent.

### 5. Know the scale limits

SQLite and synchronous grading are right for classes of this size. The
submission is graded while the trainee waits, which keeps the whole thing simple
and gives instant feedback.

The ceiling is roughly **one grading run at a time per CPU core**. With ~10
trainees that never matters. If you ever run a session where 40 people submit
simultaneously, the queue is what you'll feel first — at that point move grading
onto a task queue and the database onto Postgres. Both are contained changes;
the schema doesn't need to move.

The submission rate limit (12/min per trainee) is per-process. If you run
multiple uvicorn workers, move it to the database or it silently stops limiting.

---

## Layout

```
rounds/
  app/
    main.py          app wiring, startup guards
    config.py        settings from env / .env
    models.py        the schema — start here to understand the data
    db.py            engine, SQLite pragmas (WAL etc.)
    auth.py          argon2 passwords, signed session cookies, route guards
    templating.py    Jinja env + filters
    authorship.py    editor telemetry -> signals; read its header first
    grader/
      sandbox.py     ** the security-critical file — read its header **
      grade.py       runs test cases, decides the score
    routers/
      auth_routes.py login / logout / password change
      pages.py       trainee-facing pages
      admin.py       instructor pages
    templates/       Jinja templates
    static/
      style.css      single stylesheet, light + dark
      editor.js      dependency-free code editor + telemetry capture
  grader-image/      Dockerfile for the sandbox container
  seed.py            import topics/challenges/solutions from the repo
  manage.py          admin CLI: create accounts, list users, reset passwords
  start.sh           dev server
  data/              SQLite database (gitignored)
```

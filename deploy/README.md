# Deploying Rounds

Target: **one EC2 instance**, Ubuntu 24.04, `t3.small`. Roughly $18/month.

Not ECS or Fargate, and the reason is the grader rather than taste. Grading
works by starting a fresh container per submission. Fargate cannot do that at
all; on ECS it would mean mounting the Docker socket into the app container,
which hands anything that breaks out the ability to start a privileged
container on the host — defeating the sandbox it is there to provide. On a
plain instance the app talks to the host's own daemon, which is what
`DockerRunner` was written for. SQLite also wants a real disk, and EBS is one.

```
EC2  ─ Caddy :443 ─ automatic TLS ─→ 127.0.0.1:8000
     ├─ uvicorn under systemd, ONE worker
     ├─ dockerd → rounds-grader:latest, one throwaway container per submission
     └─ /var/lib/rounds/rounds.db  →  nightly .backup → S3
```

## Before anything else

**The Docker sandbox has only been proven on a dev VM.** It first ran on
2026-12-22 under Colima on a Mac, where `deploy/attack_sandbox.py` passes all 22
attacks: fork bomb, memory hog, runaway output (checked against the grader's own
memory and time, not just the result), network access, filesystem escape, and
attempts to find this app's own database, fill /dev/shm, write around the output cap or forge
a grader error. It is the only thing between a submitted file and this box, and
kernels, cgroup versions and Docker releases differ, so **run it here**. Until
it passes on this host, do not open the site. The app refuses to start in prod
without the Docker backend anyway.

## Instance

- Ubuntu 24.04 LTS, `t3.small`, 20 GB gp3.
- Security group: **443 and 80 from anywhere** (80 is needed for the
  certificate challenge), **22 from your IP only**. Nothing else.
- Instance role with `s3:PutObject` on the backup bucket, if you want backups.

## Steps

```bash
scp -r rounds/deploy ubuntu@<ip>:/tmp/
ssh ubuntu@<ip> 'sudo bash /tmp/deploy/bootstrap.sh'     # packages, user, dirs

# put the repo at /opt/rounds, then re-run bootstrap to build the venv + image
ssh ubuntu@<ip> 'sudo bash /tmp/deploy/bootstrap.sh'

# .env — SECRET_KEY generated ON the server, never in git
sudo -u rounds cp /opt/rounds/rounds/.env.prod.example /opt/rounds/rounds/.env
python3 -c "import secrets; print(secrets.token_urlsafe(48))"   # paste into .env

cd /opt/rounds/rounds
sudo -u rounds .venv/bin/python deploy/attack_sandbox.py         # MUST pass
sudo -u rounds .venv/bin/python seed.py --admin you@example.com  # prints a temp password once

sudo vi /etc/caddy/Caddyfile                                     # real hostname
sudo systemctl reload caddy
sudo systemctl enable --now rounds
```

`seed.py` imports the ten topics and challenges and generates each test case by
**running the answer key**, so the server needs the course repo, not just
`rounds/`.

## Hostname

Caddy gets a certificate automatically, but only for a name that already
resolves here. Either a real record (`rounds.informationtechconsultants.com`
→ the elastic IP, which means asking whoever holds DNS) or, as a stopgap that
needs no DNS at all, `rounds.<ip-with-dashes>.sslip.io`.

Give the instance an **Elastic IP** first — without one the address changes on
every stop/start and the certificate stops matching.

## Schema changes

Alembic owns the schema and `init_db()` runs `alembic upgrade head` at startup,
so a deploy cannot leave the database behind. After changing a model:

```bash
.venv/bin/alembic revision --autogenerate -m "what changed"
# READ the generated file before committing it — autogenerate guesses
```

Take a backup before the first migration that touches real trainee history.

## What this deployment cannot do

- **One grading run at a time per core.** Fine for ten trainees. At forty
  simultaneous submissions the queue is what you feel; that is when grading
  moves to a task queue and the database to Postgres. Neither needs a schema
  change.
- **One worker only.** The submission rate limiter counts in process memory, so
  a second worker silently halves the limit. Moving it to the database is the
  prerequisite for more.
- **Containers are not VMs.** A kernel exploit escapes one. Reasonable for
  known trainees; if you ever open public signups, move grading to a separate
  host that holds nothing worth stealing.
- **The app can start containers**, which is root-equivalent on this host. It
  is inherent to grading, and the reason nothing else should share this box.

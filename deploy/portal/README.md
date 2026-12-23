# Deploying Rounds inside the ITC Training Portal

After the setup below, Rounds deploys the way exec-server and the portal already do:
**merge to `main`, Jenkins deploys it.** Nobody runs anything by hand.

Getting there takes four steps, **in this order**. The order matters: if the sidebar
button ships before Rounds is running, every trainee who clicks it gets an error page
on the live portal.

| # | What | Who | How often |
|---|---|---|---|
| 1 | Apply `1-deploy-rounds.patch` to the portal repo | anyone (the bot is fine) | once |
| 2 | One-time cluster setup: database, secret, manifests | someone with server access | once |
| 3 | Add Rounds to the portal repo under `services/rounds/` | anyone | once; later updates are a pull |
| 4 | Apply `2-coding-clinic-button.patch` | anyone (the bot is fine) | once |

---

## What is in this folder

| File | Goes to | Contents |
|---|---|---|
| `1-deploy-rounds.patch` | portal repo | `scripts/deploy/deploy-rounds.sh`, `IAC/k8s/rounds/{deployment,service}.yaml`, and the Jenkinsfile change that makes Rounds a third deploy target |
| `2-coding-clinic-button.patch` | portal repo | the nginx `/coding/` route and the sidebar button |

Both were generated against `nextimadmin/itc-training-portal` @ `main` as read on
18 Dec, and both apply cleanly with `git apply`. Patch 2 does not depend on patch 1.

---

## Step 1 — the deploy target

```bash
git apply services/rounds/deploy/portal/1-deploy-rounds.patch   # or from wherever this file is
```

This changes nothing on its own. The Jenkinsfile only deploys Rounds when something
under `services/rounds/` changes, and nothing is there yet.

What the Jenkinsfile change does:

- adds `rounds` to the `TARGET` choices, so it can also be deployed by hand from Jenkins
- in `Plan`, sets `DEPLOY_ROUNDS` when anything under `services/rounds/` changed. `both`
  still means portal + exec-server, so existing habits don't start deploying Rounds
- adds a `Deploy rounds` stage **before** `Deploy portal`. If one merge carries both a
  Rounds change and the button, Rounds goes live first. If Rounds fails, Jenkins stops
  before the button ships

`deploy-rounds.sh` follows the same steps as `deploy-exec-server.sh`: build from a clean
`git archive` on the server, run an import check with no network, push a unique tag,
roll the deployment to it. Two differences, both deliberate:

- it rolls with `kubectl set image` and a unique tag, like the portal script, so
  rollback is one command it prints for you
- it checks health **inside the cluster** first, so it works before nginx routes
  `/coding/`. The public URL check only reports; it doesn't fail the deploy

---

## Step 2 — one-time cluster setup

Run on the K8s server (the `SERVER` in `scripts/deploy/deploy-exec-server.sh`). This is the part the pipeline
deliberately never does: its own header says it "never touches K8s secrets or
manifests".

### 2a. A database, with its own login

Rounds gets its **own role**, not `admin`. With `admin` it could read `itcportal`
and `testdb`. With its own role it can only reach its own data.

```sql
-- psql -h <db-host> -U admin -d postgres
CREATE ROLE rounds LOGIN PASSWORD '<generate one>';
CREATE DATABASE rounds OWNER rounds;
REVOKE ALL ON DATABASE rounds FROM PUBLIC;
```

### 2b. The secret

```bash
kubectl -n itc-training create secret generic rounds-secret \
  --from-literal=secret-key="$(python3 -c 'import secrets; print(secrets.token_urlsafe(48))')" \
  --from-literal=database-url='postgresql+psycopg2://rounds:<password>@<db-host>:5432/rounds'
```

- **`secret-key`** signs Rounds' own session cookie. Rounds refuses to start in
  production without one, or with one under 32 characters.
- **`database-url`** uses the same host and port exec-server uses for its databases
  (`DB_HOST`/`DB_PORT` in its deployment), because that path is known to work from
  the cluster. There is also a `portal-db` Service on port 5433.
  If that is the preferred route, use `portal-db.itc-training.svc.cluster.local:5433`
  instead. Confirm which with whoever owns the database.
- **The portal's JWT secret is not copied here.** The deployment reads it directly
  from the existing `exec-server-secret` (key `jwt-secret`). Keeping one value means
  the two services can never drift apart.

### 2c. The deployment

```bash
kubectl apply -f IAC/k8s/rounds/
```

Nothing has built an image yet, so the pod sits in `ErrImagePull`. That is expected,
and harmless: nothing routes to it. The first run of `deploy-rounds.sh` finds the
deployment, builds the real image and rolls the pod onto it. This happens either from
Jenkins when step 3 merges, or by hand from a laptop with step 3 on a local branch.
No image is ever built by hand.

*Tested exactly this way: manifests applied with no image anywhere, the pod in
`ErrImagePull`, then `deploy-rounds.sh` → `1/1 Running`.*

### 2d. The course

The course content (the challenges, tests and answer keys) is not in the image, so it
is imported once from a workstation that has the course repo. Go through an SSH
tunnel, so the database is never exposed:

```bash
ssh -N -L 15432:localhost:5432 <user>@<server> &
DATABASE_URL='postgresql+psycopg2://rounds:<password>@localhost:15432/rounds' \
COURSE_ROOT=/path/to/the/course \
  .venv/bin/python seed.py
```

No `--admin` is needed: instructors arrive through the portal and are created on first
sign-in (`admin` and `sme` become instructors). It is safe to re-run after adding a topic.

---

## Step 3 — Rounds into the portal repo

Rounds stays its own module with its own repository. Its code is copied into the
portal repo only because Jenkins builds from there. `git subtree` keeps one history
and makes later updates a single pull:

```bash
# in the portal repo
git subtree add  --prefix services/rounds <rounds-repo-url> main --squash   # once
git subtree pull --prefix services/rounds <rounds-repo-url> main --squash   # each update
```

Each merge that changes `services/rounds/` deploys Rounds automatically.

---

## Step 4 — the button

```bash
git apply services/rounds/deploy/portal/2-coding-clinic-button.patch
```

This adds the nginx `location ^~ /coding/` block and the **Coding Clinic** sidebar
button. Both deploy with the portal's existing `Deploy portal` stage. Why the button
POSTs the token instead of linking is explained in `../../docs/portal-handoff.md`.

After this lands, `https://trainingportal.itcapp.ai/coding/health` returns 200, and
`deploy-rounds.sh` starts reporting the public check as passing.

---

## Grading is OFF on the cluster, on purpose

The deployment sets `SANDBOX_BACKEND=disabled`. Rounds runs each submission in a
throwaway Docker container, and pods on this cluster have no Docker daemon to use.
Rather than run trainees' code unsafely, or block the whole integration on it,
Rounds deploys with execution switched off:

- sign-in, cohorts, challenges and the editor all work
- **Run** says plainly that grading isn't switched on yet
- **Submit** saves the code, so no work is lost, and marks it "Saved, but not graded"
- nothing anyone submits is executed, anywhere

Turning grading on is now a one-time cluster step, not a design decision: Rounds can
run each submission as a locked-down Kubernetes Job in its own namespace
(`SANDBOX_BACKEND=kubernetes`). It needs nothing the cluster doesn't already run. See
[`grading/README.md`](grading/README.md). It passed the attack suite 22/22 on a local
k3s mirror of this cluster, and **must pass again on this cluster** before it is
switched on. **Do not** set `SANDBOX_BACKEND=subprocess`
with `ALLOW_UNSAFE_SANDBOX_IN_PROD` as a shortcut: that runs trainees' code inside
the web server, which holds the database password.

---

## Rolling back

`deploy-rounds.sh` prints the exact command at the end of every deploy:

```bash
kubectl set image deployment/rounds rounds=<previous image> -n itc-training
```

A deploy that cannot come up never needs this. The deployment brings the new pod up
first (`maxUnavailable: 0`) and only removes the old one once the new one passes its
readiness check, so a bad deploy fails and leaves the old version serving.

---

## How this was tested

On a local Kubernetes (k3s 1.35) set up to mirror the portal server: a registry on
`localhost:5000`, namespace `itc-training`, an `exec-server-secret`, Postgres, and an
nginx in a second namespace carrying patch 2's `/coding/` block verbatim.

- **Patches:** both apply cleanly to an untouched copy of the portal repo, in order
  and on their own.
- **Manifests:** applied unmodified. The pod runs with a read-only filesystem, as a
  non-root user, with no capabilities and no service-account token.
- **`deploy-rounds.sh`:** run as written, except that `ssh` was pointed at the local
  VM and the public URL was pointed away from real production. It built, checked,
  pushed, rolled out and verified in 50 seconds.
- **Failed deploy:** the database password was broken and a deploy run. The new pod
  crash-looped, the script exited 1 and printed the undo command, and **60 of 60
  requests through nginx returned 200 throughout**. After the secret was restored, a
  redeploy succeeded.
- **Startup guards:** missing secret key, short secret key, dev login on, unsafe
  sandbox, Docker sandbox without a daemon. Each refuses to start, and none touches
  the database first.
- **Request path:** `/coding` returns a 301 redirect; health and readiness return 200;
  every link is prefixed; portal sign-in works with the secret read from
  `exec-server-secret`; a token signed with any other
  secret is refused.
- **Probes:** stop the database and readiness returns 503 while liveness stays 200,
  so the pod leaves rotation without restarting. Restart the database and readiness
  recovers on its own.

**Not tested:** the Jenkinsfile itself (no Jenkins here; the change copies the
existing stages' structure line for line), the real server's SSH, and the real
database host. Those are exercised the first time step 2 runs.

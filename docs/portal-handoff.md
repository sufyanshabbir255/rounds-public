# Opening Rounds from the ITC Training Portal

Everything needed to make this work lives in the Rounds repository, with two
exceptions. The portal cannot link to Rounds without knowing Rounds exists, and
nginx cannot route to it without a rule. Those two changes are below, written
out in full so they can be applied as a diff rather than interpreted.

Both are also provided as a patch that applies cleanly with `git apply`:
[`deploy/portal/2-coding-clinic-button.patch`](../deploy/portal/2-coding-clinic-button.patch).
To make Rounds deploy automatically with the portal's Jenkins pipeline, see
[`deploy/portal/README.md`](../deploy/portal/README.md) — it also sets the order these
go in.

Nothing else in the portal changes. No shared database, no shared library, no
change to its auth, its routes or its build.

---

## Why a button and not a link

The portal keeps its JWT in `sessionStorage` under `itc_portal_jwt` and sends it
as an `Authorization: Bearer` header
(`frontend/src/context/AuthContext.jsx:60`). It is not a cookie, so a browser
following an ordinary `<a href="/coding/">` carries nothing with it — Rounds
would see an anonymous visitor and show its own login form, which is exactly
the experience we are trying to remove.

The token therefore has to be handed over deliberately. It goes in a **POST
body**, not a query string, because a URL carrying a valid admin token would be
written to the nginx access log, sent onward in the `Referer` header, and kept
in browser history.

Rounds verifies the token with the portal's own secret, provisions the account,
and issues **its own session cookie**. After that the portal is out of the loop:
a portal restart cannot sign anyone out in the middle of a challenge.

---

## Change 1 — nginx

`nginx.conf`, alongside the existing `location ^~ /api/exec/` block.

```nginx
    # ── Coding Clinic (Rounds) ────────────────────────────────────
    location ^~ /coding/ {
        proxy_pass         http://rounds.itc-training.svc.cluster.local:8000/;
        proxy_http_version 1.1;
        proxy_set_header   Host              $host;
        proxy_set_header   X-Real-IP         $remote_addr;
        proxy_set_header   X-Forwarded-For   $proxy_add_x_forwarded_for;
        proxy_set_header   X-Forwarded-Proto $scheme;
        proxy_buffering    off;
        proxy_cache        off;
        proxy_read_timeout 300;
    }

    # Without this, /coding (no slash) falls through to the SPA and 404s.
    location = /coding {
        return 301 /coding/;
    }
```

**The trailing slash on `proxy_pass` is the whole thing.** With it, nginx strips
`/coding` and Rounds receives `/dashboard`. Without it, Rounds receives
`/coding/dashboard`, matches no route, and every page 404s. This is the same
form as the existing `/api/exec/` block, so it is consistent with what is
already there.

`proxy_read_timeout 300` matters: grading a submission runs the trainee's code
in a container and can legitimately take a few seconds.

---

## Change 2 — the sidebar button

`frontend/src/components/layout/Sidebar.jsx`.

One icon import. `Code2` is already taken — it marks both *Python Lab* and
*PySpark Jupyter* (lines 346 and 350) — and reusing it for a third, different
thing would make the sidebar harder to scan, so add `Trophy` to the existing
`lucide-react` import on line 6:

```jsx
  UserPlus, Home, CalendarDays, Video, User, Target, Award, Cloud, Trophy,
```

Then this helper, above `export default function Sidebar()`:

```jsx
// Hand the portal's token to the Coding Clinic (Rounds).
//
// It has to be POSTed rather than linked: the token lives in sessionStorage,
// not in a cookie, so a plain navigation would arrive anonymous. A query
// string would put a valid token in the nginx access log, the Referer header
// and browser history.
function openCodingClinic() {
  const token = sessionStorage.getItem("itc_portal_jwt");
  if (!token) {
    window.location.href = "/coding/";   // not signed in — let Rounds ask
    return;
  }
  const form = document.createElement("form");
  form.method = "POST";
  form.action = "/coding/sso";
  const field = document.createElement("input");
  field.type = "hidden";
  field.name = "token";
  field.value = token;
  form.appendChild(field);
  document.body.appendChild(form);
  form.submit();
}
```

Then the nav item itself, inside the batch-scoped `<>…</>` block alongside
`Home` and `Recordings`:

```jsx
            {/* ── Coding Clinic ─────────────────────────────────── */}
            <button
              type="button"
              onClick={openCodingClinic}
              className={`${navClass({ isActive: false })} w-full text-left`}
            >
              <Trophy size={15} /> Coding Clinic
            </button>
```

It reuses `navClass` so it matches every other item; `w-full text-left` is
there only because a `<button>` does not size and align like a `NavLink`.

This replaces the current tab. To keep the portal open in its own tab instead,
add `form.target = "_blank";` before `form.submit()`.

### Who sees it

As written, everyone with a batch sees it. To restrict it, wrap it the same way
the CDM block is wrapped:

```jsx
{(effectiveRole === ROLES.CONSULTANT || effectiveRole === ROLES.ADMIN) && ( … )}
```

Worth deciding deliberately, because of the role note below.

---

## Deploying Rounds

Rounds needs these set. All of them are empty by default, and with them empty it
runs standalone exactly as it does today.

| Variable | Value | Why |
|---|---|---|
| `BASE_PATH` | `/coding` | Must match the nginx location |
| `PORTAL_JWT_SECRET` | the portal's `JWT_SECRET` | Must be byte-identical or every sign-in fails |
| `PORTAL_API_BASE` | `http://exec-server.itc-training.svc.cluster.local:8891` | So people land in the right cohort |
| `DATABASE_URL` | `postgresql+psycopg2://…` | Pod storage is ephemeral; SQLite would lose history on restart |
| `SECRET_KEY` | a generated secret | Signs Rounds' own session cookie |
| `SANDBOX_BACKEND` | `disabled`, then `kubernetes` | Ships with grading off; `kubernetes` once `deploy/portal/grading/README.md` is done and the attack suite passes |

### Linking the cohorts

A consultant arriving from the portal is enrolled automatically, but only once
an instructor has told Rounds which cohort is which. In Rounds: **Batch → Manage
→ Training portal cohort**, and paste the batch UUID from the portal. Until
that is done they sign in fine and see an empty dashboard.

---

## Three things the team should decide

**1. `JWT_SECRET` must be set explicitly everywhere.** Rounds trusts tokens the
portal signs, so every portal environment should set its own `JWT_SECRET` and
refuse to start without one, rather than fall back to any default.

**2. `cdm` is deliberately unmapped.** `admin` and `sme` become instructors,
`consultant` becomes a trainee, and a delivery manager is currently **refused**
with a message naming the role. That is not an oversight: the instructor view
shows the authorship readout — paste ratio, keystroke timing, similarity to
other trainees' submissions. Who gets to see that is a decision for the team,
not a default worth guessing at. Once decided it is one entry in
`PORTAL_ROLE_MAP`.

**3. Grading needs its own sandbox.** `/api/exec/run` is built for labs, not for
grading untrusted code. Graded work needs each submission isolated from every
other submission, from the expected outputs and from the grader. Rounds runs each
submission in its own container for this reason, and should keep doing so rather
than being pointed at `/api/exec/run`. Inside the portal cluster that container is a
Kubernetes Job per submission (`SANDBOX_BACKEND=kubernetes`); see
`deploy/portal/grading/README.md`.

---

## Checking it works

In order, because each step depends on the one before:

1. `curl -sI https://<portal>/coding/login` → `200`, and the HTML's links all
   begin `/coding/`. Proves nginx and the prefix.
2. Click the sidebar button as a consultant → lands on `/coding/dashboard`
   already signed in, with their name top right. Proves the token hand-off.
3. Check the cohort: if the batch has been linked, the dashboard shows that
   batch's challenges rather than being empty. Proves the enrolment lookup.
4. Sign in as `sme` → reaches `/coding/admin`. As `consultant` → `403` there.
   Proves the role mapping.
5. Stop Rounds' access to the portal API and sign in again → still works, no
   cohort update. Proves the lookup fails soft and a slow portal cannot lock
   anyone out.

### If it does not work

| Symptom | Cause |
|---|---|
| Every page 404s under `/coding/` | Missing trailing slash on `proxy_pass` |
| Links point at `/dashboard`, not `/coding/dashboard` | `BASE_PATH` not set on the Rounds pod |
| Login page appears instead of the dashboard | Secret mismatch, or the button fell back to the plain link because `sessionStorage` was empty |
| "Signed out" message naming a role | That role is not in `PORTAL_ROLE_MAP` — `cdm` by default |
| Signed in but the dashboard is empty | The portal cohort is not linked to a Rounds batch yet |

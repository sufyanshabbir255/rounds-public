"""Shared Jinja2 environment and template helpers."""

from __future__ import annotations

import re
from datetime import datetime

import markdown as md
from fastapi.templating import Jinja2Templates
from jinja2.ext import Extension
from markupsafe import Markup

from . import charts, urls
from .config import APP_DIR
from .models import SubmissionStatus

templates = Jinja2Templates(directory=str(APP_DIR / "app" / "templates"))


def render_markdown(text: str) -> Markup:
    """Render a challenge statement.

    Safe to mark as HTML because challenge statements are authored by you (an
    admin), never by trainees. Trainee-supplied content — their code, their
    program's output — is NEVER passed through here; it goes through Jinja's
    default autoescaping so a submission that prints `<script>` renders as
    text rather than executing in the next person's browser.
    """
    return Markup(
        md.markdown(text or "", extensions=["fenced_code", "tables", "nl2br"])
    )


STATUS_LABELS = {
    SubmissionStatus.pending: ("Queued", "muted"),
    SubmissionStatus.running: ("Running", "muted"),
    SubmissionStatus.accepted: ("Accepted", "pass"),
    SubmissionStatus.partial: ("Partially correct", "warn"),
    SubmissionStatus.wrong_answer: ("Wrong answer", "fail"),
    SubmissionStatus.error: ("Runtime error", "fail"),
    SubmissionStatus.timeout: ("Timed out", "fail"),
    SubmissionStatus.internal_error: ("Grader error", "warn"),
}


def status_label(status) -> str:
    return STATUS_LABELS.get(status, ("Unknown", "muted"))[0]


def status_class(status) -> str:
    return STATUS_LABELS.get(status, ("Unknown", "muted"))[1]


def fmt_dt(value: datetime | None, fmt: str = "%d %b %Y, %H:%M") -> str:
    return value.strftime(fmt) if value else "—"


def fmt_date(value: datetime | None) -> str:
    return value.strftime("%d %b %Y") if value else "—"


templates.env.filters["markdown"] = render_markdown
templates.env.filters["status_label"] = status_label
templates.env.filters["status_class"] = status_class
templates.env.filters["dt"] = fmt_dt
templates.env.filters["date"] = fmt_date
def static_url(path: str) -> str:
    """A cache-busting URL for a static asset.

    Browsers cache /static/style.css aggressively, and a stylesheet whose URL
    never changes will happily serve a stale copy after a deploy — which shows
    up as a page rendering with half its layout missing, since the HTML is
    fresh and the CSS is not. Appending the file's mtime changes the URL
    whenever the file changes, so the browser refetches exactly when it should
    and keeps caching the rest of the time.

    This builds its path in Python, so the PrefixURLs template extension never
    sees it — it has to apply the deployment's URL prefix itself.
    """
    file = APP_DIR / "app" / path.lstrip("/")
    try:
        stamp = int(file.stat().st_mtime)
    except OSError:
        return urls.url(f"/{path.lstrip('/')}")
    return urls.url(f"/{path.lstrip('/')}?v={stamp}")


templates.env.globals["static_url"] = static_url
templates.env.globals["now"] = datetime.utcnow
# Charts are called straight from templates as charts.donut(...), charts.hbars(...)
# — they return Markup, so Jinja emits the SVG unescaped by design. All of their
# text goes through charts._esc() first.
templates.env.globals["charts"] = charts


def unseen_alerts(user) -> int:
    """The instructor's unread alert count, for the header badge.

    A Jinja global rather than route context on purpose. The badge belongs in
    base.html, which means it renders on EVERY admin page — threading a count
    through every admin route's context dict would be a dozen edits for one
    number, and every route added later would silently render a badge of zero.

    It opens and closes its own short session. The cost is one indexed COUNT
    per admin page render, which at the size this runs at is not worth a
    cache; the alternative was being wrong on pages nobody remembered to
    update. `unseen_count` never raises, and the import is local so a problem
    here can never break template loading itself.
    """
    if not user or not getattr(user, "is_admin", False):
        return 0
    try:
        from .alerts import unseen_count
        from .db import SessionLocal
        with SessionLocal() as db:
            return unseen_count(db, user)
    except Exception:
        return 0


templates.env.globals["unseen_alerts"] = unseen_alerts


# ---------------------------------------------------------------------------
# Living under a URL prefix
# ---------------------------------------------------------------------------

class PrefixURLs(Extension):
    """Rewrite root-relative links as templates are compiled.

    Rounds' templates are full of href="/dashboard" and action="/admin/...".
    Behind the portal's nginx the app lives at /coding, and every one of
    those would 404.

    Doing it here, in preprocess(), rather than wrapping 72 URLs in a url()
    call across 30 templates, is deliberate:

      * it cannot be forgotten — a new template written the obvious way is
        already correct, whereas a url() convention is one pull request away
        from being broken by someone who has never deployed behind a prefix;
      * it runs ONCE per template, at compile time, not per request;
      * it is a single function to test, instead of 72 call sites to review.

    It rewrites only attributes that are unambiguously a URL, only when the
    value starts with a single "/", and only when a prefix is configured —
    with BASE_PATH empty, which is the default, templates are returned
    untouched and this costs one boolean check per compile.

    "//" is excluded: that is protocol-relative (//cdn.example/x), and
    prefixing it would turn a host into a path.
    """

    #: Attributes whose value is a URL. data-run-url is the editor's submit
    #: endpoint, read by editor.js — the one place a path reaches JavaScript.
    ATTRS = ("href", "action", "src", "data-run-url")

    # (?<![\w-]) rather than \b: a word boundary sits between the "-" and the
    # "h" of data-href, so \bhref would rewrite an attribute that is not a
    # link. The attribute must start cleanly.
    _PATTERN = re.compile(
        r'(?<![\w-])(' + "|".join(ATTRS) + r')="/(?!/)'
    )

    def preprocess(self, source: str, name, filename=None) -> str:
        prefix = urls.base()
        if not prefix:
            return source
        return self._PATTERN.sub(rf'\1="{prefix}/', source)


templates.env.add_extension(PrefixURLs)

# Python-side URL building, for the handful of templates that compose a path
# from a variable rather than writing it out.
templates.env.globals["url"] = urls.url
templates.env.globals["base_path"] = urls.base


def grading_enabled() -> bool:
    """False when SANDBOX_BACKEND=disabled — the deployment runs no code."""
    from .config import settings
    return settings.sandbox_backend != "disabled"


templates.env.globals["grading_enabled"] = grading_enabled

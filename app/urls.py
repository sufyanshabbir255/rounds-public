"""Where Rounds lives in a URL.

Standalone, Rounds owns the root: /dashboard, /challenge/x, /admin. Behind the
training portal's nginx it has to live under a prefix instead — /coding — so
the two apps can share one hostname and one sign-in.

ONE SETTING, BASE_PATH, CONTROLS THIS, and it is empty by default. Empty means
every URL is exactly what it was before, so nothing about the standalone
deployment changes.

The prefix is added when a URL is WRITTEN and expected to be gone when a
request ARRIVES. That split matters: nginx is configured to strip the prefix
before proxying (`proxy_pass http://rounds/` with the trailing slash), so the
app still routes on /dashboard and no route decorator has to change. If the
prefix were not stripped, every route in the app would need rewriting and the
app could never be moved again without another sweep.

Links in templates are prefixed automatically — see the PrefixURLs extension
in templating.py, which rewrites href/action/src as a template is compiled.
Python code that builds a URL by hand calls url() or redirect() here.
"""

from __future__ import annotations

from fastapi.responses import RedirectResponse

from .config import settings


def base() -> str:
    """The prefix, normalised: "" or "/coding" — never a trailing slash.

    Accepts the setting written any of the obvious ways ("coding",
    "/coding", "/coding/"), because getting this wrong in a deploy's
    environment file produces broken links rather than an error, and that is
    an unpleasant thing to debug.
    """
    raw = (settings.base_path or "").strip().strip("/")
    return f"/{raw}" if raw else ""


def url(path: str) -> str:
    """An app path as the browser should see it."""
    if not path.startswith("/"):
        return path          # already absolute, or a fragment — leave it
    return f"{base()}{path}"


def strip_base(path: str) -> str:
    """The inverse: a browser-visible path back to an app path.

    Used on values that may have made a round trip through the browser, such
    as ?next=. Idempotent, so a path that was never prefixed is unharmed.
    """
    prefix = base()
    if prefix and (path == prefix or path.startswith(prefix + "/")):
        return path[len(prefix):] or "/"
    return path


def redirect(path: str, status_code: int = 303) -> RedirectResponse:
    """A redirect to an app path, prefixed for the browser."""
    return RedirectResponse(url(path), status_code=status_code)


def cookie_path() -> str:
    """The path to scope the session cookie to.

    Scoped to the prefix so Rounds' cookie is not sent on every portal
    request. Cookies have no port or path isolation worth relying on, but
    there is no reason to hand our session to another app on the same host.
    """
    return base() or "/"

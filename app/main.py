"""FastAPI application entry point."""

from __future__ import annotations

import logging

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from . import urls
from .config import APP_DIR, settings
from .db import init_db
from .grader.sandbox import get_runner
from .routers import admin, auth_routes, pages
from .templating import templates

log = logging.getLogger("uvicorn.error")

# NOTE: root_path is deliberately NOT set, even when BASE_PATH is.
#
# nginx strips the prefix before proxying, so by the time a request reaches
# this app its path is already app-relative (/dashboard, not /coding/dashboard)
# and every route matches as it always did. Starlette also strips root_path
# from the path when matching, so declaring it here would strip the prefix a
# SECOND time off a path that no longer has one, and nothing would route.
#
# Outgoing URLs are prefixed by app/urls.py and the PrefixURLs template
# extension instead, which is the half of the problem that actually needs
# solving.
app = FastAPI(title="Rounds", docs_url=None, redoc_url=None)

app.mount(
    "/static",
    StaticFiles(directory=APP_DIR / "app" / "static"),
    name="static",
)

app.include_router(auth_routes.router)
app.include_router(pages.router)
app.include_router(admin.router)


@app.on_event("startup")
def on_startup() -> None:
    # Every configuration guard runs BEFORE init_db(). init_db() migrates the
    # schema, and a pod that is about to refuse to start because it is
    # misconfigured has no business altering a production database first.

    # The dev login bypass accepts any password for any account. There is
    # deliberately no override flag for this one — shipping it would hand
    # every account to anyone who knows an email address.
    if settings.is_prod and settings.dev_login_any_password:
        raise RuntimeError(
            "REFUSING TO START: ENVIRONMENT=prod with DEV_LOGIN_ANY_PASSWORD=true.\n"
            "That accepts ANY password for ANY account. Remove it from .env."
        )
    # A generated key is fine on a laptop. In a container it is a quiet
    # disaster: each pod generates its own, so every restart signs everyone
    # out, and with two replicas a session is valid on one pod and rejected by
    # the next — users bounced to the login page at random mid-challenge.
    if settings.is_prod:
        if "secret_key" not in settings.model_fields_set:
            raise RuntimeError(
                "REFUSING TO START: ENVIRONMENT=prod with no SECRET_KEY set.\n"
                "A per-process random key signs everyone out on every restart "
                "and breaks sessions across replicas. Set SECRET_KEY."
            )
        if len(settings.secret_key) < 32:
            raise RuntimeError(
                "REFUSING TO START: SECRET_KEY is under 32 characters. Generate "
                "one with: python3 -c \"import secrets; print(secrets.token_urlsafe(48))\""
            )

    if settings.dev_login_any_password:
        log.warning(
            "DEV LOGIN IS ON — any password opens any account. Local use only."
        )

    runner = get_runner(settings.sandbox_backend)

    # Refuse to run untrusted code unsandboxed on a public server. This is the
    # one guard worth being loud and fatal about: with the subprocess backend,
    # a submission runs as the web server's own user and can read this app's
    # database. Fine on a laptop, not on the internet.
    if settings.is_prod and not runner.safe_for_production:
        if not settings.allow_unsafe_sandbox_in_prod:
            raise RuntimeError(
                "REFUSING TO START: ENVIRONMENT=prod with "
                f"SANDBOX_BACKEND={settings.sandbox_backend!r}.\n"
                "That backend runs student code as this server's own user — it "
                "can read the database and the source.\n"
                "Fix: set SANDBOX_BACKEND=docker and build the image:\n"
                "    docker build -t rounds-grader:latest rounds/grader-image/\n"
                "To override anyway (you should not), set "
                "ALLOW_UNSAFE_SANDBOX_IN_PROD=true."
            )
        log.warning(
            "RUNNING UNSANDBOXED IN PRODUCTION — student code has the same "
            "access as this server. This was explicitly allowed via "
            "ALLOW_UNSAFE_SANDBOX_IN_PROD."
        )

    # If a real sandbox is selected but broken (no daemon, no image, missing
    # RBAC or NetworkPolicy), say so at startup rather than silently failing
    # every submission later with an "internal error".
    if hasattr(runner, "available"):
        ok, why = runner.available()
        if not ok:
            log.error("Sandbox backend %r is not usable: %s", runner.name, why)
            if settings.is_prod:
                raise RuntimeError(
                    f"REFUSING TO START: {runner.name} sandbox unusable: {why}")

    # Only now, with the configuration known to be sane, touch the database.
    init_db()

    if runner.name == "disabled":
        log.warning(
            "GRADING IS OFF (SANDBOX_BACKEND=disabled) — submissions are saved "
            "but never executed or scored."
        )
    log.info("Sandbox backend: %s", runner.name)


# ---------------------------------------------------------------------------
# Health checks, for Kubernetes
# ---------------------------------------------------------------------------
# Two endpoints, because they answer different questions and conflating them
# causes outages:
#
#   /health        LIVENESS  — is this process alive? Never touches the
#                  database. If it did, a database blip would make Kubernetes
#                  restart every replica at once, turning a 10-second Postgres
#                  hiccup into a full outage while every pod cold-starts.
#
#   /health/ready  READINESS — can this replica serve a page right now? Checks
#                  the database. Failing it just takes the pod out of the
#                  Service's rotation until it recovers; nothing restarts.
#
# Both are unauthenticated and say nothing beyond up/down — no versions, no
# hostnames, no error text — because behind the portal's nginx they are
# reachable from the internet at /coding/health.

@app.get("/health", include_in_schema=False)
def health():
    return JSONResponse({"status": "ok"})


@app.get("/health/ready", include_in_schema=False)
def ready():
    from sqlalchemy import text
    from .db import engine
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
    except Exception:
        log.warning("readiness: database unreachable", exc_info=True)
        return JSONResponse({"status": "unavailable"}, status_code=503)
    return JSONResponse({"status": "ok"})


@app.get("/", include_in_schema=False)
def root(request: Request):
    return urls.redirect("/dashboard", 303)


@app.exception_handler(404)
async def not_found(request: Request, exc):
    return templates.TemplateResponse(
        request, "error.html",
        {"code": 404, "message": "That page doesn't exist."},
        status_code=404,
    )


@app.exception_handler(403)
async def forbidden(request: Request, exc):
    return templates.TemplateResponse(
        request, "error.html",
        {"code": 403, "message": getattr(exc, "detail", "Not allowed.")},
        status_code=403,
    )

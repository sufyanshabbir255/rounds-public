"""Login, logout, password change."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session

from .. import urls
from ..auth import (
    clear_session_cookie,
    current_user_optional,
    hash_password,
    issue_session,
    needs_rehash,
    require_user,
    set_session_cookie,
    touch_login,
    verify_password,
)
from ..config import settings
from .. import portal_sso
from ..db import get_db
from ..models import Batch, Role, Submission, User
from ..templating import templates

router = APIRouter()


def _safe_next(raw: str | None) -> str:
    """Only allow same-site relative redirects.

    Without this check, /login?next=https://evil.example turns the login page
    into an open redirect — a phishing primitive.
    """
    if not raw or not raw.startswith("/") or raw.startswith("//"):
        return "/dashboard"
    # The value may have been through the browser and come back wearing the
    # deployment's URL prefix. Strip it: everything inside the app works in
    # app-relative paths, and urls.redirect() puts the prefix back on the way
    # out. Without this, signing in at /coding/login?next=/coding/admin would
    # redirect to /coding/coding/admin.
    return urls.strip_base(raw)


def _dev_accounts(db: Session) -> list[User]:
    """Accounts to offer as one-click sign-in on the dev login page.

    Only ever called when dev_login_any_password is on, which the app refuses
    to allow in production — so this can never list your real users publicly.
    """
    if not settings.dev_login_any_password:
        return []
    return db.query(User).order_by(User.role, User.full_name).limit(25).all()


def _landing_stats(db: Session) -> dict[str, int]:
    """Three numbers for the sign-in panel.

    Real counts rather than decoration — the point of the page is that this is
    a system with history in it, and a made-up figure would undercut that the
    first time someone checked.
    """
    return {
        "batches": db.query(Batch).count(),
        "trainees": db.query(User).filter(User.role == Role.trainee).count(),
        "submissions": db.query(Submission).count(),
    }


@router.get("/login")
def login_form(request: Request, next: str = "/dashboard",
               db: Session = Depends(get_db)):
    if current_user_optional(request, db):
        return urls.redirect(_safe_next(next), 303)
    return templates.TemplateResponse(
        request, "login.html",
        {"next": _safe_next(next), "error": None,
         "dev_accounts": _dev_accounts(db),
         "stats": _landing_stats(db)},
    )


@router.post("/dev-login/{user_id}")
def dev_login(user_id: int, db: Session = Depends(get_db)):
    """One-click sign-in as any account. Local development only.

    Guarded by the same flag the app refuses to boot with in production, and
    checked here as well rather than trusting that — a route that logs you in
    as an arbitrary user id should verify its own preconditions.
    """
    if not settings.dev_login_any_password:
        raise HTTPException(404)

    user = db.get(User, user_id)
    if user is None or not user.is_active:
        raise HTTPException(404)

    touch_login(db, user)
    response = urls.redirect(
        "/admin" if user.role == Role.admin else "/dashboard", 303
    )
    set_session_cookie(response, issue_session(user))
    return response


@router.post("/sso")
def portal_sign_in(
    request: Request,
    token: str = Form(""),
    next: str = Form("/dashboard"),
    db: Session = Depends(get_db),
):
    """Accept a signed-in user handed over from the training portal.

    The portal holds its JWT in sessionStorage, so its sidebar button POSTs
    the token here rather than linking with it in the URL — a query string
    would be written to the nginx access log, sent on in Referer, and kept in
    browser history.

    On success this issues Rounds' own session cookie and the person carries
    on normally; the portal token is not stored or used again. Rounds stays
    the owner of its own session, so a portal outage does not log everyone
    out mid-challenge.

    A failure renders the ordinary login page with the reason, rather than a
    bare 401 — whoever hits this is a real person who was signed in a moment
    ago, and "sign in again on the portal" is only useful if they can see it.
    """
    try:
        claims = portal_sso.verify_token(token)
        user = portal_sso.upsert_user(db, claims)
    except portal_sso.PortalSSOError as exc:
        return templates.TemplateResponse(
            request, "login.html",
            {"next": _safe_next(next), "error": str(exc),
             "dev_accounts": _dev_accounts(db)},
            status_code=401,
        )

    # Enrolment is attempted only after the person is definitely signed in,
    # and never blocks that. See sync_enrolment: every failure here is
    # swallowed, because a portal that is slow or down must not stop someone
    # opening a challenge they are already enrolled on.
    portal_sso.sync_enrolment(db, user, token)

    touch_login(db, user)
    response = urls.redirect(_safe_next(next), 303)
    set_session_cookie(response, issue_session(user))
    return response


@router.post("/login")
def login(
    request: Request,
    email: str = Form(...),
    password: str = Form(...),
    next: str = Form("/dashboard"),
    db: Session = Depends(get_db),
):
    user = db.query(User).filter(User.email == email.strip().lower()).one_or_none()

    # Local development: any password opens any existing account. main.py
    # refuses to boot if this is ever true in production.
    password_ok = (
        settings.dev_login_any_password
        if user is not None
        else False
    ) or (user is not None and verify_password(password, user.password_hash))

    # Deliberately identical message whether the email is unknown or the
    # password is wrong — otherwise the form becomes a way to enumerate who is
    # enrolled.
    if user is None or not user.is_active or not password_ok:
        return templates.TemplateResponse(
            request, "login.html",
            {"next": _safe_next(next),
             "error": "Wrong email or password."
                      + (" That account doesn't exist — pick one below."
                         if settings.dev_login_any_password else ""),
             "dev_accounts": _dev_accounts(db)},
            status_code=401,
        )

    if not settings.dev_login_any_password and needs_rehash(user.password_hash):
        user.password_hash = hash_password(password)
        db.commit()

    touch_login(db, user)

    # Skip the forced password change in dev — it's pure friction when you're
    # hopping between accounts to check a layout.
    force_change = user.must_change_password and not settings.dev_login_any_password
    target = "/change-password" if force_change else _safe_next(next)
    response = urls.redirect(target, 303)
    set_session_cookie(response, issue_session(user))
    return response


@router.post("/logout")
def logout():
    response = urls.redirect("/login", 303)
    clear_session_cookie(response)
    return response


@router.get("/change-password")
def change_password_form(request: Request, user: User = Depends(require_user)):
    return templates.TemplateResponse(
        request, "change_password.html", {"user": user, "error": None}
    )


@router.post("/change-password")
def change_password(
    request: Request,
    current_password: str = Form(...),
    new_password: str = Form(...),
    confirm_password: str = Form(...),
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    def fail(msg: str):
        return templates.TemplateResponse(
            request, "change_password.html",
            {"user": user, "error": msg}, status_code=400,
        )

    if not verify_password(current_password, user.password_hash):
        return fail("Your current password is not correct.")
    if new_password != confirm_password:
        return fail("The two new passwords don't match.")
    if len(new_password) < 8:
        return fail("Use at least 8 characters.")
    if new_password == current_password:
        return fail("The new password must be different from the old one.")

    user.password_hash = hash_password(new_password)
    user.must_change_password = False
    db.commit()
    return urls.redirect("/dashboard", 303)

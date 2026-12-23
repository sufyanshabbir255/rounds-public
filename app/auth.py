"""Authentication: password hashing, signed session cookies, route guards."""

from __future__ import annotations

from datetime import datetime

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerifyMismatchError
from fastapi import Depends, HTTPException, Request, status
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
from sqlalchemy.orm import Session

from . import urls
from .config import settings
from .db import get_db
from .models import Role, User

SESSION_COOKIE = "rounds_session"

_hasher = PasswordHasher()
_serializer = URLSafeTimedSerializer(settings.secret_key, salt="session")


# ---------------------------------------------------------------------------
# Passwords
# ---------------------------------------------------------------------------

def hash_password(raw: str) -> str:
    return _hasher.hash(raw)


def verify_password(raw: str, hashed: str) -> bool:
    try:
        _hasher.verify(hashed, raw)
        return True
    except (VerifyMismatchError, InvalidHashError, Exception):
        # Any failure is a failed login. Never leak which part failed.
        return False


def needs_rehash(hashed: str) -> bool:
    try:
        return _hasher.check_needs_rehash(hashed)
    except Exception:
        return False


# ---------------------------------------------------------------------------
# Sessions
# ---------------------------------------------------------------------------

def issue_session(user: User) -> str:
    return _serializer.dumps({"uid": user.id})


def read_session(token: str) -> int | None:
    try:
        data = _serializer.loads(
            token, max_age=settings.session_max_age_days * 86400
        )
    except (BadSignature, SignatureExpired):
        return None
    return data.get("uid")


def set_session_cookie(response, token: str) -> None:
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=settings.session_max_age_days * 86400,
        httponly=True,                        # JS can't read it (XSS mitigation)
        samesite="lax",                       # not sent on cross-site POSTs
        secure=settings.is_prod,              # HTTPS-only once deployed
        path=urls.cookie_path(),
    )


def clear_session_cookie(response) -> None:
    response.delete_cookie(SESSION_COOKIE, path=urls.cookie_path())


# ---------------------------------------------------------------------------
# Dependencies
# ---------------------------------------------------------------------------

def current_user_optional(
    request: Request, db: Session = Depends(get_db)
) -> User | None:
    token = request.cookies.get(SESSION_COOKIE)
    if not token:
        return None
    uid = read_session(token)
    if uid is None:
        return None
    user = db.get(User, uid)
    if user is None or not user.is_active:
        return None
    return user


def require_user(
    request: Request, db: Session = Depends(get_db)
) -> User:
    user = current_user_optional(request, db)
    if user is None:
        # 303 so the browser follows with GET. Carries the intended path so we
        # can bounce back after login.
        raise HTTPException(
            status_code=status.HTTP_303_SEE_OTHER,
            headers={"Location": urls.url(f"/login?next={request.url.path}")},
        )
    return user


def require_admin(user: User = Depends(require_user)) -> User:
    if user.role != Role.admin:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Instructors only.")
    return user


def touch_login(db: Session, user: User) -> None:
    user.last_login_at = datetime.utcnow()
    db.commit()

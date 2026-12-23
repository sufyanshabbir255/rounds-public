"""Sign-in handed over from the ITC Training Portal.

The portal owns identity. Consultants sign in there with a JWT, admins and
SMEs with Microsoft/MSAL, and either way the portal ends up holding a token of
its own issue — HS256, claims `sub`, `email`, `name`, `role`, `programs`,
`exp`. This module verifies that token and turns it into a Rounds user.

WHY A POST AND NOT A LINK. The portal keeps its token in `sessionStorage`
under `itc_portal_jwt`, not in a cookie, so Rounds cannot simply read it when
someone follows a link. The token has to be handed over explicitly. It is
handed over by POST rather than in a query string because a query string ends
up in the nginx access log, in `Referer` headers, and in browser history. A
form body ends up in none of those.

WHAT THIS DELIBERATELY DOES NOT DO.

- It does not replace local accounts. Rounds has to keep running standalone:
  the current Python batch uses it that way and the portal link does not exist
  yet. Portal sign-in is an additional door, and it is off unless a secret is
  configured. A wrong or missing secret must not be able to lock everyone out
  of a working tool.
- It does not trust the token's `alg` header. The algorithm is pinned from
  settings, because a verifier that reads the algorithm from the token will
  accept "none" from anyone.
- It does not map every portal role. An unmapped role is refused with a clear
  message rather than quietly granted the lesser of the two. See
  `portal_role_map` in config for why `cdm` is unmapped.

WHAT IT DOES NOT YET DO. The portal scopes everything by `batch_id` (a UUID in
its `training_batches` table); Rounds has its own integer batch ids. This
module provisions the USER but does not yet link them to a Rounds batch, so a
consultant arriving for the first time has no assignments until someone
enrols them. Carrying the portal's batch across is the next piece of work, and
the column to hold it does not exist yet.
"""

from __future__ import annotations

import jwt
from sqlalchemy import func
from sqlalchemy.orm import Session

from .config import settings
from .models import Role, User

# The portal's own storage key, for the hand-off snippet on their side.
PORTAL_TOKEN_KEY = "itc_portal_jwt"

# Stored in password_hash for an account that exists only because the portal
# vouched for it. argon2 raises InvalidHashError on it, which verify_password
# already turns into a failed login, so these accounts have no usable
# password rather than a guessable one.
UNUSABLE_PASSWORD = "!portal-sso-no-local-password"


class PortalSSOError(Exception):
    """Raised with a message that is safe to show the person."""


def enabled() -> bool:
    return bool(settings.portal_jwt_secret)


def role_map() -> dict[str, Role]:
    """Parse `portal_role_map` into portal-role -> Rounds role."""
    mapping: dict[str, Role] = {}
    for pair in settings.portal_role_map.split(","):
        pair = pair.strip()
        if not pair or ":" not in pair:
            continue
        portal_role, rounds_role = (p.strip().lower() for p in pair.split(":", 1))
        if rounds_role in Role.__members__:
            mapping[portal_role] = Role[rounds_role]
    return mapping


def verify_token(token: str) -> dict:
    """Verify a portal token and return its claims.

    Every failure mode below is the same answer to the person — "sign in
    again on the portal" — but they are separated so the cause is visible in
    the message rather than guessed at.
    """
    if not enabled():
        raise PortalSSOError("Portal sign-in is not configured on this server.")
    if not token or not token.strip():
        raise PortalSSOError("No sign-in token was sent.")
    try:
        claims = jwt.decode(
            token.strip(),
            settings.portal_jwt_secret,
            algorithms=[settings.portal_jwt_algo],   # pinned, never from the token
            options={"require": ["exp", "sub"]},
        )
    except jwt.ExpiredSignatureError:
        raise PortalSSOError("That portal session has expired. Sign in again on the portal.")
    except jwt.InvalidSignatureError:
        raise PortalSSOError("That sign-in token was not issued by the training portal.")
    except jwt.InvalidTokenError as exc:
        raise PortalSSOError(f"That sign-in token could not be read ({exc}).")

    if not claims.get("email"):
        raise PortalSSOError("The portal did not send an email address with that token.")
    return claims


def resolve_role(claims: dict) -> Role:
    portal_role = str(claims.get("role") or "").strip().lower()
    mapped = role_map().get(portal_role)
    if mapped is None:
        raise PortalSSOError(
            f"The portal role '{portal_role or 'unknown'}' has no access to Coding Clinic yet. "
            "Ask your administrator to map it."
        )
    return mapped


def upsert_user(db: Session, claims: dict) -> User:
    """Find or create the Rounds account for a verified portal user.

    Matched on email, case-insensitively, so an account that already exists
    locally is reused rather than duplicated.

    Name and role are re-synced on every sign-in because the portal is the
    source of truth for both. That cuts both ways: if the portal says someone
    is a consultant, they become a trainee here even if they were an
    instructor before. That is the intended consequence of handing identity
    over, but it is worth knowing before it surprises someone.
    """
    role = resolve_role(claims)
    email = str(claims["email"]).strip().lower()
    name = str(claims.get("name") or "").strip() or email.split("@")[0]

    user = (
        db.query(User)
        .filter(func.lower(User.email) == email)
        .one_or_none()
    )
    if user is None:
        user = User(
            email=email,
            full_name=name,
            password_hash=UNUSABLE_PASSWORD,
            role=role,
            must_change_password=False,
            is_active=True,
        )
        db.add(user)
    else:
        user.full_name = name
        user.role = role
        # A portal-vouched sign-in must not be blocked by a local prompt that
        # the person has no password to satisfy.
        user.must_change_password = False
        if not user.is_active:
            raise PortalSSOError(
                "That account is deactivated in Coding Clinic. Ask your administrator."
            )
    db.commit()
    db.refresh(user)
    return user


# ---------------------------------------------------------------------------
# Cohort
# ---------------------------------------------------------------------------
# The portal scopes everything by batch, Rounds scopes everything by batch,
# and until these two agree on which batch a person is in, somebody arriving
# from the portal lands on an empty dashboard and has to be enrolled by hand.
#
# The token does NOT carry the batch — its claims are sub, email, name, role,
# programs, exp — so it has to be asked for. The portal answers
# GET /user/batch for the bearer of a token, keyed on the email in it.
#
# Everything below fails soft, deliberately. A portal that is slow, down or
# misconfigured must not stop a consultant opening a challenge they are
# already enrolled on. The worst outcome of a failure here is that enrolment
# is not updated this time.

import json as _json
import logging
import urllib.error
import urllib.request

from .models import Batch, Enrollment

log = logging.getLogger("rounds.portal_sso")


def fetch_portal_batch(token: str) -> dict | None:
    """Ask the portal which cohort this token's owner is in.

    Returns the portal's batch object, or None when there is no batch, the
    lookup is switched off, or anything at all goes wrong.
    """
    base = settings.portal_api_base.strip().rstrip("/")
    if not base:
        return None
    request = urllib.request.Request(
        f"{base}/user/batch",
        headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
    )
    try:
        with urllib.request.urlopen(
            request, timeout=settings.portal_api_timeout_sec
        ) as response:
            if response.status != 200:
                log.warning("portal /user/batch returned %s", response.status)
                return None
            payload = _json.loads(response.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, ValueError, OSError) as exc:
        # Includes connection refused, DNS failure, timeout and malformed JSON.
        log.warning("portal /user/batch unavailable: %s", exc)
        return None

    batch = payload.get("batch") if isinstance(payload, dict) else None
    return batch if isinstance(batch, dict) and batch.get("batch_id") else None


def sync_enrolment(db: Session, user: User, token: str) -> str | None:
    """Enrol a portal user in the Rounds batch linked to their portal cohort.

    Returns a short description of what happened, for the log. None when
    there was nothing to do.

    It only ever ADDS an enrolment. It does not remove someone from a batch
    they were moved out of on the portal, because an enrolment here is what
    ties their submissions to a cohort, and quietly dropping it would hide
    work they have already done. Removing people stays a deliberate act by an
    instructor.

    It does not create a Rounds batch either. An unlinked portal cohort means
    an instructor has not said which challenge set it should get, and
    inventing an empty batch would just move the confusion somewhere less
    visible.
    """
    portal_batch = fetch_portal_batch(token)
    if portal_batch is None:
        return None

    portal_batch_id = str(portal_batch.get("batch_id"))
    batch = (
        db.query(Batch)
        .filter(Batch.portal_batch_id == portal_batch_id)
        .one_or_none()
    )
    if batch is None:
        name = portal_batch.get("batch_name") or portal_batch_id
        log.info(
            "portal cohort %r (%s) is not linked to any Rounds batch — %s not enrolled",
            name, portal_batch_id, user.email,
        )
        return f"unlinked portal cohort {name!r}"

    already = (
        db.query(Enrollment)
        .filter(Enrollment.user_id == user.id, Enrollment.batch_id == batch.id)
        .one_or_none()
    )
    if already is not None:
        return None

    db.add(Enrollment(user_id=user.id, batch_id=batch.id))
    db.commit()
    log.info("enrolled %s in %r from portal cohort %s", user.email, batch.name, portal_batch_id)
    return f"enrolled in {batch.name!r}"

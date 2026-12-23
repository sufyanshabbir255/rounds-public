"""Instructor alerts: assessment violations that are worth looking at now.

WHAT COUNTS AS AN ALERT, and why it is only this one thing.

An alert is a submission whose `focus_flagged` is set — a trainee who left the
page more times than the limit DURING AN ASSESSMENT-MODE CHALLENGE. That flag
is raised in `authorship.py`, and assessment mode is off by default.

Everything else the editor notices is deliberately NOT an alert. Leaving the
page during ordinary homework is not a violation: this course is done at home
over days, and someone alt-tabbing to read the lesson file is doing exactly
what was asked of them. The telemetry cannot tell that apart from anything
else, so treating it as a violation would fire on most of the class and teach
the instructor to ignore the badge — which is worse than having no badge. The
other authorship signals (pastes, peer similarity, fast submits) stay on the
submission page where they can be read with the code in front of you; they are
questions worth asking, not events worth interrupting someone for.

WHAT AN ALERT IS NOT. It is not a verdict, and nothing here disqualifies a
submission or destroys work. The editor knows the trainee left the page; it
never knows where they went, and a second screen or a phone triggers none of
it. Read it as a prompt to go and look at the submission, not as proof.

SEEN STATE is per instructor (`User.alerts_seen_at`), so two instructors
sharing a batch cannot clear each other's badge. NULL means never opened, so
every existing flag counts as unseen.

This module is READ-ONLY apart from `mark_seen`, and it is called from the
page header on every admin render — `unseen_count` therefore swallows its own
errors and returns 0. A badge that fails should cost a badge, not the page.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import func
from sqlalchemy.orm import Session, joinedload

from .models import AuthorshipSignals, Submission, User


def _flagged(db: Session):
    """Every submission flagged for leaving the page during an assessment."""
    return (
        db.query(Submission)
        .join(AuthorshipSignals, AuthorshipSignals.submission_id == Submission.id)
        .filter(AuthorshipSignals.focus_flagged.is_(True))
    )


def unseen_count(db: Session, user: User) -> int:
    """How many flagged submissions this instructor has not looked at yet.

    Called from the header on every admin page render, so it must never be
    the reason a page fails to load.
    """
    try:
        if not user or not user.is_admin:
            return 0
        q = _flagged(db).with_entities(func.count(Submission.id))
        if user.alerts_seen_at is not None:
            q = q.filter(Submission.created_at > user.alerts_seen_at)
        return q.scalar() or 0
    except Exception:
        return 0


def recent(db: Session, user: User, limit: int = 50) -> list[dict]:
    """The flagged submissions, newest first, with what the instructor needs
    to decide whether to open one: who, which challenge, how badly, when.

    `is_new` is resolved here rather than in the template because the template
    would otherwise need the cutoff and the comparison, and the cutoff is only
    meaningful next to the query that used it.
    """
    seen_at = user.alerts_seen_at
    rows = (
        _flagged(db)
        .options(
            joinedload(Submission.user),
            joinedload(Submission.challenge),
            joinedload(Submission.signals),
            joinedload(Submission.batch),
        )
        .order_by(Submission.created_at.desc())
        .limit(limit)
        .all()
    )
    out = []
    for s in rows:
        sig = s.signals
        out.append({
            "submission": s,
            "trainee": s.user,
            "challenge": s.challenge,
            "batch": s.batch,
            "when": s.created_at,
            "focus_losses": sig.focus_losses if sig else 0,
            "longest_away_seconds": sig.longest_away_seconds if sig else 0,
            "longest_away": _away(sig.longest_away_seconds) if sig else "",
            "is_new": seen_at is None or s.created_at > seen_at,
        })
    return out


def _away(seconds: int) -> str:
    """A single absence, in units someone reads at a glance.

    Raw seconds are fine at "40s" and useless at "150s" — the reader has to do
    arithmetic to work out that it is two and a half minutes, which is exactly
    the number that decides whether this is worth following up.
    """
    if seconds < 60:
        return f"{seconds}s"
    minutes, rest = divmod(seconds, 60)
    if minutes < 10 and rest:
        return f"{minutes}m {rest}s"
    return f"{minutes}m"


def mark_seen(db: Session, user: User) -> None:
    """Called when the instructor opens the alerts page."""
    user.alerts_seen_at = datetime.utcnow()
    db.commit()

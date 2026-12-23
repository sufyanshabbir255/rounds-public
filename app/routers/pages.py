"""Trainee-facing pages: dashboard, topics, challenges, submitting, history."""

from __future__ import annotations

import json
import time
from collections import defaultdict, deque

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse
from sqlalchemy.orm import Session, joinedload

from .. import urls
from ..auth import require_user
from ..config import settings
from ..db import get_db
from .. import analytics
from ..authorship import FOCUS_LIMIT, record_signals


def analytics_focus_limit() -> int:
    """Kept in one place so the number the trainee is shown and the number the
    grader judges by can never drift apart."""
    return FOCUS_LIMIT
from ..grader.grade import grade_submission, normalise
from ..grader.sandbox import get_runner
from ..models import (
    Assignment,
    Batch,
    Challenge,
    ChallengeView,
    Comment,
    Enrollment,
    Submission,
    Topic,
    User,
)
from ..templating import templates

router = APIRouter()


# ---------------------------------------------------------------------------
# Rate limiting
# ---------------------------------------------------------------------------
# Every submission spawns real processes, so an unthrottled submit button is a
# denial-of-service button. In-memory and per-process, which is fine for one
# uvicorn worker; if you ever scale to several, move this to the database or
# Redis or it silently stops limiting.
_recent: dict[int, deque[float]] = defaultdict(deque)


def _rate_limited(user_id: int) -> bool:
    window = 60.0
    now = time.monotonic()
    hits = _recent[user_id]
    while hits and now - hits[0] > window:
        hits.popleft()
    if len(hits) >= settings.submit_rate_per_minute:
        return True
    hits.append(now)
    return False


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def active_batch(db: Session, user: User) -> Batch | None:
    """The batch a trainee is currently working in — their most recent
    non-archived enrolment."""
    enrolment = (
        db.query(Enrollment)
        .join(Batch)
        .filter(Enrollment.user_id == user.id, Batch.is_archived == False)  # noqa: E712
        .order_by(Enrollment.joined_at.desc())
        .first()
    )
    return enrolment.batch if enrolment else None


def assigned_challenges(db: Session, batch: Batch | None) -> list[Challenge]:
    """Only what this batch has actually been set.

    This is what enforces the course's no-forward-references rule per cohort:
    a batch three topics in cannot open (or accidentally be shown) challenge 09.
    """
    if batch is None:
        return []
    return (
        db.query(Challenge)
        .join(Assignment, Assignment.challenge_id == Challenge.id)
        .options(joinedload(Challenge.topic))
        .filter(Assignment.batch_id == batch.id, Challenge.is_published == True)  # noqa: E712
        .order_by(Challenge.id)
        .all()
    )


def best_submissions(db: Session, user: User, batch: Batch | None) -> dict[int, Submission]:
    if batch is None:
        return {}
    rows = (
        db.query(Submission)
        .filter(
            Submission.user_id == user.id,
            Submission.batch_id == batch.id,
            Submission.is_best == True,  # noqa: E712
        )
        .all()
    )
    return {s.challenge_id: s for s in rows}


# ---------------------------------------------------------------------------
# Pages
# ---------------------------------------------------------------------------

@router.get("/dashboard")
def dashboard(request: Request, user: User = Depends(require_user),
              db: Session = Depends(get_db)):
    if user.is_admin:
        return urls.redirect("/admin", 303)

    batch = active_batch(db, user)
    challenges = assigned_challenges(db, batch)
    best = best_submissions(db, user, batch)

    solved = sum(1 for c in challenges if best.get(c.id) and best[c.id].score_percent == 100)
    attempted = sum(1 for c in challenges if c.id in best)

    my_submissions = (
        db.query(Submission)
        .filter(Submission.user_id == user.id,
                Submission.batch_id == batch.id if batch else False)
        .all()
    ) if batch else []

    partial = sum(1 for c in challenges
                  if best.get(c.id) and 0 < best[c.id].score_percent < 100)
    failed = sum(1 for c in challenges
                 if best.get(c.id) and best[c.id].score_percent == 0)

    # The landing page carries the motivation, not a page behind a tab. A
    # trainee opens this first and often only this.
    perf = trophies = board = mom = None
    if batch and challenges:
        ordered = sorted(my_submissions, key=lambda s: s.created_at)
        perf = analytics.trainee_performance(db, batch, user, challenges, ordered)
        trophies = analytics.trophies(challenges, ordered)
        mom = analytics.momentum(challenges, ordered)
        peers = (
            db.query(User)
            .join(Enrollment, Enrollment.user_id == User.id)
            .filter(Enrollment.batch_id == batch.id)
            .all()
        )
        board = analytics.leaderboard(db, batch, peers, challenges, viewer=user)

    return templates.TemplateResponse(
        request, "dashboard.html",
        {
            "user": user,
            "batch": batch,
            "challenges": challenges,
            "best": best,
            "solved": solved,
            "attempted": attempted,
            "partial": partial,
            "failed": failed,
            "untried": len(challenges) - attempted,
            "total_attempts": len(my_submissions),
            "breakdown": analytics.topic_breakdown(challenges, best),
            "perf": perf,
            "trophies": trophies,
            "board": board,
            "momentum": mom,
        },
    )


@router.get("/topics")
def topic_list(request: Request, user: User = Depends(require_user),
               db: Session = Depends(get_db)):
    batch = active_batch(db, user)

    if user.is_admin:
        topics = db.query(Topic).order_by(Topic.number).all()
    else:
        # A trainee sees only topics that have a challenge assigned to their
        # batch — same no-forward-references guarantee as above.
        assigned_topic_ids = {c.topic_id for c in assigned_challenges(db, batch)}
        topics = (
            db.query(Topic)
            .filter(Topic.id.in_(assigned_topic_ids or {-1}), Topic.is_published == True)  # noqa: E712
            .order_by(Topic.number)
            .all()
        )

    # Which of these the trainee has already solved. The page listed every
    # topic and every challenge with no indication of where they stood, so it
    # answered "what is the course" but not "what have I done" — and the
    # second is the question someone opens it with.
    best = best_submissions(db, user, batch)

    return templates.TemplateResponse(
        request, "topics.html",
        {"user": user, "batch": batch, "topics": topics, "best": best},
    )


@router.get("/challenge/{slug}")
def challenge_detail(slug: str, request: Request,
                     user: User = Depends(require_user),
                     db: Session = Depends(get_db)):
    challenge = (
        db.query(Challenge)
        .options(joinedload(Challenge.topic), joinedload(Challenge.test_cases))
        .filter(Challenge.slug == slug)
        .one_or_none()
    )
    if challenge is None:
        raise HTTPException(404)

    batch = active_batch(db, user)

    if not user.is_admin:
        allowed = {c.id for c in assigned_challenges(db, batch)}
        if challenge.id not in allowed:
            raise HTTPException(
                403, "That challenge hasn't been assigned to your batch yet."
            )

    # Stamp the first time THIS server handed THIS challenge to THIS trainee.
    # Every other authorship signal is client-side and forgeable; this one is
    # our own clock on both ends. Only the first open counts — reopening later
    # must not reset it, or it would measure the last visit instead of how long
    # they have had the problem.
    if batch is not None and not user.is_admin:
        seen = (
            db.query(ChallengeView)
            .filter(
                ChallengeView.user_id == user.id,
                ChallengeView.challenge_id == challenge.id,
                ChallengeView.batch_id == batch.id,
            )
            .first()
        )
        if seen is None:
            db.add(ChallengeView(user_id=user.id, challenge_id=challenge.id,
                                 batch_id=batch.id))
            try:
                db.commit()
            except Exception:
                # A double-click can race two inserts past the check; the unique
                # constraint catches it and the existing row is the right one.
                db.rollback()

    history = (
        db.query(Submission)
        .filter(
            Submission.user_id == user.id,
            Submission.challenge_id == challenge.id,
        )
        .order_by(Submission.created_at.desc())
        .limit(20)
        .all()
    )

    latest = history[0] if history else None
    prefill = latest.code if latest else challenge.starter_code

    return templates.TemplateResponse(
        request, "challenge.html",
        {
            "user": user,
            "batch": batch,
            "challenge": challenge,
            # Only visible test cases reach the template — hidden ones are the
            # grading set and must never be rendered.
            "samples": [t for t in challenge.test_cases if not t.is_hidden],
            "hidden_count": sum(1 for t in challenge.test_cases if t.is_hidden),
            "history": history,
            "prefill": prefill,
            "focus_limit": analytics_focus_limit(),
        },
    )


@router.post("/challenge/{slug}/submit")
def submit(slug: str, request: Request, code: str = Form(...),
           telemetry: str = Form(""),
           user: User = Depends(require_user), db: Session = Depends(get_db)):
    challenge = db.query(Challenge).filter(Challenge.slug == slug).one_or_none()
    if challenge is None:
        raise HTTPException(404)

    batch = active_batch(db, user)
    if batch is None:
        raise HTTPException(403, "You're not enrolled in an active batch.")

    if not user.is_admin:
        allowed = {c.id for c in assigned_challenges(db, batch)}
        if challenge.id not in allowed:
            raise HTTPException(403, "That challenge isn't assigned to your batch.")

    if len(code.encode("utf-8")) > settings.max_code_bytes:
        raise HTTPException(413, "That's a lot of code — over the size limit.")

    if _rate_limited(user.id):
        raise HTTPException(
            429, "Too many submissions in the last minute. Give it a moment."
        )

    submission = Submission(
        user_id=user.id,
        challenge_id=challenge.id,
        batch_id=batch.id,
        code=code,
    )
    db.add(submission)
    db.commit()
    db.refresh(submission)

    grade_submission(db, submission)

    # Authorship signals: how the code was written, not whether it's right.
    # Never allowed to break a submission — a trainee's graded work must not be
    # lost because the telemetry payload was malformed.
    try:
        payload = json.loads(telemetry) if telemetry else {}
        if not isinstance(payload, dict):
            payload = {}
    except (ValueError, TypeError):
        payload = {}
    try:
        record_signals(db, submission, payload)
    except Exception:  # noqa: BLE001 - deliberately swallowed, see above
        pass

    return urls.redirect(f"/submission/{submission.id}", 303)


@router.post("/challenge/{slug}/run")
def run_samples(slug: str, code: str = Form(...),
                user: User = Depends(require_user), db: Session = Depends(get_db)):
    """Dry run against the VISIBLE sample tests only. Records nothing.

    Lets a trainee iterate without every attempt landing in their history —
    which makes the submission log a record of real attempts rather than noise,
    and takes the fear out of pressing the button.
    """
    challenge = db.query(Challenge).filter(Challenge.slug == slug).one_or_none()
    if challenge is None:
        raise HTTPException(404)

    batch = active_batch(db, user)
    if not user.is_admin:
        allowed = {c.id for c in assigned_challenges(db, batch)}
        if challenge.id not in allowed:
            raise HTTPException(403, "That challenge isn't assigned to your batch.")

    if len(code.encode("utf-8")) > settings.max_code_bytes:
        raise HTTPException(413, "That's a lot of code — over the size limit.")

    # Dry runs spawn real sandboxes, so they share the submission rate limit.
    if _rate_limited(user.id):
        raise HTTPException(429, "Too many runs in the last minute. Give it a moment.")

    runner = get_runner(settings.sandbox_backend)
    if runner.name == "disabled":
        # One clear sentence, rendered by editor.js as a notice, rather than a
        # row of red "Failed" pills that read as the trainee's mistake.
        raise HTTPException(503, runner.MESSAGE)
    time_limit = min(challenge.time_limit_sec, settings.max_time_limit_sec)
    memory_limit = min(challenge.memory_limit_mb, settings.max_memory_limit_mb)

    # Visible cases only, so a dry run never sends hidden inputs anywhere.
    visible = [t for t in sorted(challenge.test_cases, key=lambda t: t.ordering)
               if not t.is_hidden]
    runs = runner.run_many(code, [t.stdin for t in visible], time_limit, memory_limit)
    results = []
    for test, run in zip(visible, runs):
        results.append({
            "name": test.name,
            "passed": run.ok and normalise(run.stdout) == normalise(test.expected_stdout),
            "stdin": test.stdin,
            "expected": test.expected_stdout,
            "actual": run.stdout,
            "stderr": run.stderr if not run.timed_out else
                      f"Timed out after {time_limit}s.",
            "runtime_ms": run.runtime_ms,
        })

    return JSONResponse({"results": results})


@router.post("/submission/{submission_id}/comment")
def add_comment(submission_id: int, body: str = Form(...),
                parent_id: str = Form(""),
                user: User = Depends(require_user), db: Session = Depends(get_db)):
    """Comment on a submission. Instructors and the author can both post."""
    submission = db.get(Submission, submission_id)
    if submission is None:
        raise HTTPException(404)
    if submission.user_id != user.id and not user.is_admin:
        raise HTTPException(403, "That isn't your submission.")
    if not body.strip():
        return urls.redirect(f"/submission/{submission_id}", 303)

    db.add(Comment(
        submission_id=submission.id,
        author_id=user.id,
        parent_id=int(parent_id) if parent_id.strip().isdigit() else None,
        body=body.strip()[:8000],
    ))
    db.commit()
    return urls.redirect(f"/submission/{submission_id}#comments", 303)


@router.get("/submission/{submission_id}")
def submission_detail(submission_id: int, request: Request,
                      user: User = Depends(require_user),
                      db: Session = Depends(get_db)):
    submission = (
        db.query(Submission)
        .options(
            joinedload(Submission.results),
            joinedload(Submission.challenge),
            joinedload(Submission.user),
            joinedload(Submission.signals),
            joinedload(Submission.comments).joinedload(Comment.author),
        )
        .filter(Submission.id == submission_id)
        .one_or_none()
    )
    if submission is None:
        raise HTTPException(404)

    # A trainee may only ever read their own work.
    if submission.user_id != user.id and not user.is_admin:
        raise HTTPException(403, "That isn't your submission.")

    by_case = {r.test_case_id: r for r in submission.results}
    cases = sorted(submission.challenge.test_cases, key=lambda t: t.ordering)

    return templates.TemplateResponse(
        request, "submission.html",
        {
            "user": user,
            "submission": submission,
            "cases": cases,
            "by_case": by_case,
            "top_comments": [c for c in submission.comments if c.parent_id is None],
            "replies": {
                c.id: [r for r in submission.comments if r.parent_id == c.id]
                for c in submission.comments
            },
        },
    )


@router.get("/profile")
def profile(request: Request, user: User = Depends(require_user),
            db: Session = Depends(get_db)):
    """A trainee's own standing: tier, trophies, and where they sit in the batch.

    The leaderboard here is visible to every trainee in the batch by design —
    see analytics.leaderboard() for how it is shaped to motivate without
    shaming the bottom of the table.
    """
    batch = active_batch(db, user)
    challenges = assigned_challenges(db, batch)

    if batch is None or not challenges:
        return templates.TemplateResponse(
            request, "profile.html",
            {"user": user, "batch": batch, "perf": None,
             "trophies": [], "board": {"rows": [], "me": None, "chasing": None}},
        )

    mine = (
        db.query(Submission)
        .filter(Submission.batch_id == batch.id, Submission.user_id == user.id)
        .order_by(Submission.created_at)
        .all()
    )
    trainees = (
        db.query(User)
        .join(Enrollment, Enrollment.user_id == User.id)
        .filter(Enrollment.batch_id == batch.id)
        .all()
    )

    return templates.TemplateResponse(
        request, "profile.html",
        {
            "user": user, "batch": batch,
            "perf": analytics.trainee_performance(db, batch, user, challenges, mine),
            "trophies": analytics.trophies(challenges, mine),
            "board": analytics.leaderboard(db, batch, trainees, challenges, viewer=user),
        },
    )


@router.get("/my-progress")
def my_progress(request: Request, user: User = Depends(require_user),
                db: Session = Depends(get_db)):
    """A trainee's own history across every batch they've been in."""
    enrolments = (
        db.query(Enrollment)
        .options(joinedload(Enrollment.batch))
        .filter(Enrollment.user_id == user.id)
        .order_by(Enrollment.joined_at.desc())
        .all()
    )

    per_batch = []
    for enrolment in enrolments:
        challenges = assigned_challenges(db, enrolment.batch)
        best = best_submissions(db, user, enrolment.batch)
        solved = sum(1 for c in challenges
                     if best.get(c.id) and best[c.id].score_percent == 100)
        partial = sum(1 for c in challenges
                      if best.get(c.id) and 0 < best[c.id].score_percent < 100)
        failed = sum(1 for c in challenges
                     if best.get(c.id) and best[c.id].score_percent == 0)
        per_batch.append({
            "batch": enrolment.batch,
            "challenges": challenges,
            "best": best,
            "solved": solved,
            "partial": partial,
            "failed": failed,
            "untried": len(challenges) - solved - partial - failed,
        })

    return templates.TemplateResponse(
        request, "my_progress.html", {"user": user, "per_batch": per_batch}
    )

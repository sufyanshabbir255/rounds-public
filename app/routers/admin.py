"""
Instructor pages: batches, trainees, content authoring, and results.

The results grid is the centre of gravity here — it's the answer to "go back to
batch 1 and see everyone." Because every submission stores its batch_id, an
archived batch from three years ago renders exactly the same as the live one.
"""

from __future__ import annotations

import secrets
import string
from datetime import datetime

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import func
from sqlalchemy.orm import Session, joinedload

from .. import alerts as alerts_mod
from .. import analytics
from .. import urls
from ..auth import hash_password, require_admin
from ..db import get_db
from ..models import (
    Assignment,
    Batch,
    Challenge,
    Difficulty,
    Enrollment,
    Role,
    Submission,
    SubmissionStatus,
    TestCase,
    Topic,
    User,
)
from ..templating import templates
# Shared with the trainee-facing pages so both sides apply the same
# no-forward-references rule to the same batch.
from .pages import assigned_challenges

router = APIRouter(prefix="/admin")


def slugify(text: str) -> str:
    keep = [c.lower() if c.isalnum() else "-" for c in text.strip()]
    slug = "".join(keep)
    while "--" in slug:
        slug = slug.replace("--", "-")
    return slug.strip("-") or "item"


def unique_slug(db: Session, model, base: str) -> str:
    slug, n = base, 2
    while db.query(model).filter(model.slug == slug).first():
        slug, n = f"{base}-{n}", n + 1
    return slug


def temp_password(length: int = 10) -> str:
    """Readable temporary password — no l/1/O/0, since you'll read these aloud
    or paste them into a chat."""
    alphabet = "".join(c for c in string.ascii_letters + string.digits
                       if c not in "lI1O0")
    return "".join(secrets.choice(alphabet) for _ in range(length))


# ---------------------------------------------------------------------------
# Overview
# ---------------------------------------------------------------------------

@router.get("/alerts")
def alerts_page(request: Request,
                admin: User = Depends(require_admin),
                db: Session = Depends(get_db)):
    """Assessment violations, newest first.

    Opening this page is what marks them seen, which is why the rows are read
    BEFORE `mark_seen` runs — `recent()` resolves each row's "New" badge
    against the old cutoff, so the visit that clears the count still shows you
    which ones were new when you arrived. Mark first and the page would
    always render as if you had already read everything.
    """
    rows = alerts_mod.recent(db, admin)
    alerts_mod.mark_seen(db, admin)
    return templates.TemplateResponse(
        request, "admin/alerts.html", {"user": admin, "alerts": rows}
    )


@router.get("")
def admin_home(request: Request, admin: User = Depends(require_admin),
               db: Session = Depends(get_db)):
    batches = db.query(Batch).order_by(Batch.is_archived, Batch.id.desc()).all()
    stats = {
        "trainees": db.query(User).filter(User.role == Role.trainee).count(),
        "topics": db.query(Topic).count(),
        "challenges": db.query(Challenge).count(),
        "submissions": db.query(Submission).count(),
    }
    counts = dict(
        db.query(Enrollment.batch_id, func.count(Enrollment.id))
        .group_by(Enrollment.batch_id).all()
    )

    # One extra figure per batch so the landing page says how each cohort is
    # actually doing, rather than just that it exists.
    summary = {}
    for b in batches:
        assigned = db.query(Assignment).filter(Assignment.batch_id == b.id).count()
        trainees = counts.get(b.id, 0)
        solved = (
            db.query(Submission)
            .filter(Submission.batch_id == b.id,
                    Submission.is_best == True,  # noqa: E712
                    Submission.status == SubmissionStatus.accepted)
            .count()
        )
        possible = assigned * trainees
        summary[b.id] = {
            "assigned": assigned,
            "solved": solved,
            "possible": possible,
            "percent": round(100 * solved / possible) if possible else 0,
            "mix": analytics.outcome_mix(db, b.id),
        }

    return templates.TemplateResponse(
        request, "admin/home.html",
        {"user": admin, "batches": batches, "stats": stats,
         "counts": counts, "summary": summary},
    )


# ---------------------------------------------------------------------------
# Batches
# ---------------------------------------------------------------------------

@router.post("/batches")
def create_batch(name: str = Form(...), description: str = Form(""),
                 starts_on: str = Form(""),
                 admin: User = Depends(require_admin),
                 db: Session = Depends(get_db)):
    batch = Batch(
        name=name.strip(),
        slug=unique_slug(db, Batch, slugify(name)),
        description=description.strip(),
        starts_on=datetime.fromisoformat(starts_on) if starts_on else None,
    )
    db.add(batch)
    db.commit()
    return urls.redirect(f"/admin/batch/{batch.slug}", 303)


@router.post("/batch/{slug}/portal-link")
def set_portal_link(slug: str, portal_batch_id: str = Form(""),
                    admin: User = Depends(require_admin),
                    db: Session = Depends(get_db)):
    """Point this batch at a cohort in the training portal, or unlink it.

    Once set, a consultant who arrives from the portal in that cohort is
    enrolled here automatically instead of landing on an empty dashboard.

    The id is unique across batches, so claiming one that another batch
    already holds is refused rather than silently moving it — otherwise two
    instructors could quietly fight over where a cohort's people land.
    """
    batch = db.query(Batch).filter(Batch.slug == slug).one_or_none()
    if batch is None:
        raise HTTPException(404)

    value = portal_batch_id.strip() or None
    if value is not None:
        clash = (
            db.query(Batch)
            .filter(Batch.portal_batch_id == value, Batch.id != batch.id)
            .one_or_none()
        )
        if clash is not None:
            raise HTTPException(
                409,
                f"That portal cohort is already linked to {clash.name!r}. "
                "Unlink it there first.",
            )

    batch.portal_batch_id = value
    db.commit()
    return urls.redirect(f"/admin/batch/{batch.slug}?view=manage", 303)


@router.post("/batch/{slug}/archive")
def toggle_archive(slug: str, admin: User = Depends(require_admin),
                   db: Session = Depends(get_db)):
    batch = db.query(Batch).filter(Batch.slug == slug).one_or_none()
    if batch is None:
        raise HTTPException(404)
    # Archiving never deletes anything — results stay fully readable.
    batch.is_archived = not batch.is_archived
    db.commit()
    return urls.redirect(f"/admin/batch/{batch.slug}", 303)


@router.get("/batch/{slug}")
def batch_detail(slug: str, request: Request,
                 trainee: int | None = None, view: str = "overview",
                 admin: User = Depends(require_admin),
                 db: Session = Depends(get_db)):
    """The cohort workspace: a persistent roster on the left, one pane on the right.

    Master-detail rather than one long scroll. The instructor's real unit of
    work is a PERSON, so the roster never leaves the screen and the right pane
    is whatever they picked — a trainee's record, the cohort charts, the
    results grid, or the management forms. Nothing scrolls away to get back.

    State lives entirely in the query string (?trainee= / ?view=), so every
    pane is linkable and the back button behaves.
    """
    batch = db.query(Batch).filter(Batch.slug == slug).one_or_none()
    if batch is None:
        raise HTTPException(404)

    trainees = (
        db.query(User)
        .join(Enrollment, Enrollment.user_id == User.id)
        .filter(Enrollment.batch_id == batch.id)
        .order_by(User.full_name)
        .all()
    )

    challenges = (
        db.query(Challenge)
        .join(Assignment, Assignment.challenge_id == Challenge.id)
        .options(joinedload(Challenge.topic))
        .filter(Assignment.batch_id == batch.id)
        .order_by(Challenge.id)
        .all()
    )

    # One query for the whole grid rather than one per cell.
    best_rows = (
        db.query(Submission)
        .filter(Submission.batch_id == batch.id, Submission.is_best == True)  # noqa: E712
        .all()
    )
    grid = {(s.user_id, s.challenge_id): s for s in best_rows}

    attempts = dict(
        db.query(Submission.user_id, func.count(Submission.id))
        .filter(Submission.batch_id == batch.id)
        .group_by(Submission.user_id).all()
    )
    seen = analytics.last_seen(db, batch.id)

    roster = []
    for t in trainees:
        solved = sum(
            1 for c in challenges
            if (s := grid.get((t.id, c.id))) and s.score_percent == 100
        )
        roster.append({
            "user": t,
            "solved": solved,
            "attempts": attempts.get(t.id, 0),
            "percent": round(100 * solved / len(challenges)) if challenges else 0,
            "seen": seen.get(t.id),
        })
    roster.sort(key=lambda r: (-r["solved"], r["user"].full_name))

    submission_count = (
        db.query(Submission).filter(Submission.batch_id == batch.id).count()
    )

    ctx = {
        "user": admin, "batch": batch, "trainees": trainees,
        "challenges": challenges, "grid": grid, "roster": roster,
        "view": view, "selected": None,
        "submission_count": submission_count,
        # A batch is only "set up" once it has both people and work. Either
        # missing means the cockpit has nothing to show, so the page becomes a
        # setup guide instead of a dashboard with empty charts in it.
        "is_setup": bool(trainees and challenges),
        "attention": analytics.attention(db, batch, trainees, challenges, grid),
        "solved_total": sum(r["solved"] for r in roster),
        "possible_total": len(trainees) * len(challenges),
    }

    # A batch that isn't set up yet shows the setup guide, which needs the
    # list of challenges it could assign.
    if not ctx["is_setup"]:
        ctx["setup_choices"] = (
            db.query(Challenge)
            .options(joinedload(Challenge.topic))
            .filter(Challenge.is_published == True)  # noqa: E712
            .order_by(Challenge.id)
            .all()
        )
        return templates.TemplateResponse(request, "admin/batch.html", ctx)

    # ---- right pane -------------------------------------------------------
    if trainee is not None:
        person = db.get(User, trainee)
        if person is None or person not in trainees:
            raise HTTPException(404, "That trainee isn't in this batch.")
        their = (
            db.query(Submission)
            .options(joinedload(Submission.challenge))
            .filter(Submission.batch_id == batch.id, Submission.user_id == person.id)
            .order_by(Submission.created_at)
            .all()
        )
        board = analytics.leaderboard(db, batch, trainees, challenges, viewer=person)
        ctx.update({
            "view": "trainee",
            "selected": person,
            "record": analytics.trainee_record(db, person, batch, challenges, their),
            "their_row": next(r for r in roster if r["user"].id == person.id),
            "their_total": len(their),
            # The same figures the trainee sees on their own profile. An
            # instructor reading someone's record and that person reading it
            # themselves must never see different numbers.
            "perf": analytics.trainee_performance(db, batch, person, challenges, their),
            "trophies": analytics.trophies(challenges, their),
            "board": board,
        })
    elif view == "manage":
        ctx["unassigned"] = (
            db.query(Challenge)
            .options(joinedload(Challenge.topic))
            .filter(~Challenge.id.in_([c.id for c in challenges] or [-1]))
            .order_by(Challenge.id)
            .all()
        )
    elif view != "grid":
        ctx["view"] = "overview"
        ctx.update({
            "difficulty": analytics.challenge_difficulty(challenges, grid, len(trainees)),
            "activity": analytics.activity(db, batch.id),
            "mix": analytics.outcome_mix(db, batch.id),
            "performance": analytics.performance(db, batch, trainees, challenges, grid),
        })

    return templates.TemplateResponse(request, "admin/batch.html", ctx)


# ---------------------------------------------------------------------------
# Trainees
# ---------------------------------------------------------------------------

@router.post("/batch/{slug}/trainees")
def add_trainees(slug: str, request: Request, names: str = Form(...),
                 admin: User = Depends(require_admin),
                 db: Session = Depends(get_db)):
    """Bulk-add trainees, one `Full Name, email@example.com` per line.

    Existing users are enrolled rather than duplicated, so someone who took an
    earlier batch keeps one account and one history.
    """
    batch = db.query(Batch).filter(Batch.slug == slug).one_or_none()
    if batch is None:
        raise HTTPException(404)

    created, enrolled, skipped = [], [], []

    for raw in names.splitlines():
        line = raw.strip()
        if not line:
            continue
        if "," in line:
            name, _, email = line.partition(",")
        else:
            # Bare email — derive a display name from the local part.
            email = line
            name = line.split("@")[0].replace(".", " ").replace("_", " ").title()
        name, email = name.strip(), email.strip().lower()

        if "@" not in email:
            skipped.append(f"{line} (no valid email)")
            continue

        user = db.query(User).filter(User.email == email).one_or_none()
        if user is None:
            pw = temp_password()
            user = User(
                email=email, full_name=name or email,
                password_hash=hash_password(pw),
                role=Role.trainee, must_change_password=True,
            )
            db.add(user)
            db.flush()
            created.append({"name": user.full_name, "email": email, "password": pw})

        already = db.query(Enrollment).filter(
            Enrollment.user_id == user.id, Enrollment.batch_id == batch.id
        ).first()
        if already:
            skipped.append(f"{email} (already in this batch)")
        else:
            db.add(Enrollment(user_id=user.id, batch_id=batch.id))
            enrolled.append(email)

    db.commit()

    # Temporary passwords are shown ONCE, here — they're hashed in the database
    # and cannot be recovered afterwards, only reset.
    return templates.TemplateResponse(
        request, "admin/trainees_added.html",
        {"user": admin, "batch": batch, "created": created,
         "enrolled": enrolled, "skipped": skipped},
    )


@router.post("/user/{user_id}/reset-password")
def reset_password(user_id: int, request: Request,
                   admin: User = Depends(require_admin),
                   db: Session = Depends(get_db)):
    target = db.get(User, user_id)
    if target is None:
        raise HTTPException(404)
    pw = temp_password()
    target.password_hash = hash_password(pw)
    target.must_change_password = True
    db.commit()
    return templates.TemplateResponse(
        request, "admin/password_reset.html",
        {"user": admin, "target": target, "password": pw},
    )


@router.get("/trainee/{user_id}")
def trainee_detail(user_id: int, request: Request,
                   admin: User = Depends(require_admin),
                   db: Session = Depends(get_db)):
    """One person's full history, across every batch they've ever been in."""
    target = db.get(User, user_id)
    if target is None:
        raise HTTPException(404)

    submissions = (
        db.query(Submission)
        .options(joinedload(Submission.challenge), joinedload(Submission.batch))
        .filter(Submission.user_id == target.id)
        .order_by(Submission.created_at.desc())
        .all()
    )
    enrolments = (
        db.query(Enrollment).options(joinedload(Enrollment.batch))
        .filter(Enrollment.user_id == target.id).all()
    )

    # Where this person actually stands, not just what they have typed.
    #
    # The page was a bare log: an instructor opened it asking "how is this one
    # doing?" and had to read a dozen rows and count. Every other view in the
    # app leads with a summary — the batch page, their own profile — and this
    # is the one place you look at a single person.
    #
    # Same card the trainee sees on their profile, built from the same helper,
    # so the instructor and the trainee are looking at one set of numbers
    # rather than two that might disagree.
    perf = None
    latest = max(enrolments, key=lambda e: e.joined_at) if enrolments else None
    if latest is not None:
        challenges = assigned_challenges(db, latest.batch)
        in_batch = [s for s in submissions if s.batch_id == latest.batch_id]
        perf = analytics.trainee_performance(
            db, latest.batch, target, challenges, in_batch
        )

    return templates.TemplateResponse(
        request, "admin/trainee.html",
        {"user": admin, "target": target,
         "submissions": submissions, "enrolments": enrolments,
         "perf": perf, "perf_batch": latest.batch if latest else None},
    )


@router.post("/submission/{submission_id}/note")
def review_note(submission_id: int, note: str = Form(""),
                admin: User = Depends(require_admin),
                db: Session = Depends(get_db)):
    """Your written feedback. Auto-grading says whether it WORKS; this is where
    you say whether it's any good."""
    submission = db.get(Submission, submission_id)
    if submission is None:
        raise HTTPException(404)
    submission.reviewer_note = note.strip()
    submission.reviewed_at = datetime.utcnow()
    db.commit()
    return urls.redirect(f"/submission/{submission_id}", 303)


# ---------------------------------------------------------------------------
# Content
# ---------------------------------------------------------------------------

@router.get("/content")
def content_home(request: Request, admin: User = Depends(require_admin),
                 db: Session = Depends(get_db)):
    topics = (
        db.query(Topic).options(joinedload(Topic.challenges))
        .order_by(Topic.number).all()
    )
    return templates.TemplateResponse(
        request, "admin/content.html", {"user": admin, "topics": topics}
    )


@router.post("/topics")
def create_topic(number: int = Form(...), title: str = Form(...),
                 summary: str = Form(""), teaching_file: str = Form(""),
                 admin: User = Depends(require_admin),
                 db: Session = Depends(get_db)):
    if db.query(Topic).filter(Topic.number == number).first():
        raise HTTPException(400, f"Topic {number} already exists.")
    topic = Topic(
        number=number, title=title.strip(),
        slug=unique_slug(db, Topic, slugify(f"{number:02d}-{title}")),
        summary=summary.strip(), teaching_file=teaching_file.strip() or None,
    )
    db.add(topic)
    db.commit()
    return urls.redirect("/admin/content", 303)


@router.get("/challenge/new")
def new_challenge_form(request: Request, topic_id: int | None = None,
                       admin: User = Depends(require_admin),
                       db: Session = Depends(get_db)):
    topics = db.query(Topic).order_by(Topic.number).all()
    return templates.TemplateResponse(
        request, "admin/challenge_form.html",
        {"user": admin, "topics": topics, "challenge": None,
         "selected_topic": topic_id},
    )


@router.get("/challenge/{challenge_id}/edit")
def edit_challenge_form(challenge_id: int, request: Request,
                        admin: User = Depends(require_admin),
                        db: Session = Depends(get_db)):
    challenge = db.get(Challenge, challenge_id)
    if challenge is None:
        raise HTTPException(404)
    topics = db.query(Topic).order_by(Topic.number).all()
    return templates.TemplateResponse(
        request, "admin/challenge_form.html",
        {"user": admin, "topics": topics, "challenge": challenge,
         "selected_topic": challenge.topic_id},
    )


@router.post("/challenge/save")
def save_challenge(
    request: Request,
    challenge_id: str = Form(""),
    topic_id: int = Form(...),
    title: str = Form(...),
    statement_md: str = Form(""),
    difficulty: str = Form("easy"),
    starter_code: str = Form(""),
    reference_solution: str = Form(""),
    time_limit_sec: float = Form(5.0),
    memory_limit_mb: int = Form(256),
    assessment_mode: str = Form(""),
    allow_paste: str = Form(""),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    if challenge_id:
        challenge = db.get(Challenge, int(challenge_id))
        if challenge is None:
            raise HTTPException(404)
    else:
        challenge = Challenge(slug=unique_slug(db, Challenge, slugify(title)))
        db.add(challenge)

    challenge.topic_id = topic_id
    challenge.title = title.strip()
    challenge.statement_md = statement_md
    challenge.difficulty = Difficulty(difficulty)
    challenge.starter_code = starter_code
    challenge.reference_solution = reference_solution
    challenge.time_limit_sec = time_limit_sec
    challenge.memory_limit_mb = memory_limit_mb
    challenge.assessment_mode = bool(assessment_mode)
    challenge.allow_paste = bool(allow_paste)
    db.commit()
    return urls.redirect(f"/admin/challenge/{challenge.id}/tests", 303)


@router.get("/challenge/{challenge_id}/tests")
def test_cases(challenge_id: int, request: Request,
               admin: User = Depends(require_admin),
               db: Session = Depends(get_db)):
    challenge = db.get(Challenge, challenge_id)
    if challenge is None:
        raise HTTPException(404)
    return templates.TemplateResponse(
        request, "admin/test_cases.html", {"user": admin, "challenge": challenge}
    )


@router.post("/challenge/{challenge_id}/tests")
def add_test_case(challenge_id: int, name: str = Form(""),
                  stdin: str = Form(""), expected_stdout: str = Form(""),
                  is_hidden: str = Form(""), points: int = Form(1),
                  admin: User = Depends(require_admin),
                  db: Session = Depends(get_db)):
    challenge = db.get(Challenge, challenge_id)
    if challenge is None:
        raise HTTPException(404)
    ordering = len(challenge.test_cases)
    db.add(TestCase(
        challenge_id=challenge.id,
        name=name.strip() or f"Test {ordering + 1}",
        stdin=stdin, expected_stdout=expected_stdout,
        is_hidden=bool(is_hidden), points=points, ordering=ordering,
    ))
    db.commit()
    return urls.redirect(f"/admin/challenge/{challenge_id}/tests", 303)


@router.post("/test/{test_id}/delete")
def delete_test_case(test_id: int, admin: User = Depends(require_admin),
                     db: Session = Depends(get_db)):
    test = db.get(TestCase, test_id)
    if test is None:
        raise HTTPException(404)
    challenge_id = test.challenge_id
    db.delete(test)
    db.commit()
    return urls.redirect(f"/admin/challenge/{challenge_id}/tests", 303)


@router.post("/challenge/{challenge_id}/verify")
def verify_reference(challenge_id: int, request: Request,
                     admin: User = Depends(require_admin),
                     db: Session = Depends(get_db)):
    """Run the answer key against this challenge's own test cases.

    This is the site's version of the course's `verify.sh` rule, and it exists
    because the failure it catches is nasty: a test case whose expected output
    is subtly wrong marks every correct trainee wrong, and you'd have no idea
    until someone complained. Run this before assigning anything.
    """
    from ..grader.grade import normalise
    from ..grader.sandbox import get_runner
    from ..config import settings as cfg

    challenge = db.get(Challenge, challenge_id)
    if challenge is None:
        raise HTTPException(404)

    runner = get_runner(cfg.sandbox_backend)
    tests = sorted(challenge.test_cases, key=lambda t: t.ordering)
    if not challenge.reference_solution.strip():
        tests = []
    runs = runner.run_many(
        challenge.reference_solution, [t.stdin for t in tests],
        min(challenge.time_limit_sec, cfg.max_time_limit_sec),
        min(challenge.memory_limit_mb, cfg.max_memory_limit_mb),
    )
    results = []
    for test, run in zip(tests, runs):
        results.append({
            "test": test,
            "passed": run.ok and normalise(run.stdout) == normalise(test.expected_stdout),
            "actual": run.stdout,
            "stderr": run.stderr,
            "timed_out": run.timed_out,
        })

    return templates.TemplateResponse(
        request, "admin/verify.html",
        {"user": admin, "challenge": challenge, "results": results},
    )


@router.post("/batch/{slug}/assign")
def assign_challenge(slug: str, challenge_id: int = Form(...),
                     admin: User = Depends(require_admin),
                     db: Session = Depends(get_db)):
    batch = db.query(Batch).filter(Batch.slug == slug).one_or_none()
    if batch is None:
        raise HTTPException(404)
    exists = db.query(Assignment).filter(
        Assignment.batch_id == batch.id, Assignment.challenge_id == challenge_id
    ).first()
    if not exists:
        db.add(Assignment(batch_id=batch.id, challenge_id=challenge_id))
        db.commit()
    return urls.redirect(f"/admin/batch/{slug}", 303)


@router.post("/batch/{slug}/unassign")
def unassign_challenge(slug: str, challenge_id: int = Form(...),
                       admin: User = Depends(require_admin),
                       db: Session = Depends(get_db)):
    batch = db.query(Batch).filter(Batch.slug == slug).one_or_none()
    if batch is None:
        raise HTTPException(404)
    assignment = db.query(Assignment).filter(
        Assignment.batch_id == batch.id, Assignment.challenge_id == challenge_id
    ).first()
    if assignment:
        # Removing an assignment hides the challenge from the batch; it does
        # NOT delete anyone's submissions.
        db.delete(assignment)
        db.commit()
    return urls.redirect(f"/admin/batch/{slug}", 303)

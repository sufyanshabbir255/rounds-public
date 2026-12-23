#!/usr/bin/env python
"""
Generate a realistic demo batch so the dashboards have something to show.

Charts designed against three rows of data lie to you — everything fits, nothing
overlaps, and no bar is ever long enough to collide with its label. This creates
a plausible cohort: a dozen trainees of genuinely different ability, submitting
over three weeks, with failures, retries and a few people who fell behind.

    rounds/.venv/bin/python rounds/demo_data.py           # add to existing data
    rounds/.venv/bin/python rounds/demo_data.py --reset    # wipe demo batch first

Deterministic: seeded RNG, so re-running gives the same cohort and screenshots
stay comparable.
"""

from __future__ import annotations

import argparse
import random
import sys
from datetime import timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.auth import hash_password  # noqa: E402
from app.authorship import record_signals  # noqa: E402
from app.db import SessionLocal, init_db  # noqa: E402
from app.grader.grade import grade_submission  # noqa: E402
from app.models import (  # noqa: E402
    Assignment, Batch, Challenge, Enrollment, Role, Submission, User, utcnow,
)

BATCH_SLUG = "batch-1-spring-2026"

PEOPLE = [
    # (name, email, ability 0-1 — chance of solving a given challenge)
    ("Ayesha Malik",    "ayesha@example.com",  0.95),
    ("Bilal Hussain",   "bilal@example.com",   0.90),
    ("Sara Ahmed",      "sara@example.com",    0.85),
    ("Ali Khan",        "ali@example.com",     0.80),
    ("Zara Sheikh",     "zara@example.com",    0.75),
    ("Hamza Iqbal",     "hamza@example.com",   0.70),
    ("Noor Fatima",     "noor@example.com",    0.62),
    ("Usman Tariq",     "usman@example.com",   0.55),
    ("Maryam Javed",    "maryam@example.com",  0.45),
    ("Faisal Raza",     "faisal@example.com",  0.35),
    ("Iqra Nawaz",      "iqra@example.com",    0.28),
    ("Danish Butt",     "danish@example.com",  0.20),
]

# Wrong answers that fail for DIFFERENT reasons, so the outcome mix isn't all
# one status. Each is a mistake a real beginner actually makes.
WRONG = [
    ("print(sum(scores) / n)", "prints only the average, wrong format"),
    ("n = int(input())\nscores = input().split()\nprint(f'Total: {sum(scores)}')",
     "forgot to cast — TypeError"),
    ("while True:\n    pass", "infinite loop"),
    ("n = int(input())\nprint(undefined_name)", "NameError"),
]


def partial_code(reference: str) -> str:
    """A near-miss: right logic, wrong output formatting."""
    return reference.replace(":.2f", "")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--reset", action="store_true",
                        help="delete the demo batch and its submissions first")
    args = parser.parse_args()

    rng = random.Random(20260826)   # fixed seed — same cohort every run
    init_db()
    db = SessionLocal()

    batch = db.query(Batch).filter(Batch.slug == BATCH_SLUG).one_or_none()
    if batch and args.reset:
        db.delete(batch)
        db.commit()
        batch = None

    if batch is None:
        batch = Batch(
            name="Batch 1 — Spring 2026",
            slug=BATCH_SLUG,
            description="Tuesday evenings. Twelve trainees from the ops team.",
            starts_on=utcnow() - timedelta(days=21),
        )
        db.add(batch)
        db.flush()

    # Assign every challenge that has test cases — the two non-deterministic
    # ones (04, 08) can't be auto-graded, so assigning them would just show as
    # a column nobody can pass.
    gradable = [c for c in db.query(Challenge).order_by(Challenge.id).all() if c.test_cases]
    for challenge in gradable:
        exists = db.query(Assignment).filter_by(
            batch_id=batch.id, challenge_id=challenge.id
        ).first()
        if not exists:
            db.add(Assignment(batch_id=batch.id, challenge_id=challenge.id))
    db.commit()
    print(f"batch: {batch.name}  ({len(gradable)} challenges assigned)")

    trainees = []
    for name, email, ability in PEOPLE:
        user = db.query(User).filter(User.email == email).one_or_none()
        if user is None:
            user = User(email=email, full_name=name,
                        password_hash=hash_password("demo"), role=Role.trainee)
            db.add(user)
            db.flush()
        if not db.query(Enrollment).filter_by(user_id=user.id, batch_id=batch.id).first():
            db.add(Enrollment(user_id=user.id, batch_id=batch.id))
        trainees.append((user, ability))
    db.commit()
    print(f"trainees: {len(trainees)}")

    made = 0
    for user, ability in trainees:
        # Weaker trainees also get through fewer challenges — falling behind is
        # as much about volume as accuracy, and the charts should show that.
        reach = max(2, round(len(gradable) * min(1.0, ability + 0.15)))

        for order, challenge in enumerate(gradable[:reach]):
            if db.query(Submission).filter_by(
                user_id=user.id, challenge_id=challenge.id, batch_id=batch.id
            ).first():
                continue

            reference = challenge.reference_solution
            if not reference.strip():
                continue

            # Later challenges are harder; ability decays a little across the course.
            solve_chance = ability - order * 0.03
            attempts = []

            if rng.random() > solve_chance:
                # Struggles: one or two failed attempts, maybe never solves it.
                for _ in range(rng.randint(1, 2)):
                    attempts.append(rng.choice(WRONG)[0])
                if rng.random() < ability:
                    attempts.append(reference)
            else:
                # Solves it, sometimes after a formatting near-miss first.
                if rng.random() < 0.45:
                    attempts.append(partial_code(reference))
                attempts.append(reference)

            day = timedelta(days=order * 1.6 + rng.uniform(0, 1.4))
            for i, code in enumerate(attempts):
                created = (utcnow() - timedelta(days=20)) + day + timedelta(minutes=i * 17)
                if created > utcnow():
                    created = utcnow() - timedelta(minutes=rng.randint(5, 600))

                submission = Submission(
                    user_id=user.id, challenge_id=challenge.id,
                    batch_id=batch.id, code=code, created_at=created,
                )
                db.add(submission)
                db.commit()
                db.refresh(submission)
                grade_submission(db, submission)
                # Keep created_at — grading doesn't touch it, but is_best updates
                # do, so re-assert it.
                submission.created_at = created
                db.commit()

                chars = len(code)
                pasted = chars if rng.random() < 0.25 else 0
                record_signals(db, submission, {
                    "captured": 1,
                    "keystrokes": rng.randint(3, 12) if pasted else int(chars * rng.uniform(1.1, 1.7)),
                    "paste_count": 1 if pasted else 0,
                    "pasted_chars": pasted,
                    "largest_paste": pasted,
                    "active_ms": rng.randint(4_000, 20_000) if pasted else rng.randint(90_000, 600_000),
                    "session_ms": rng.randint(9_000, 40_000) if pasted else rng.randint(120_000, 900_000),
                })
                made += 1

        print(f"  {user.full_name:<16} {reach} challenges reached")

    db.close()
    print(f"\n{made} submissions generated.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

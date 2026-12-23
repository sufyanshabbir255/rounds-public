"""
Turns a submission into a score by running it against a challenge's test cases.

The comparison rule is deliberately strict-with-one-mercy: output must match
the expected output exactly, EXCEPT that trailing whitespace on each line and
trailing blank lines at the end are ignored. That is the standard behaviour of
automated judges, and it matters pedagogically — this course spends a whole
topic (10) on the fact that `Average: 74.0` is a wrong answer when `74.00` was
asked for. Normalising more than this would quietly teach the opposite lesson.
"""

from __future__ import annotations

from sqlalchemy.orm import Session

from ..config import settings
from ..models import (
    Challenge,
    Submission,
    SubmissionStatus,
    TestCase,
    TestResult,
)
from .sandbox import get_runner


def normalise(text: str) -> str:
    """Strip trailing whitespace per line and trailing blank lines.

    NOT normalised (all of these still fail, correctly):
      - wrong number of decimal places
      - different capitalisation or wording
      - missing or extra interior blank lines
      - leading whitespace
    """
    lines = [line.rstrip() for line in text.replace("\r\n", "\n").split("\n")]
    while lines and lines[-1] == "":
        lines.pop()
    return "\n".join(lines)


def grade_submission(db: Session, submission: Submission) -> Submission:
    """Run every test case for the submission's challenge and record results.

    Runs synchronously — the trainee waits a few seconds and sees their result,
    which is the right trade for a class of this size. If you ever have 40
    people submitting at once, this is the function to move onto a queue.
    """
    challenge: Challenge = submission.challenge
    tests: list[TestCase] = sorted(challenge.test_cases, key=lambda t: t.ordering)

    submission.status = SubmissionStatus.running
    db.commit()

    if not tests:
        # No test cases authored yet — don't imply the trainee did anything
        # wrong, and don't record a misleading 0%.
        submission.status = SubmissionStatus.internal_error
        submission.tests_total = 0
        db.commit()
        return submission

    # Clamp per-challenge limits to the global ceilings, so a typo in the
    # challenge editor can't let one submission monopolise the server.
    time_limit = min(challenge.time_limit_sec, settings.max_time_limit_sec)
    memory_limit = min(challenge.memory_limit_mb, settings.max_memory_limit_mb)

    runner = get_runner(settings.sandbox_backend)

    passed = points = 0
    total_runtime = 0
    any_timeout = False
    any_error = False
    internal_error = False

    # All cases in one call: the kubernetes backend runs a whole submission in
    # one pod, and the others simply loop.
    runs = runner.run_many(
        code=submission.code,
        stdins=[test.stdin for test in tests],
        time_limit_sec=time_limit,
        memory_limit_mb=memory_limit,
    )
    for test, run in zip(tests, runs):
        total_runtime += run.runtime_ms

        if run.internal_error:
            internal_error = True

        ok = (
            run.ok
            and normalise(run.stdout) == normalise(test.expected_stdout)
        )
        if ok:
            passed += 1
            points += test.points
        if run.timed_out:
            any_timeout = True
        elif run.exit_code != 0:
            any_error = True

        db.add(
            TestResult(
                submission_id=submission.id,
                test_case_id=test.id,
                passed=ok,
                # Hidden tests reveal nothing but pass/fail — otherwise a
                # trainee can reconstruct the expected output by submitting
                # garbage and reading the diff.
                actual_stdout="" if test.is_hidden else run.stdout,
                stderr=run.stderr if not test.is_hidden else _summarise_error(run.stderr),
                runtime_ms=run.runtime_ms,
                timed_out=run.timed_out,
            )
        )

    submission.tests_passed = passed
    submission.tests_total = len(tests)
    submission.points_earned = points
    submission.points_possible = sum(t.points for t in tests)
    submission.runtime_ms = total_runtime

    if internal_error:
        submission.status = SubmissionStatus.internal_error
    elif passed == len(tests):
        submission.status = SubmissionStatus.accepted
    elif any_timeout and passed == 0:
        submission.status = SubmissionStatus.timeout
    elif any_error and passed == 0:
        submission.status = SubmissionStatus.error
    elif passed == 0:
        submission.status = SubmissionStatus.wrong_answer
    else:
        submission.status = SubmissionStatus.partial

    _update_best(db, submission)
    db.commit()
    db.refresh(submission)
    return submission


def _summarise_error(stderr: str) -> str:
    """For hidden tests, show only the exception TYPE, not the traceback.

    A crash should still be actionable ("you hit a ValueError") without handing
    over the hidden input that caused it.
    """
    if not stderr.strip():
        return ""
    last = stderr.strip().splitlines()[-1]
    return last.split(":")[0] if ":" in last else last


def _update_best(db: Session, submission: Submission) -> None:
    """Keep exactly one is_best row per (user, challenge, batch).

    Ties go to the EARLIER submission — if someone already scored 100%,
    resubmitting the same score doesn't reset their "solved at" time.
    """
    siblings = (
        db.query(Submission)
        .filter(
            Submission.user_id == submission.user_id,
            Submission.challenge_id == submission.challenge_id,
            Submission.batch_id == submission.batch_id,
        )
        .all()
    )
    best = max(
        siblings,
        key=lambda s: (s.points_earned, -s.id),
    )
    for s in siblings:
        s.is_best = s.id == best.id

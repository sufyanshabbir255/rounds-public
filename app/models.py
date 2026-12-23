"""
Database models.

Design notes worth knowing before you change anything here:

* A Batch is the unit of history. Everything a trainee does is recorded against
  BOTH the trainee and the batch they did it in, so "go back to batch 1 and see
  everyone's results" stays answerable years later even if that person later
  joins another batch as a mentor, or you rename things.

* Submissions are APPEND-ONLY. A trainee can submit a challenge as many times
  as they like; every attempt is kept, with its code and its per-test results.
  You never lose the history of how someone got to a working answer, which is
  most of what tells you whether they understood it. `is_best` marks the
  highest-scoring attempt per (trainee, challenge, batch) for fast leaderboards.

* Test cases are per-challenge and can be hidden. Visible ones are shown in the
  problem statement as samples; hidden ones are what actually grade the work,
  so a trainee can't hardcode the sample answer and pass.
"""

from __future__ import annotations

import enum
from datetime import datetime, timezone

from sqlalchemy import (
    Boolean,
    DateTime,
    Enum,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Index,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def utcnow() -> datetime:
    """Timezone-aware UTC now. Stored naive-UTC in SQLite; rendered in local time."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


class Base(DeclarativeBase):
    pass


# ---------------------------------------------------------------------------
# People
# ---------------------------------------------------------------------------

class Role(str, enum.Enum):
    admin = "admin"       # you — full access to everything, every batch
    trainee = "trainee"   # a student


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    full_name: Mapped[str] = mapped_column(String(200))
    password_hash: Mapped[str] = mapped_column(String(255))
    role: Mapped[Role] = mapped_column(Enum(Role), default=Role.trainee)

    # Set when you create the account; forces a password change on first login
    # so you can hand out a temporary password without it staying valid forever.
    must_change_password: Mapped[bool] = mapped_column(Boolean, default=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)

    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    # When this instructor last opened the alerts page. Everything flagged
    # after this moment counts as unseen, which is what the header badge
    # counts. NULL means they have never opened it, so everything is unseen —
    # the right starting state for an account that has just been created.
    #
    # Per-instructor rather than a global "seen" flag on the submission: two
    # instructors sharing one batch should not be able to clear each other's
    # badge by reading their own notifications.
    alerts_seen_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    enrollments: Mapped[list["Enrollment"]] = relationship(
        back_populates="user", cascade="all, delete-orphan"
    )
    submissions: Mapped[list["Submission"]] = relationship(back_populates="user")

    @property
    def is_admin(self) -> bool:
        return self.role == Role.admin


# ---------------------------------------------------------------------------
# Cohorts
# ---------------------------------------------------------------------------

class Batch(Base):
    """One cohort you teach. You said ~8 a year — this is the thing you'll
    scroll back through."""

    __tablename__ = "batches"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120))              # "Batch 1 — Spring 2026"
    slug: Mapped[str] = mapped_column(String(120), unique=True, index=True)
    description: Mapped[str] = mapped_column(Text, default="")

    starts_on: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    ends_on: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    # The id of the matching cohort in the ITC Training Portal
    # (`training_batches.id`, a UUID). Set it and a consultant arriving from
    # the portal is enrolled in THIS batch automatically.
    #
    # Why a link rather than a shared batch table: the portal's batches carry
    # programmes, meeting links and content progress that mean nothing here,
    # and Rounds has assignments and challenge sets that mean nothing there.
    # One nullable column keeps both models whole and still lets results be
    # matched up later — which is the thing that is expensive to add
    # afterwards, once submissions already exist under unlinked batches.
    #
    # Unique, because two Rounds batches pointing at one portal cohort would
    # make "which batch does this consultant join" ambiguous. NULL is exempt
    # from that, so batches with no portal counterpart are unaffected.
    portal_batch_id: Mapped[str | None] = mapped_column(
        String(64), nullable=True, unique=True, index=True
    )

    # Archived batches stay fully readable — this only hides them from the
    # default view and stops new submissions.
    is_archived: Mapped[bool] = mapped_column(Boolean, default=False)

    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    enrollments: Mapped[list["Enrollment"]] = relationship(
        back_populates="batch", cascade="all, delete-orphan"
    )
    assignments: Mapped[list["Assignment"]] = relationship(
        back_populates="batch", cascade="all, delete-orphan"
    )


class Enrollment(Base):
    """A trainee's membership in one batch. Separate table (not a FK on User)
    because the same person can legitimately appear in more than one batch."""

    __tablename__ = "enrollments"
    __table_args__ = (UniqueConstraint("user_id", "batch_id", name="uq_enrollment"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    batch_id: Mapped[int] = mapped_column(ForeignKey("batches.id", ondelete="CASCADE"))
    joined_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    user: Mapped[User] = relationship(back_populates="enrollments")
    batch: Mapped[Batch] = relationship(back_populates="enrollments")


# ---------------------------------------------------------------------------
# Course content
# ---------------------------------------------------------------------------

class Topic(Base):
    """Mirrors topics/NN-name.py. The teaching file itself stays on disk and in
    git — this row is the metadata plus a pointer, so challenges can hang off it
    and so the no-forward-references rule is enforceable by topic number."""

    __tablename__ = "topics"

    id: Mapped[int] = mapped_column(primary_key=True)
    number: Mapped[int] = mapped_column(Integer, unique=True, index=True)   # 1..N
    title: Mapped[str] = mapped_column(String(200))
    slug: Mapped[str] = mapped_column(String(200), unique=True, index=True)
    summary: Mapped[str] = mapped_column(Text, default="")

    # Relative path to the narration file, e.g. "topics/10-input-output.py"
    teaching_file: Mapped[str | None] = mapped_column(String(300), nullable=True)

    is_published: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    challenges: Mapped[list["Challenge"]] = relationship(
        back_populates="topic", cascade="all, delete-orphan"
    )


class Difficulty(str, enum.Enum):
    easy = "easy"
    medium = "medium"
    hard = "hard"


class Challenge(Base):
    __tablename__ = "challenges"

    id: Mapped[int] = mapped_column(primary_key=True)
    topic_id: Mapped[int] = mapped_column(ForeignKey("topics.id", ondelete="CASCADE"))

    title: Mapped[str] = mapped_column(String(200))
    slug: Mapped[str] = mapped_column(String(200), unique=True, index=True)
    statement_md: Mapped[str] = mapped_column(Text)         # markdown problem statement
    difficulty: Mapped[Difficulty] = mapped_column(Enum(Difficulty), default=Difficulty.easy)

    # Optional code prefilled into the editor when a trainee opens the problem.
    starter_code: Mapped[str] = mapped_column(Text, default="")

    # The answer key. NEVER served to a trainee — see routers/challenges.py.
    reference_solution: Mapped[str] = mapped_column(Text, default="")

    # Why this challenge has no test case, when it has none on purpose.
    #
    # The seeder already works this out — it runs the answer key twice and
    # refuses to author a test when the two runs differ — but it only printed
    # the reason to the terminal. In the admin UI the challenge then showed a
    # bare "no tests" warning, which reads as something forgotten rather than
    # as something that cannot be auto-graded at all (04 prints id()
    # addresses, 08 prints wall-clock timings). Empty means "no tests yet",
    # which is a different and fixable state.
    autograde_note: Mapped[str] = mapped_column(Text, default="")

    # Per-test limits for this challenge's sandbox runs.
    time_limit_sec: Mapped[float] = mapped_column(default=5.0)
    memory_limit_mb: Mapped[int] = mapped_column(default=256)

    is_published: Mapped[bool] = mapped_column(Boolean, default=True)

    # Pasting into the editor is blocked by default on every challenge. Turn
    # this on for the occasional one where pasting is the point — "take last
    # week's solution and improve it", or anything where they should bring code
    # from their own editor.
    allow_paste: Mapped[bool] = mapped_column(Boolean, default=False)

    # Assessment mode turns the editor into an invigilated exam: the trainee is
    # told up front, leaving the editor shows a visible warning, and exceeding
    # the limit marks the submission for review. OFF by default, because
    # homework is done at home over days and someone alt-tabbing to read the
    # lesson file is doing the right thing. Turn it on for a real test.
    assessment_mode: Mapped[bool] = mapped_column(Boolean, default=False)

    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    topic: Mapped[Topic] = relationship(back_populates="challenges")
    test_cases: Mapped[list["TestCase"]] = relationship(
        back_populates="challenge",
        cascade="all, delete-orphan",
        order_by="TestCase.ordering",
    )
    assignments: Mapped[list["Assignment"]] = relationship(back_populates="challenge")


class TestCase(Base):
    __tablename__ = "test_cases"

    id: Mapped[int] = mapped_column(primary_key=True)
    challenge_id: Mapped[int] = mapped_column(ForeignKey("challenges.id", ondelete="CASCADE"))

    name: Mapped[str] = mapped_column(String(120), default="")
    stdin: Mapped[str] = mapped_column(Text, default="")
    expected_stdout: Mapped[str] = mapped_column(Text, default="")

    # Visible cases are shown in the problem statement as worked samples, and a
    # failure shows the trainee the real diff. Hidden cases only report
    # pass/fail, so the sample answer can't just be hardcoded.
    is_hidden: Mapped[bool] = mapped_column(Boolean, default=False)

    points: Mapped[int] = mapped_column(Integer, default=1)
    ordering: Mapped[int] = mapped_column(Integer, default=0)

    challenge: Mapped[Challenge] = relationship(back_populates="test_cases")


class Assignment(Base):
    """Which challenges a given batch has actually been set. This is what keeps
    the no-forward-references rule true per cohort: batch 3 partway through the
    course only sees the topics they've been taught."""

    __tablename__ = "assignments"
    __table_args__ = (UniqueConstraint("batch_id", "challenge_id", name="uq_assignment"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    batch_id: Mapped[int] = mapped_column(ForeignKey("batches.id", ondelete="CASCADE"))
    challenge_id: Mapped[int] = mapped_column(ForeignKey("challenges.id", ondelete="CASCADE"))

    assigned_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    due_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    batch: Mapped[Batch] = relationship(back_populates="assignments")
    challenge: Mapped[Challenge] = relationship(back_populates="assignments")


# ---------------------------------------------------------------------------
# Submissions
# ---------------------------------------------------------------------------

class SubmissionStatus(str, enum.Enum):
    pending = "pending"              # queued, not yet graded
    running = "running"
    accepted = "accepted"            # every test passed
    partial = "partial"              # some tests passed
    wrong_answer = "wrong_answer"    # ran fine, no test passed
    error = "error"                  # raised an exception
    timeout = "timeout"              # exceeded the time limit
    internal_error = "internal_error"  # the grader itself broke — not their fault


class Submission(Base):
    __tablename__ = "submissions"
    __table_args__ = (
        Index("ix_submission_lookup", "batch_id", "challenge_id", "user_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    challenge_id: Mapped[int] = mapped_column(ForeignKey("challenges.id", ondelete="CASCADE"))
    # Recorded so results stay attributable to a cohort forever.
    batch_id: Mapped[int] = mapped_column(ForeignKey("batches.id", ondelete="CASCADE"))

    code: Mapped[str] = mapped_column(Text)
    status: Mapped[SubmissionStatus] = mapped_column(
        Enum(SubmissionStatus), default=SubmissionStatus.pending
    )

    tests_passed: Mapped[int] = mapped_column(Integer, default=0)
    tests_total: Mapped[int] = mapped_column(Integer, default=0)
    points_earned: Mapped[int] = mapped_column(Integer, default=0)
    points_possible: Mapped[int] = mapped_column(Integer, default=0)
    runtime_ms: Mapped[int] = mapped_column(Integer, default=0)

    # Highest-scoring attempt for this (user, challenge, batch). Maintained on
    # write so the batch results grid is one indexed query, not a scan.
    is_best: Mapped[bool] = mapped_column(Boolean, default=False)

    # Your notes when reviewing on the next call. Auto-grading says whether it
    # WORKS; this is where you say whether it's any good.
    reviewer_note: Mapped[str] = mapped_column(Text, default="")
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)

    user: Mapped[User] = relationship(back_populates="submissions")
    challenge: Mapped[Challenge] = relationship()
    batch: Mapped[Batch] = relationship()
    results: Mapped[list["TestResult"]] = relationship(
        back_populates="submission", cascade="all, delete-orphan"
    )
    signals: Mapped["AuthorshipSignals | None"] = relationship(
        back_populates="submission", cascade="all, delete-orphan", uselist=False,
        # AuthorshipSignals points at submissions twice — once for the row it
        # describes, once for the earlier attempt it retypes. Name the column
        # this relationship travels on, or the join is ambiguous.
        foreign_keys="AuthorshipSignals.submission_id",
    )
    comments: Mapped[list["Comment"]] = relationship(
        back_populates="submission", cascade="all, delete-orphan",
        order_by="Comment.created_at",
    )

    @property
    def score_percent(self) -> int:
        if not self.points_possible:
            return 0
        return round(100 * self.points_earned / self.points_possible)


class TestResult(Base):
    """One test case's outcome within one submission."""

    __tablename__ = "test_results"

    id: Mapped[int] = mapped_column(primary_key=True)
    submission_id: Mapped[int] = mapped_column(ForeignKey("submissions.id", ondelete="CASCADE"))
    test_case_id: Mapped[int] = mapped_column(ForeignKey("test_cases.id", ondelete="CASCADE"))

    passed: Mapped[bool] = mapped_column(Boolean, default=False)
    actual_stdout: Mapped[str] = mapped_column(Text, default="")
    stderr: Mapped[str] = mapped_column(Text, default="")
    runtime_ms: Mapped[int] = mapped_column(Integer, default=0)
    timed_out: Mapped[bool] = mapped_column(Boolean, default=False)

    submission: Mapped[Submission] = relationship(back_populates="results")
    test_case: Mapped[TestCase] = relationship()


# ---------------------------------------------------------------------------
# Authorship signals
# ---------------------------------------------------------------------------

class AuthorshipSignals(Base):
    """Evidence about HOW a submission was written, captured in the editor.

    READ THIS BEFORE TRUSTING IT.

    There is no reliable way to detect AI-generated code. Detectors that claim
    to have high false-positive rates, and clean idiomatic code from a strong
    trainee is indistinguishable from model output. So this table deliberately
    stores no verdict — only observations. `review_suggested` means "worth a
    look", never "they cheated".

    Two honest limitations, both worth knowing before you use this in a
    conversation with a trainee:

      1. It is client-side. A trainee who opens devtools can fake every number
         here, or disable JavaScript and send none at all (which shows up as
         `captured = False` rather than as innocence).
      2. Pasting is not cheating. People paste from their own editor, from the
         previous attempt, from the lesson file. A high paste ratio is a
         question to ask, not an answer.

    What it IS good for: noticing that a 40-line solution arrived in a single
    paste eight seconds after the page opened, and asking about it.
    """

    __tablename__ = "authorship_signals"

    id: Mapped[int] = mapped_column(primary_key=True)
    submission_id: Mapped[int] = mapped_column(
        ForeignKey("submissions.id", ondelete="CASCADE"), unique=True, index=True
    )

    # False when the browser sent nothing — JS disabled, or an API submission.
    captured: Mapped[bool] = mapped_column(Boolean, default=False)

    keystrokes: Mapped[int] = mapped_column(Integer, default=0)
    paste_count: Mapped[int] = mapped_column(Integer, default=0)
    pasted_chars: Mapped[int] = mapped_column(Integer, default=0)
    largest_paste: Mapped[int] = mapped_column(Integer, default=0)

    # Time with the editor actually focused, vs. total time on the page.
    active_ms: Mapped[int] = mapped_column(Integer, default=0)
    session_ms: Mapped[int] = mapped_column(Integer, default=0)

    final_chars: Mapped[int] = mapped_column(Integer, default=0)

    # Highest similarity to any OTHER trainee's submission for this challenge,
    # computed server-side (so this one can't be faked from the browser).
    max_similarity: Mapped[float] = mapped_column(default=0.0)
    similar_to_user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )

    # Paste attempts that were BLOCKED. Pasting is off by default, so the old
    # paste_* fields sit at zero on most challenges — these replace them.
    #
    # Only the SIZE and COUNT are kept, never the clipboard contents: someone
    # will eventually paste a password into a code box by accident, and that
    # must not end up in this database. Size is enough — a blocked paste of 540
    # characters followed by a submission of about 540 hand-typed characters is
    # the pattern worth asking about.
    blocked_pastes: Mapped[int] = mapped_column(Integer, default=0)
    blocked_chars: Mapped[int] = mapped_column(Integer, default=0)
    largest_blocked: Mapped[int] = mapped_column(Integer, default=0)

    # How often and how long the editor lost focus. Like the keystroke and paste
    # figures this is browser-reported and therefore forgeable — and it only
    # ever knows that they LEFT, never where they went. Someone reading an
    # answer on a second monitor or a phone triggers none of it. Useful for
    # spotting a pattern, worthless as proof.
    focus_losses: Mapped[int] = mapped_column(Integer, default=0)
    away_ms: Mapped[int] = mapped_column(Integer, default=0)
    longest_away_ms: Mapped[int] = mapped_column(Integer, default=0)
    # Set only in assessment mode, when the limit was passed. Flags for review;
    # it never blocks a submission or destroys work.
    focus_flagged: Mapped[bool] = mapped_column(Boolean, default=False)

    # Seconds between the server first serving this challenge to this trainee
    # and the server receiving the submission. Server-clock on both ends, so
    # unlike everything above it this cannot be forged from the browser.
    # None when the view was never recorded (submitted via the API, or the row
    # predates this being tracked).
    server_seconds: Mapped[int | None] = mapped_column(Integer, nullable=True)

    # True when this attempt hand-types a near-copy of an EARLIER attempt that
    # arrived pasted. There is no innocent reason to retype character-for-
    # character something you already pasted and submitted, so the transition
    # is a stronger signal than either attempt on its own — and it survives a
    # trainee "cleaning up" a pasted answer, because the pasted one is still
    # in the history.
    retyped_paste: Mapped[bool] = mapped_column(Boolean, default=False)
    # The earlier attempt it retypes, so the finding is one click from the
    # comparison rather than a claim the instructor has to go and verify.
    retyped_from_id: Mapped[int | None] = mapped_column(
        ForeignKey("submissions.id", ondelete="SET NULL"), nullable=True
    )

    review_suggested: Mapped[bool] = mapped_column(Boolean, default=False)
    # Human-readable list of what stood out, e.g. "arrived in one paste".
    # Instructor-facing: may reference other trainees.
    notes: Mapped[str] = mapped_column(Text, default="")
    # The same list minus anything about other people's submissions. Shown to
    # the submission's author — they should see how THEY worked without
    # learning that a classmate handed in similar code.
    notes_trainee: Mapped[str] = mapped_column(Text, default="")

    submission: Mapped["Submission"] = relationship(
        back_populates="signals", foreign_keys=[submission_id]
    )

    @property
    def paste_ratio(self) -> float:
        """Share of the final code that arrived via paste. 0.0 - 1.0."""
        if not self.final_chars:
            return 0.0
        return min(1.0, self.pasted_chars / self.final_chars)

    @property
    def typed_ratio(self) -> float:
        if not self.final_chars:
            return 0.0
        return min(1.0, self.keystrokes / self.final_chars)

    @property
    def active_seconds(self) -> int:
        return round(self.active_ms / 1000)

    @property
    def away_seconds(self) -> int:
        return round(self.away_ms / 1000)

    @property
    def longest_away_seconds(self) -> int:
        return round(self.longest_away_ms / 1000)

    @property
    def server_minutes(self) -> str:
        """The server-measured gap, in units a person reads at a glance."""
        if self.server_seconds is None:
            return "—"
        s = self.server_seconds
        if s < 90:
            return f"{s}s"
        if s < 5400:
            return f"{round(s / 60)}m"
        return f"{round(s / 3600, 1)}h"


class Comment(Base):
    """A threaded comment on a submission.

    Instructors and the submission's author can both post, so a challenge can
    turn into an actual conversation instead of a one-way grade. Instructor
    comments are visually distinguished; `parent_id` gives one level of replies.
    """

    __tablename__ = "comments"

    id: Mapped[int] = mapped_column(primary_key=True)
    submission_id: Mapped[int] = mapped_column(
        ForeignKey("submissions.id", ondelete="CASCADE"), index=True
    )
    author_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    parent_id: Mapped[int | None] = mapped_column(
        ForeignKey("comments.id", ondelete="CASCADE"), nullable=True
    )

    body: Mapped[str] = mapped_column(Text)
    # Pins the comment to a line of the submitted code, when set.
    line_number: Mapped[int | None] = mapped_column(Integer, nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    edited_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    author: Mapped["User"] = relationship()
    submission: Mapped["Submission"] = relationship(back_populates="comments")

    # No self-referential `replies` relationship on purpose. Threads here are
    # one level deep and the whole set is already loaded with the submission,
    # so the route groups them by parent_id in plain Python — cheaper than a
    # second query, and it avoids the remote_side configuration this would
    # otherwise need.


class ChallengeView(Base):
    """When a trainee first opened a challenge, timestamped by the SERVER.

    This exists because every other authorship signal is client-side JavaScript
    and can be forged by anyone who opens devtools. This one cannot: the row is
    written when the server handles the GET, and the submission's own
    created_at is written when the server handles the POST. The difference
    between them is a fact about our clock, not a number the browser sent us.

    It is not proof of anything either. Someone can open the page, walk away,
    and paste an answer an hour later. But it cannot be faked *downwards* — a
    solution submitted 40 seconds after the page was first opened really was
    submitted 40 seconds after the page was first opened.

    One row per (user, challenge, batch), holding the FIRST open — reopening a
    challenge later must not reset the clock, or the signal would measure the
    last visit rather than how long they have had the problem.
    """

    __tablename__ = "challenge_views"
    __table_args__ = (
        UniqueConstraint("user_id", "challenge_id", "batch_id", name="uq_challenge_view"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    challenge_id: Mapped[int] = mapped_column(ForeignKey("challenges.id", ondelete="CASCADE"))
    batch_id: Mapped[int] = mapped_column(ForeignKey("batches.id", ondelete="CASCADE"))
    first_viewed_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

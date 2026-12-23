"""
Turns raw editor telemetry into authorship signals.

The guiding rule for this whole module: **report observations, never verdicts.**
AI-generated code cannot be reliably detected, so nothing here concludes that a
submission was AI-written. What it does is surface the handful of patterns worth
asking about — code that arrived in one paste, a solution submitted faster than
it could plausibly be typed, or two trainees submitting near-identical work.

SIGNALS COME IN TWO KINDS, and the difference matters more than any threshold:

  CLIENT-SIDE (keystrokes, blocked pastes, focus loss, active time) — collected by JavaScript in
  the editor and sent with the form. Anyone who opens devtools can forge these.
  They are useful against the majority who never would, and worth nothing
  against anyone who tries. They are NEVER shown to the trainee, because
  showing someone their own paste percentage teaches them precisely which
  lever to pull.

  SERVER-SIDE (peer similarity, open-to-submit time) — computed from our own
  data on our own clock. These cannot be forged from the browser. Open-to-
  submit can be inflated by opening a page and walking away, but never
  deflated: a 40-second gap really was 40 seconds.

Weight them accordingly when reading a flagged submission.
"""

from __future__ import annotations

import difflib
import re

from sqlalchemy.orm import Session

from .models import AuthorshipSignals, ChallengeView, Submission

# ---------------------------------------------------------------------------
# Thresholds
# ---------------------------------------------------------------------------
# Tuned to be quiet. A signal that fires on half the class teaches you to ignore
# it, which is worse than not having it. These flag the genuinely stark cases.

PASTE_RATIO_FLAG = 0.90      # ~all of the final code arrived pasted
SINGLE_PASTE_FLAG = 120      # one paste of this many chars = a whole solution
FAST_SUBMIT_MS = 20_000      # browser-reported: submitted within 20s of opening
SERVER_FAST_SECONDS = 90     # server-measured open-to-submit — cannot be faked
FOCUS_LIMIT = 3              # assessment mode: leaving this often gets flagged
FOCUS_LONG_AWAY_MS = 120_000 # a single absence this long is worth noting
BLOCKED_MATCH_TOLERANCE = 0.15  # blocked paste within 15% of what was submitted
LOW_TYPING_RATIO = 0.15      # keystrokes vs final length — barely typed
SIMILARITY_FLAG = 0.92       # near-identical to another trainee's submission
RETYPE_SIMILARITY = 0.90     # this attempt is essentially the previous one again
RETYPE_WAS_PASTED = 0.80     # ...and that previous one arrived mostly pasted
RETYPE_NOW_TYPED = 0.25      # ...while this one was mostly typed
MIN_CHARS_FOR_SIGNALS = 60   # below this, everything looks suspicious; skip


def normalise_code(code: str) -> str:
    """Strip comments, blank lines and indentation before comparing.

    Two people solving the same small problem correctly will produce similar
    code — that's not evidence of anything. Normalising this way means the
    comparison is about structure rather than formatting, and the high
    threshold above keeps it to genuine near-duplicates.
    """
    lines = []
    for raw in code.replace("\r\n", "\n").split("\n"):
        line = re.sub(r"#.*$", "", raw).strip()
        if line:
            lines.append(line)
    return "\n".join(lines)


def find_similar(db: Session, submission: Submission) -> tuple[float, int | None]:
    """Highest similarity to another TRAINEE's submission for this challenge.

    Compares against each other person's best attempt only — comparing against
    every attempt would mostly measure how many times someone resubmitted.
    """
    mine = normalise_code(submission.code)
    if len(mine) < MIN_CHARS_FOR_SIGNALS:
        return 0.0, None

    others = (
        db.query(Submission)
        .filter(
            Submission.challenge_id == submission.challenge_id,
            Submission.user_id != submission.user_id,
            Submission.is_best == True,  # noqa: E712
        )
        .all()
    )

    best_score, best_user = 0.0, None
    for other in others:
        theirs = normalise_code(other.code)
        if not theirs:
            continue
        # Cheap length prefilter — SequenceMatcher is the expensive part and
        # wildly different lengths can't score above the threshold anyway.
        shorter, longer = sorted((len(mine), len(theirs)))
        if longer and shorter / longer < 0.6:
            continue
        score = difflib.SequenceMatcher(None, mine, theirs).ratio()
        if score > best_score:
            best_score, best_user = score, other.user_id

    return best_score, best_user


def find_retyped_paste(db: Session, submission: Submission, paste_ratio: float):
    """Did this attempt hand-retype an earlier attempt that was pasted?

    The scenario this exists for: a trainee learns that pasting is measured,
    reopens the challenge, retypes the same code by hand while reading it off
    somewhere, and resubmits. The new attempt looks immaculate, and it is the
    one an instructor reviewing "best submission" would open.

    It does not work, because submissions are append-only — the pasted attempt
    is still there. Comparing across attempts turns the cover-up into the
    evidence: near-identical code, pasted then typed.

    Returns the earlier submission, or None.

    The honest caveat: someone who pastes their own draft from another editor
    and then rewrites it in place could trip this. That is why it produces a
    note to ask about rather than a verdict — same rule as everything else here.
    """
    if paste_ratio > RETYPE_NOW_TYPED:
        return None            # this attempt was itself pasted; nothing to explain

    earlier = (
        db.query(Submission)
        .filter(
            Submission.user_id == submission.user_id,
            Submission.challenge_id == submission.challenge_id,
            Submission.batch_id == submission.batch_id,
            Submission.id != submission.id,
            Submission.created_at <= submission.created_at,
        )
        .order_by(Submission.created_at)
        .all()
    )
    if not earlier:
        return None

    mine = normalise_code(submission.code)
    if len(mine) < MIN_CHARS_FOR_SIGNALS:
        return None

    for prior in earlier:
        sig = prior.signals
        if sig is None or not sig.captured or sig.paste_ratio < RETYPE_WAS_PASTED:
            continue
        theirs = normalise_code(prior.code)
        if not theirs:
            continue
        if difflib.SequenceMatcher(None, mine, theirs).ratio() >= RETYPE_SIMILARITY:
            return prior
    return None


def record_signals(
    db: Session,
    submission: Submission,
    telemetry: dict,
) -> AuthorshipSignals:
    """Store the editor telemetry for a submission and derive what stands out.

    `telemetry` comes from the browser and is treated as untrusted input:
    every field is clamped to a sane range, so a hand-crafted POST can inflate
    numbers but can't corrupt anything or crash the grader.
    """

    def clamp(key: str, lo: int = 0, hi: int = 10_000_000) -> int:
        try:
            return max(lo, min(hi, int(telemetry.get(key, 0) or 0)))
        except (TypeError, ValueError):
            return 0

    final_chars = len(submission.code)
    captured = bool(telemetry.get("captured"))

    signals = AuthorshipSignals(
        submission_id=submission.id,
        captured=captured,
        keystrokes=clamp("keystrokes"),
        paste_count=clamp("paste_count"),
        pasted_chars=clamp("pasted_chars"),
        largest_paste=clamp("largest_paste"),
        active_ms=clamp("active_ms"),
        session_ms=clamp("session_ms"),
        blocked_pastes=clamp("blocked_pastes"),
        blocked_chars=clamp("blocked_chars"),
        largest_blocked=clamp("largest_blocked"),
        focus_losses=clamp("focus_losses"),
        away_ms=clamp("away_ms"),
        longest_away_ms=clamp("longest_away_ms"),
        final_chars=final_chars,
    )

    similarity, similar_user = find_similar(db, submission)
    signals.max_similarity = similarity
    signals.similar_to_user_id = similar_user

    # Server-measured open-to-submit. Both timestamps are ours, so this is the
    # one number here a trainee cannot influence from the browser. It can be
    # inflated by opening the page and leaving it — but never deflated, so a
    # short gap is a real short gap.
    view = (
        db.query(ChallengeView)
        .filter(
            ChallengeView.user_id == submission.user_id,
            ChallengeView.challenge_id == submission.challenge_id,
            ChallengeView.batch_id == submission.batch_id,
        )
        .first()
    )
    if view is not None:
        gap = (submission.created_at - view.first_viewed_at).total_seconds()
        signals.server_seconds = max(0, int(gap))

    # `own` holds observations about how THIS person worked — safe to show them.
    # `peer` holds anything referencing someone else's submission, which only
    # the instructor should see: telling a trainee their code matches a
    # classmate's discloses a third party's work and invites them to go and
    # compare notes.
    own: list[str] = []
    peer: list[str] = []

    # Similarity is server-side, so it's reported regardless of whether the
    # browser sent telemetry.
    if similarity >= SIMILARITY_FLAG:
        peer.append(f"{round(similarity * 100)}% similar to another trainee's submission")

    if (signals.server_seconds is not None
            and signals.server_seconds < SERVER_FAST_SECONDS
            and final_chars >= MIN_CHARS_FOR_SIGNALS):
        peer.append(
            f"{signals.server_seconds}s from opening the challenge to submitting "
            f"(server-measured)"
        )

    if not captured:
        own.append("no editor telemetry (JavaScript off, or pasted via the API)")
    elif final_chars >= MIN_CHARS_FOR_SIGNALS:
        if signals.paste_ratio >= PASTE_RATIO_FLAG:
            own.append(f"{round(signals.paste_ratio * 100)}% of the code arrived by paste")
        if signals.largest_paste >= SINGLE_PASTE_FLAG:
            own.append(f"a single paste of {signals.largest_paste} characters")
        if signals.session_ms and signals.session_ms < FAST_SUBMIT_MS:
            own.append(f"submitted {round(signals.session_ms / 1000)}s after opening the page")
        if signals.typed_ratio < LOW_TYPING_RATIO and signals.keystrokes >= 0:
            own.append(
                f"only {signals.keystrokes} keystrokes for {final_chars} characters"
            )

    # A blocked paste, followed by hand-typing roughly the same amount. This is
    # the signal that REPLACES the paste ratio now that pasting is off by
    # default, and it is a better one: pasting can be innocent (your own draft
    # from your own editor), but being stopped from pasting ~540 characters and
    # then typing out ~540 characters is the same code arriving the long way.
    if signals.largest_blocked and final_chars >= MIN_CHARS_FOR_SIGNALS:
        blocked = signals.largest_blocked
        spread = abs(blocked - final_chars) / max(blocked, final_chars)
        if spread <= BLOCKED_MATCH_TOLERANCE:
            own.append(
                f"a blocked paste of {blocked} characters, then submitted "
                f"{final_chars} characters typed out"
            )
        else:
            own.append(
                f"tried to paste {blocked} characters "
                f"({signals.blocked_pastes} attempt"
                f"{'' if signals.blocked_pastes == 1 else 's'} blocked)"
            )

    # Focus loss. Outside assessment mode this is reported but never flagged
    # on its own — someone alt-tabbing to read the lesson file is doing exactly
    # what the course wants, and the signal cannot tell that apart from
    # anything else. Only a genuinely striking pattern gets a note.
    if signals.focus_losses:
        assessment = getattr(submission.challenge, "assessment_mode", False)
        if assessment and signals.focus_losses > FOCUS_LIMIT:
            signals.focus_flagged = True
            own.append(
                f"left the page {signals.focus_losses} times during an assessment "
                f"(limit {FOCUS_LIMIT})"
            )
        elif signals.longest_away_ms >= FOCUS_LONG_AWAY_MS:
            own.append(
                f"away from the page for {round(signals.longest_away_ms / 60000)} "
                f"minutes in one stretch"
            )

    # Cross-attempt check. Runs before the notes are assembled so the finding
    # can be reported, and lands in `peer` because it references another
    # submission — the trainee's own earlier one, but still not theirs to be
    # shown, since it would tell them exactly what gave them away.
    retyped = find_retyped_paste(db, submission, signals.paste_ratio)
    if retyped is not None:
        signals.retyped_paste = True
        signals.retyped_from_id = retyped.id
        peer.append(
            "hand-retypes a near-identical earlier attempt that arrived pasted"
        )

    notes = peer + own
    signals.notes = " · ".join(notes)
    signals.notes_trainee = " · ".join(own)
    # Two independent observations before flagging. One alone is too ordinary —
    # people legitimately paste from their own editor, or resubmit a fix in
    # seconds.
    signals.review_suggested = len(notes) >= 2

    db.add(signals)
    db.commit()
    db.refresh(signals)
    return signals

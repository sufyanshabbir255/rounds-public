"""
Aggregations behind the dashboards.

Kept out of the routers so each figure is one named, testable function rather
than a query buried in a view. Everything here is scoped to a batch or a user —
there is no cross-cohort reporting, deliberately: mixing batches would compare
people who were taught different amounts.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import timedelta

from sqlalchemy import func
from sqlalchemy.orm import Session

from .models import Submission, SubmissionStatus, utcnow


def challenge_difficulty(challenges, grid, trainee_count: int) -> list[dict]:
    """Per-challenge solve rate, hardest first.

    This is the single most useful chart for a teacher: it says which challenge
    the class as a whole struggled with, which usually means the lesson before
    it needs another pass rather than that the trainees need one.
    """
    rows = []
    for challenge in challenges:
        attempts = [grid.get((uid, challenge.id)) for uid in grid_users(grid)]
        attempted = [s for s in attempts if s]
        solved = [s for s in attempted if s.score_percent == 100]
        rate = round(100 * len(solved) / trainee_count) if trainee_count else 0
        rows.append({
            "challenge": challenge,
            "label": challenge.title,
            "value": rate,
            "status": "pass" if rate >= 80 else "partial" if rate >= 40 else "fail",
            "note": f"{len(solved)}/{trainee_count}",
            "attempted": len(attempted),
        })
    rows.sort(key=lambda r: r["value"])
    return rows


def grid_users(grid) -> set[int]:
    return {uid for (uid, _cid) in grid}


MAX_ACTIVITY_DAYS = 30


def activity(db: Session, batch_id: int, days: int = 14) -> dict:
    """Submissions per day, over a window that belongs to the BATCH.

    The window used to be anchored to today, which meant a batch that finished
    showed a flat line at zero forever — an instructor opening batch 1 two
    years later saw "no activity" rather than the shape of how that batch
    actually worked. Same mistake as measuring participation over a rolling
    seven days and grading a completed batch Bronze for it.

    Two shapes now:
      - still running  -> the last `days`, as before
      - finished       -> the whole run, first submission to last

    Showing a finished batch its final fortnight is only marginally better than
    showing it nothing: this batch ran 27 days, and its last 14 held 9 of 110
    submissions. The span is capped at MAX_ACTIVITY_DAYS so a batch taught over
    a year does not render as a thousand hairlines.
    """
    first, last = (
        db.query(func.min(Submission.created_at), func.max(Submission.created_at))
        .filter(Submission.batch_id == batch_id)
        .one()
    )
    now = utcnow()
    end = min(now, last) if last else now
    live = (now - end) <= timedelta(days=1)

    if not live and first:
        span = (end.date() - first.date()).days + 1
        days = max(days, min(span, MAX_ACTIVITY_DAYS))

    since = end - timedelta(days=days - 1)
    rows = (
        db.query(Submission.created_at)
        .filter(Submission.batch_id == batch_id, Submission.created_at >= since)
        .all()
    )
    counts: dict = defaultdict(int)
    for (created,) in rows:
        counts[created.date()] += 1

    start = since.date()
    series = [
        {
            "label": (start + timedelta(days=i)).strftime("%d %b"),
            "value": counts.get(start + timedelta(days=i), 0),
        }
        for i in range(days)
    ]
    return {
        "series": series,
        "live": live,
        "caption": f"Last {days} days" if live
                   else f"{start:%d %b} – {end.date():%d %b %Y}",
    }


def outcome_mix(db: Session, batch_id: int) -> dict:
    """Every attempt in the batch, grouped by what happened.

    Counts ALL attempts, not just best ones — the failures are the interesting
    part, and a best-only view hides the struggle entirely.
    """
    rows = (
        db.query(Submission.status)
        .filter(Submission.batch_id == batch_id)
        .all()
    )
    counts: dict = defaultdict(int)
    for (status,) in rows:
        counts[status] += 1

    return {
        "accepted": counts.get(SubmissionStatus.accepted, 0),
        "partial": counts.get(SubmissionStatus.partial, 0),
        "failed": (
            counts.get(SubmissionStatus.wrong_answer, 0)
            + counts.get(SubmissionStatus.error, 0)
            + counts.get(SubmissionStatus.timeout, 0)
        ),
        "total": sum(counts.values()),
    }


def topic_breakdown(challenges, best: dict) -> list[dict]:
    """A trainee's own score per assigned challenge, weakest first."""
    rows = []
    for challenge in challenges:
        submission = best.get(challenge.id)
        score = submission.score_percent if submission else None
        rows.append({
            "challenge": challenge,
            "label": challenge.title,
            "value": score if score is not None else 0,
            "status": ("pass" if score == 100 else "partial" if score else "fail")
                      if submission else "none",
            "note": "not attempted" if submission is None else "",
            "attempted": submission is not None,
        })
    rows.sort(key=lambda r: (r["attempted"], r["value"]))
    return rows


# ---------------------------------------------------------------------------
# Attention strip
# ---------------------------------------------------------------------------
# The three prompts above the roster. Each answers a question the instructor
# would otherwise have to assemble by reading charts: what should I re-teach,
# who has gone quiet, and what is waiting on me.

QUIET_DAYS = 5          # no submission in this long counts as gone quiet
BEHIND_FRACTION = 0.4   # under this share of assigned work counts as behind


def last_seen(db: Session, batch_id: int) -> dict[int, "datetime"]:
    """Most recent submission time per trainee in this batch."""
    from sqlalchemy import func as _func
    rows = (
        db.query(Submission.user_id, _func.max(Submission.created_at))
        .filter(Submission.batch_id == batch_id)
        .group_by(Submission.user_id)
        .all()
    )
    return {uid: seen for uid, seen in rows}


def attention(db: Session, batch, trainees, challenges, grid) -> dict:
    """The three prompts. Any of them may be empty — a healthy cohort should
    show an empty strip rather than manufactured concern."""
    now = utcnow()
    seen = last_seen(db, batch.id)
    total = len(trainees)

    # Nothing has happened yet, so there is nothing to say. Without this guard
    # a brand-new cohort gets told to "re-teach" a lesson nobody has attempted,
    # and that its trainees are "behind and quiet" before anything was assigned
    # to them — advice that is not just useless but actively wrong, and it
    # trains the reader to distrust the strip permanently.
    submissions = (
        db.query(Submission).filter(Submission.batch_id == batch.id).count()
    )
    if not submissions or not challenges:
        return {"hardest": None, "behind": [], "behind_total": 0,
                "unreviewed": 0, "any": False, "quiet": True}

    # 1. The challenge the cohort struggled with most.
    hardest = None
    if challenges and total:
        rows = challenge_difficulty(challenges, grid, total)
        worst = rows[0] if rows else None
        # Only worth raising if it is genuinely an outlier, not just last place.
        if worst and worst["value"] < 60:
            hardest = worst

    # 2. People who are both behind and quiet. Behind alone is often just a
    #    slower start; quiet alone might be someone who finished early.
    behind = []
    for t in trainees:
        solved = sum(
            1 for c in challenges
            if (s := grid.get((t.id, c.id))) and s.score_percent == 100
        )
        share = solved / len(challenges) if challenges else 0
        last = seen.get(t.id)
        days = (now - last).days if last else None
        if share < BEHIND_FRACTION and (days is None or days >= QUIET_DAYS):
            behind.append({
                "user": t, "solved": solved,
                "days": days, "never": last is None,
            })
    behind.sort(key=lambda b: (b["solved"], -(b["days"] or 999)))

    # 3. Passing work nobody has commented on. Auto-grading says it runs;
    #    this is the queue for saying whether it is any good.
    unreviewed = (
        db.query(Submission)
        .filter(
            Submission.batch_id == batch.id,
            Submission.is_best == True,  # noqa: E712
            Submission.status == SubmissionStatus.accepted,
            Submission.reviewed_at.is_(None),
        )
        .count()
    )

    return {
        "hardest": hardest,
        "behind": behind[:5],
        "behind_total": len(behind),
        "unreviewed": unreviewed,
        "any": bool(hardest or behind or unreviewed),
        "quiet": False,
    }


def trainee_record(db: Session, user, batch, challenges, all_submissions) -> list[dict]:
    """One trainee's per-challenge record for the detail pane."""
    by_challenge: dict[int, list] = defaultdict(list)
    for s in all_submissions:
        by_challenge[s.challenge_id].append(s)

    rows = []
    for c in challenges:
        attempts = sorted(by_challenge.get(c.id, []), key=lambda s: s.created_at)
        best = max(attempts, key=lambda s: (s.points_earned, -s.id)) if attempts else None
        rows.append({
            "challenge": c,
            "best": best,
            "tries": len(attempts),
            "last": attempts[-1].created_at if attempts else None,
        })
    return rows


# ---------------------------------------------------------------------------
# Cohort performance
# ---------------------------------------------------------------------------
# One readable verdict instead of two distributions nobody parses. The tier is
# deliberately NOT a black box: it comes from three plainly-named numbers, all
# shown beside it, and the thresholds are printed on the page. A grade you
# cannot interrogate is a grade you cannot act on.

TIERS = [
    # (name, floor, — ordered high to low)
    ("Gold", 80),
    ("Silver", 55),
    ("Bronze", 0),
]


def performance(db: Session, batch, trainees, challenges, grid) -> dict | None:
    """A cohort's headline standing, from three components.

    Returns None when there is nothing to grade — a cohort with no work
    assigned or nothing submitted has no performance, and inventing a "Bronze"
    for it would be both wrong and discouraging on day one.

    The three components, each 0-100:

      completion    of every trainee-challenge pair assigned, how many are
                    solved. The headline measure of how far the cohort got.
      participation how many trainees have attempted anything at all. Catches
                    the failure mode completion hides — three people carrying a
                    batch while nine never started. Deliberately NOT measured
                    over a recent window: a cohort that finished last month
                    would then score zero forever, which would grade a
                    successful batch as its worst tier. Whether someone has
                    gone quiet RECENTLY is a different question, and the
                    attention strip already answers it.
      recovery      of the pairs where the first attempt failed, how many were
                    eventually solved. This is the one that matches what the
                    course actually values: not getting it right first time,
                    but not giving up.

    The overall figure is their plain mean — no weighting, because a weighted
    composite is exactly the kind of number nobody can argue with or learn from.
    """
    if not trainees or not challenges:
        return None

    pairs = len(trainees) * len(challenges)
    solved = sum(
        1 for t in trainees for c in challenges
        if (s := grid.get((t.id, c.id))) and s.score_percent == 100
    )

    submissions = (
        db.query(Submission)
        .filter(Submission.batch_id == batch.id)
        .order_by(Submission.created_at)
        .all()
    )
    if not submissions:
        return None

    completion = round(100 * solved / pairs) if pairs else 0

    engaged = len({s.user_id for s in submissions})
    participation = round(100 * engaged / len(trainees))

    # Recovery: pairs whose FIRST attempt failed, and were solved later.
    by_pair: dict = defaultdict(list)
    for s in submissions:
        by_pair[(s.user_id, s.challenge_id)].append(s)

    stumbled = recovered = 0
    for attempts in by_pair.values():
        if attempts[0].status == SubmissionStatus.accepted:
            continue
        stumbled += 1
        if any(a.status == SubmissionStatus.accepted for a in attempts):
            recovered += 1
    # No one has stumbled yet, so there is nothing to recover from. Scoring
    # that as 0 would punish a cohort for finding the work easy.
    recovery = round(100 * recovered / stumbled) if stumbled else None

    parts = [completion, participation] + ([recovery] if recovery is not None else [])
    overall = round(sum(parts) / len(parts))

    tier = next(name for name, floor in TIERS if overall >= floor)
    # How far to the next tier up, for the "what would move this" line.
    higher = [(n, f) for n, f in TIERS if f > overall]
    next_tier = min(higher, key=lambda t: t[1]) if higher else None

    return {
        "overall": overall,
        "tier": tier,
        "tier_slug": tier.lower(),
        "next_tier": next_tier[0] if next_tier else None,
        "next_floor": next_tier[1] if next_tier else None,
        "to_next": (next_tier[1] - overall) if next_tier else 0,
        "components": [
            {"key": "completion", "label": "Completion", "value": completion,
             "detail": f"{solved} of {pairs} assigned challenges solved"},
            {"key": "participation", "label": "Participation", "value": participation,
             "detail": f"{engaged} of {len(trainees)} have attempted at least one challenge"},
        ] + ([{"key": "recovery", "label": "Recovery", "value": recovery,
               "detail": f"{recovered} of {stumbled} first-attempt failures went on to pass"}]
             if recovery is not None else []),
        "thresholds": TIERS,
    }


# ---------------------------------------------------------------------------
# Per-trainee performance
# ---------------------------------------------------------------------------
# The same shape as batch performance, so a trainee reading their own profile
# and an instructor reading the batch card are looking at the same idea. The
# components differ because "participation" is meaningless for one person.

def trainee_performance(db: Session, batch, user, challenges, their_submissions) -> dict | None:
    """One trainee's standing.

      completion   solved / assigned. The headline.
      persistence  of the challenges whose first attempt failed, how many they
                   came back and solved. The course's actual value: not getting
                   it right first time, but not giving up.
      coverage     how many they have attempted at all. Separates "stuck on
                   something hard" from "hasn't opened it".

    Returns None when nothing is assigned — there is no performance to report,
    and inventing a Bronze for someone who has been given no work is unfair.
    """
    if not challenges:
        return None

    by_challenge: dict = defaultdict(list)
    for s in their_submissions:
        by_challenge[s.challenge_id].append(s)
    for attempts in by_challenge.values():
        attempts.sort(key=lambda s: s.created_at)

    assigned = len(challenges)
    solved = sum(
        1 for c in challenges
        if any(s.status == SubmissionStatus.accepted for s in by_challenge.get(c.id, []))
    )
    attempted = sum(1 for c in challenges if by_challenge.get(c.id))

    completion = round(100 * solved / assigned)
    coverage = round(100 * attempted / assigned)

    stumbled = recovered = 0
    for c in challenges:
        attempts = by_challenge.get(c.id, [])
        if not attempts or attempts[0].status == SubmissionStatus.accepted:
            continue
        stumbled += 1
        if any(s.status == SubmissionStatus.accepted for s in attempts):
            recovered += 1
    persistence = round(100 * recovered / stumbled) if stumbled else None

    parts = [completion, coverage] + ([persistence] if persistence is not None else [])
    overall = round(sum(parts) / len(parts))

    tier = next(name for name, floor in TIERS if overall >= floor)
    higher = [(n, f) for n, f in TIERS if f > overall]
    next_tier = min(higher, key=lambda t: t[1]) if higher else None

    # "Solve N more to reach Gold" — found by simulating, not by algebra, because
    # solving one more challenge moves completion AND coverage at once and the
    # honest answer is whatever actually crosses the line.
    needed = None
    if next_tier:
        for extra in range(1, assigned - solved + 1):
            sim_solved = solved + extra
            sim_attempted = max(attempted, sim_solved)
            sim_parts = [
                round(100 * sim_solved / assigned),
                round(100 * sim_attempted / assigned),
            ] + ([persistence] if persistence is not None else [])
            if round(sum(sim_parts) / len(sim_parts)) >= next_tier[1]:
                needed = extra
                break

    return {
        "overall": overall,
        "tier": tier,
        "tier_slug": tier.lower(),
        "next_tier": next_tier[0] if next_tier else None,
        "next_floor": next_tier[1] if next_tier else None,
        "needed": needed,
        "solved": solved,
        "assigned": assigned,
        "attempted": attempted,
        "components": [
            {"label": "Completion", "value": completion,
             "detail": f"{solved} of {assigned} solved"},
            {"label": "Coverage", "value": coverage,
             "detail": f"{attempted} of {assigned} attempted"},
        ] + ([{"label": "Persistence", "value": persistence,
               "detail": f"came back and solved {recovered} of {stumbled} after a failed first try"}]
             if persistence is not None else []),
        "thresholds": TIERS,
    }


# ---------------------------------------------------------------------------
# Trophies
# ---------------------------------------------------------------------------
# Deliberately NONE of these reward speed. Rewarding "solved it fastest" in a
# course whose whole argument is that the fourth attempt teaches more than the
# first would undercut the teaching. Every one of these is earned by finishing,
# by trying everything, or by coming back after a failure.

TROPHY_DEFS = [
    ("first-solve", "First solve", "Solved your first challenge", "star"),
    ("halfway", "Halfway", "Solved half of what's been assigned", "flag"),
    ("clean-sweep", "Clean sweep", "Solved everything assigned to you", "crown"),
    ("explorer", "Explorer", "Opened and attempted every assigned challenge", "compass"),
    ("comeback", "Comeback", "Solved a challenge that had beaten you 3 times", "bolt"),
    ("unbroken", "Unbroken", "Came back from 5 failed first attempts", "shield"),
]


def trophies(challenges, their_submissions) -> list[dict]:
    """Which badges this trainee has earned, and progress toward the rest.

    Locked trophies are shown too, with their requirement spelled out — a
    trophy you cannot see is not a goal, and a locked one you understand is
    the whole point.
    """
    if not challenges:
        return []

    by_challenge: dict = defaultdict(list)
    for s in their_submissions:
        by_challenge[s.challenge_id].append(s)
    for attempts in by_challenge.values():
        attempts.sort(key=lambda s: s.created_at)

    assigned = len(challenges)
    solved_ids = {
        c.id for c in challenges
        if any(s.status == SubmissionStatus.accepted for s in by_challenge.get(c.id, []))
    }
    solved = len(solved_ids)
    attempted = sum(1 for c in challenges if by_challenge.get(c.id))

    hard_won = 0        # solved after 3+ failures on the same challenge
    recovered = 0       # solved after the first attempt failed
    for c in challenges:
        attempts = by_challenge.get(c.id, [])
        if not attempts:
            continue
        fails_before_pass = 0
        for s in attempts:
            if s.status == SubmissionStatus.accepted:
                if fails_before_pass >= 3:
                    hard_won += 1
                if fails_before_pass >= 1:
                    recovered += 1
                break
            fails_before_pass += 1

    half = max(1, assigned // 2)
    state = {
        "first-solve": (solved >= 1, solved, 1),
        "halfway": (solved >= half, solved, half),
        "clean-sweep": (solved == assigned and assigned > 0, solved, assigned),
        "explorer": (attempted == assigned and assigned > 0, attempted, assigned),
        "comeback": (hard_won >= 1, hard_won, 1),
        "unbroken": (recovered >= 5, recovered, 5),
    }

    out = []
    for key, name, description, icon in TROPHY_DEFS:
        earned, have, need = state[key]
        out.append({
            "key": key, "name": name, "description": description, "icon": icon,
            "earned": earned, "have": min(have, need), "need": need,
            "percent": round(100 * min(have, need) / need) if need else 0,
        })
    return out


# ---------------------------------------------------------------------------
# Leaderboard
# ---------------------------------------------------------------------------

def leaderboard(db: Session, batch, trainees, challenges, viewer=None) -> dict:
    """Everyone in the batch, ranked, plus who the viewer is chasing.

    A public ranking in a batch of twelve motivates the top half and can
    flatten the bottom half — and this product's own copy says failure is
    information, not judgement. Three deliberate choices keep the motivation
    without the shaming:

      1. `chasing` is the point. Each viewer gets the ONE person immediately
         above them and the exact gap, which is an achievable target. The full
         table is context; that line is the motivation.
      2. Nothing marks the bottom. There is no "last place" styling, no wooden
         spoon, no red. Rank is a number, and the row's own progress is what is
         emphasised.
      3. Ties share a rank, so two people on the same score are level rather
         than arbitrarily ordered against each other.
    """
    submissions = (
        db.query(Submission)
        .filter(Submission.batch_id == batch.id)
        .order_by(Submission.created_at)
        .all()
    )
    by_user: dict = defaultdict(list)
    for s in submissions:
        by_user[s.user_id].append(s)

    rows = []
    for t in trainees:
        perf = trainee_performance(db, batch, t, challenges, by_user.get(t.id, []))
        rows.append({
            "user": t,
            "score": perf["overall"] if perf else 0,
            "solved": perf["solved"] if perf else 0,
            "assigned": len(challenges),
            "tier": perf["tier"] if perf else None,
            "tier_slug": perf["tier_slug"] if perf else None,
        })

    rows.sort(key=lambda r: (-r["score"], -r["solved"], r["user"].full_name))

    # Standard competition ranking: equal scores share a rank.
    rank = 0
    previous = None
    for i, r in enumerate(rows, start=1):
        if previous is None or r["score"] != previous:
            rank = i
            previous = r["score"]
        r["rank"] = rank

    me = next((r for r in rows if viewer and r["user"].id == viewer.id), None)

    # The person directly above — skipping anyone level with the viewer, since
    # "catch up with someone you have already caught" is not a target.
    chasing = None
    if me:
        ahead = [r for r in rows if r["score"] > me["score"]]
        if ahead:
            target = min(ahead, key=lambda r: r["score"])
            chasing = {"row": target, "gap": target["score"] - me["score"]}

    return {
        "rows": rows,
        "me": me,
        "chasing": chasing,
        "leader": rows[0] if rows else None,
        "at_top": bool(me and rows and me["rank"] == 1),
    }


def momentum(challenges, their_submissions, days: int = 14) -> dict:
    """Recent solving activity — deliberately NOT a streak.

    Streaks are the most-cited engagement pattern and the wrong one here twice
    over: a DAILY streak breaks constantly in a course that meets weekly, and
    any streak resets to zero on a failure, which would contradict the whole
    argument this course makes about failing being part of it. The person a
    reset would hit hardest is exactly the person who needs encouragement.

    So this counts up and never punishes: challenges solved in the recent
    window, and the day the last one landed.
    """
    if not challenges:
        return {"recent": 0, "last_solved": None, "days": days, "live": True}

    cutoff = utcnow() - timedelta(days=days)
    solved_at: dict = {}
    for s in sorted(their_submissions, key=lambda s: s.created_at):
        if s.status == SubmissionStatus.accepted and s.challenge_id not in solved_at:
            solved_at[s.challenge_id] = s.created_at

    assigned = {c.id for c in challenges}
    times = [t for cid, t in solved_at.items() if cid in assigned]
    last = max(times) if times else None

    # `live` is what stops this turning into a reproach.
    #
    # The count is anchored to now, so once a batch ends it reads 0 forever —
    # and a 0 sitting in a row of achievements tells someone who solved the
    # lot in August that they have done nothing. That is precisely the person
    # this is not supposed to punish, which is the same reason it counts solves
    # rather than keeping a streak.
    #
    # So when there has been no recent activity at all, the caller shows when
    # they last solved something instead of how little they did this fortnight.
    return {
        "recent": sum(1 for t in times if t >= cutoff),
        "last_solved": last,
        "days": days,
        "live": last is not None and last >= cutoff,
    }

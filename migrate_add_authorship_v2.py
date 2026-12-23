#!/usr/bin/env python
"""
One-off, non-destructive schema update: server-side authorship signals.

There is still no migration tool wired up (see rounds/README.md), and
`create_all()` adds missing TABLES but never alters existing ones — so a new
column on an existing database simply never appears. The documented workaround
has been "delete the database and re-seed", which is fine on an empty demo and
wrong the moment there is data worth keeping.

This script does it in place instead. It is idempotent: run it as many times as
you like.

    rounds/.venv/bin/python rounds/migrate_add_authorship_v2.py

Adds:
  challenge_views                     server-stamped "first opened" per trainee
  authorship_signals.server_seconds   open-to-submit, measured on our clock
  authorship_signals.retyped_paste    this attempt hand-retypes an earlier
                                      pasted one
  authorship_signals.retyped_from_id  which earlier attempt it retypes
  authorship_signals.focus_*          editor focus loss: count, total and
                                      longest time away, and the assessment-
                                      mode flag
  authorship_signals.blocked_*        blocked paste attempts: count, total and
                                      largest size (never the contents)
  challenges.assessment_mode          per-challenge invigilated-exam toggle
  challenges.allow_paste              per-challenge paste escape hatch
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from sqlalchemy import inspect, text  # noqa: E402

from app.db import engine  # noqa: E402


def column_exists(conn, table: str, column: str) -> bool:
    rows = conn.execute(text(f"PRAGMA table_info({table})")).fetchall()
    return any(r[1] == column for r in rows)


def main() -> int:
    inspector = inspect(engine)
    tables = set(inspector.get_table_names())

    if "authorship_signals" not in tables:
        print("No authorship_signals table — nothing to migrate.")
        print("A fresh database gets the new shape from create_all() on startup.")
        return 0

    with engine.begin() as conn:
        if "challenge_views" not in tables:
            conn.execute(text("""
                CREATE TABLE challenge_views (
                    id INTEGER NOT NULL PRIMARY KEY,
                    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    challenge_id INTEGER NOT NULL REFERENCES challenges(id) ON DELETE CASCADE,
                    batch_id INTEGER NOT NULL REFERENCES batches(id) ON DELETE CASCADE,
                    first_viewed_at DATETIME NOT NULL,
                    CONSTRAINT uq_challenge_view UNIQUE (user_id, challenge_id, batch_id)
                )
            """))
            print("  created  challenge_views")
        else:
            print("  exists   challenge_views")

        for column, ddl in [
            ("server_seconds", "ALTER TABLE authorship_signals ADD COLUMN server_seconds INTEGER"),
            ("retyped_paste",
             "ALTER TABLE authorship_signals ADD COLUMN retyped_paste BOOLEAN DEFAULT 0 NOT NULL"),
            ("retyped_from_id",
             "ALTER TABLE authorship_signals ADD COLUMN retyped_from_id INTEGER "
             "REFERENCES submissions(id) ON DELETE SET NULL"),
            ("focus_losses",
             "ALTER TABLE authorship_signals ADD COLUMN focus_losses INTEGER DEFAULT 0 NOT NULL"),
            ("away_ms",
             "ALTER TABLE authorship_signals ADD COLUMN away_ms INTEGER DEFAULT 0 NOT NULL"),
            ("longest_away_ms",
             "ALTER TABLE authorship_signals ADD COLUMN longest_away_ms INTEGER DEFAULT 0 NOT NULL"),
            ("focus_flagged",
             "ALTER TABLE authorship_signals ADD COLUMN focus_flagged BOOLEAN DEFAULT 0 NOT NULL"),
            ("blocked_pastes",
             "ALTER TABLE authorship_signals ADD COLUMN blocked_pastes INTEGER DEFAULT 0 NOT NULL"),
            ("blocked_chars",
             "ALTER TABLE authorship_signals ADD COLUMN blocked_chars INTEGER DEFAULT 0 NOT NULL"),
            ("largest_blocked",
             "ALTER TABLE authorship_signals ADD COLUMN largest_blocked INTEGER DEFAULT 0 NOT NULL"),
        ]:
            if column_exists(conn, "authorship_signals", column):
                print(f"  exists   authorship_signals.{column}")
            else:
                conn.execute(text(ddl))
                print(f"  added    authorship_signals.{column}")

        if not column_exists(conn, "challenges", "allow_paste"):
            conn.execute(text(
                "ALTER TABLE challenges ADD COLUMN allow_paste BOOLEAN DEFAULT 0 NOT NULL"
            ))
            print("  added    challenges.allow_paste")
        else:
            print("  exists   challenges.allow_paste")

        if not column_exists(conn, "challenges", "assessment_mode"):
            conn.execute(text(
                "ALTER TABLE challenges ADD COLUMN assessment_mode "
                "BOOLEAN DEFAULT 0 NOT NULL"
            ))
            print("  added    challenges.assessment_mode")
        else:
            print("  exists   challenges.assessment_mode")

    print("\nDone. Existing submissions keep their history; the new columns are")
    print("empty for them and fill in from the next submission onward.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

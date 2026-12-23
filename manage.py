#!/usr/bin/env python
"""
Rounds — command-line admin.

For the things you shouldn't need a web page to do: creating the first
instructor account (there's no one to log in as yet), seeing who exists, and
resetting a password when someone is locked out.

    rounds/.venv/bin/python rounds/manage.py users
    rounds/.venv/bin/python rounds/manage.py create-admin you@example.com "Your Name"
    rounds/.venv/bin/python rounds/manage.py reset-password someone@example.com
    rounds/.venv/bin/python rounds/manage.py promote someone@example.com
    rounds/.venv/bin/python rounds/manage.py batches
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.auth import hash_password  # noqa: E402
from app.db import SessionLocal, init_db  # noqa: E402
from app.models import Batch, Enrollment, Role, Submission, User  # noqa: E402
from app.routers.admin import temp_password  # noqa: E402


def cmd_users(db, args) -> int:
    users = db.query(User).order_by(User.role, User.full_name).all()
    if not users:
        print("No accounts yet. Create one:")
        print('  rounds/.venv/bin/python rounds/manage.py create-admin you@example.com "Your Name"')
        return 0

    print(f"{'ROLE':<9} {'EMAIL':<34} {'NAME':<22} {'BATCHES':<9} SUBS")
    print("-" * 84)
    for u in users:
        batches = len(u.enrollments)
        subs = db.query(Submission).filter(Submission.user_id == u.id).count()
        flags = []
        if u.must_change_password:
            flags.append("must-change-pw")
        if not u.is_active:
            flags.append("INACTIVE")
        suffix = ("  " + " ".join(flags)) if flags else ""
        print(f"{u.role.value:<9} {u.email:<34} {u.full_name:<22} {batches:<9} {subs}{suffix}")
    return 0


def cmd_create_admin(db, args) -> int:
    email = args.email.strip().lower()
    if db.query(User).filter(User.email == email).one_or_none():
        print(f"{email} already exists. To make them an instructor:")
        print(f"  rounds/.venv/bin/python rounds/manage.py promote {email}")
        return 1

    pw = args.password or temp_password(12)
    db.add(User(
        email=email,
        full_name=args.name or email.split("@")[0].replace(".", " ").title(),
        password_hash=hash_password(pw),
        role=Role.admin,
        # Only force a change if we generated the password — if they chose it,
        # there's nothing to rotate.
        must_change_password=args.password is None,
    ))
    db.commit()

    print("=" * 62)
    print("  INSTRUCTOR ACCOUNT CREATED")
    print(f"    email:    {email}")
    print(f"    password: {pw}")
    if args.password is None:
        print("  Shown once — you'll be asked to change it at first sign-in.")
    print("=" * 62)
    return 0


def cmd_reset_password(db, args) -> int:
    user = db.query(User).filter(User.email == args.email.strip().lower()).one_or_none()
    if user is None:
        print(f"No account for {args.email}")
        return 1
    pw = args.password or temp_password()
    user.password_hash = hash_password(pw)
    user.must_change_password = args.password is None
    db.commit()
    print(f"{user.full_name} <{user.email}>")
    print(f"  new password: {pw}")
    if args.password is None:
        print("  They'll be asked to choose their own at next sign-in.")
    return 0


def cmd_promote(db, args) -> int:
    user = db.query(User).filter(User.email == args.email.strip().lower()).one_or_none()
    if user is None:
        print(f"No account for {args.email}")
        return 1
    user.role = Role.admin
    db.commit()
    print(f"{user.email} is now an instructor.")
    return 0


def cmd_demote(db, args) -> int:
    user = db.query(User).filter(User.email == args.email.strip().lower()).one_or_none()
    if user is None:
        print(f"No account for {args.email}")
        return 1
    admins = db.query(User).filter(User.role == Role.admin).count()
    if user.role == Role.admin and admins <= 1:
        print("That's the only instructor account — refusing, or nobody could administer this.")
        return 1
    user.role = Role.trainee
    db.commit()
    print(f"{user.email} is now a trainee.")
    return 0


def cmd_batches(db, args) -> int:
    batches = db.query(Batch).order_by(Batch.id).all()
    if not batches:
        print("No batches yet — create one at /admin.")
        return 0
    for b in batches:
        n = db.query(Enrollment).filter(Enrollment.batch_id == b.id).count()
        subs = db.query(Submission).filter(Submission.batch_id == b.id).count()
        tag = " [archived]" if b.is_archived else ""
        print(f"  {b.name}{tag}")
        print(f"    /admin/batch/{b.slug}  ·  {n} trainees  ·  {subs} submissions")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Rounds admin CLI",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("users", help="list every account")
    sub.add_parser("batches", help="list every batch")

    p = sub.add_parser("create-admin", help="create an instructor account")
    p.add_argument("email")
    p.add_argument("name", nargs="?", default=None)
    p.add_argument("--password", default=None,
                   help="set a specific password instead of generating one")

    p = sub.add_parser("reset-password", help="give an account a new password")
    p.add_argument("email")
    p.add_argument("--password", default=None)

    p = sub.add_parser("promote", help="make an account an instructor")
    p.add_argument("email")

    p = sub.add_parser("demote", help="make an account a trainee")
    p.add_argument("email")

    args = parser.parse_args()

    init_db()
    db = SessionLocal()
    try:
        handler = {
            "users": cmd_users,
            "batches": cmd_batches,
            "create-admin": cmd_create_admin,
            "reset-password": cmd_reset_password,
            "promote": cmd_promote,
            "demote": cmd_demote,
        }[args.command]
        return handler(db, args)
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())

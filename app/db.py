"""Database engine and session handling."""

from __future__ import annotations

from pathlib import Path
from typing import Iterator

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from .config import APP_DIR, settings
from .models import Base

if settings.database_url.startswith("sqlite"):
    Path(settings.database_url.replace("sqlite:///", "")).parent.mkdir(
        parents=True, exist_ok=True
    )

engine = create_engine(
    settings.database_url,
    # SQLite + a threaded web server: FastAPI runs sync endpoints in a
    # threadpool, so connections cross threads.
    connect_args={"check_same_thread": False}
    if settings.database_url.startswith("sqlite")
    else {},
    pool_pre_ping=True,
)


@event.listens_for(Engine, "connect")
def _sqlite_pragmas(dbapi_connection, connection_record):
    """SQLite defaults are wrong for a web app; fix them on every connection.

    WAL matters most here: without it, one grading run holding a write lock
    blocks every reader, so the whole site stalls while someone submits.
    """
    if not settings.database_url.startswith("sqlite"):
        return
    cur = dbapi_connection.cursor()
    cur.execute("PRAGMA journal_mode=WAL")      # readers don't block writers
    cur.execute("PRAGMA foreign_keys=ON")       # OFF by default — cascades need it
    cur.execute("PRAGMA busy_timeout=10000")    # wait, don't instantly fail, on lock
    cur.execute("PRAGMA synchronous=NORMAL")    # safe with WAL, much faster
    cur.close()


SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


def init_db() -> None:
    """Bring the database up to the current schema.

    This used to be `create_all()`, which creates missing TABLES and never
    alters existing ones — so adding a column to a model did nothing to a
    database that already existed, and the app then failed at runtime on the
    missing column. The documented workaround was to delete the database and
    re-seed, and following it destroyed real trainee data once.

    Alembic owns the schema now, and it is the only thing that touches it:
    leaving `create_all()` in alongside it would give two sources of truth and
    reintroduce exactly the drift it is here to prevent.

    Migrating on startup rather than as a separate deploy step is a deliberate
    choice for this shape of deployment — one instance, one worker, one SQLite
    file. It means the schema cannot be left behind by a deploy that forgot a
    command.

    It used to say here that this "would be the wrong default for several
    replicas, which would race each other". That is about to stop being
    hypothetical: the training portal runs on Kubernetes, where a rollout
    starts every replica at once and all of them would run `upgrade head`
    against one database simultaneously. Two concurrent Alembic runs can
    double-apply a migration or deadlock on the version table.

    So on PostgreSQL the migration is wrapped in a SESSION-LEVEL ADVISORY
    LOCK. The first replica to arrive takes it and migrates; the others block
    on the lock, then wake up, find the schema already current and do nothing.
    The lock lives in PostgreSQL rather than in the app, so it works across
    pods and survives one of them being killed mid-migration — the connection
    drops, PostgreSQL releases the lock, and the next replica continues.

    SQLite keeps the old unlocked path: a single file with a single process
    has nothing to race, and there is no advisory-lock equivalent.
    """
    from alembic import command
    from alembic.config import Config
    from sqlalchemy import text

    cfg = Config(str(APP_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(APP_DIR / "migrations"))

    if not settings.database_url.startswith("postgresql"):
        command.upgrade(cfg, "head")
        return

    # A FIXED application id. It only has to be the same number in every
    # replica and unlikely to collide with another application sharing the
    # database. Changing it silently disables the mutual exclusion, so it is
    # a constant, not a setting.
    lock_key = 0x524F554E4453   # the ASCII bytes of "ROUNDS", as one integer
    with engine.connect() as conn:
        conn.execute(text("SELECT pg_advisory_lock(:k)"), {"k": lock_key})
        try:
            command.upgrade(cfg, "head")
        finally:
            # Explicit, rather than relying on the connection closing: a
            # pooled connection can be handed back still holding the lock.
            conn.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": lock_key})


def get_db() -> Iterator[Session]:
    """FastAPI dependency — one session per request, always closed."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()

"""Alembic environment for Rounds.

Two things here are load-bearing and easy to get wrong:

1. The database URL comes from the app's own settings, NOT from alembic.ini.
   Production points DATABASE_URL at a different file from the one on your
   laptop, and a URL committed in an ini file is exactly how a migration gets
   run against the wrong database.

2. render_as_batch=True. SQLite's ALTER TABLE can add a column and little
   else — it cannot drop one, change a type, or add most constraints. Batch
   mode makes Alembic do it the long way round (create a new table, copy the
   rows, swap the names), which is the only way most migrations run at all
   here. Without this, autogenerate happily writes migrations that fail on
   the server with real data in them.
"""

from __future__ import annotations

import os
import sys
from logging.config import fileConfig

from alembic import context
from sqlalchemy import engine_from_config, pool

# rounds/ on the path, so `app` imports the same way it does everywhere else.
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.config import settings          # noqa: E402
from app.models import Base              # noqa: E402

config = context.config
config.set_main_option("sqlalchemy.url", settings.database_url)

if config.config_file_name is not None:
    # disable_existing_loggers=False is load-bearing. The default (True) is
    # harmless from the `alembic` command line, but init_db() runs migrations
    # INSIDE the web server at startup — and the default then silences every
    # logger that already exists: uvicorn's startup and access logs, every
    # app warning after it. The server ran on with nothing in its logs, which
    # in a Kubernetes pod means `kubectl logs` goes quiet exactly when you
    # need it.
    fileConfig(config.config_file_name, disable_existing_loggers=False)

target_metadata = Base.metadata


def run_migrations_offline() -> None:
    context.configure(
        url=settings.database_url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        render_as_batch=True,
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    with connectable.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            render_as_batch=True,
            compare_type=True,
        )
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()

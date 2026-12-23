"""record why a challenge has no test case

Revision ID: 0fdb3add310d
Revises: 1a05c81ad5bb
Create Date: 2026-11-20 04:53:35.269628

Hand-edited after autogenerate, which got two things wrong:

1. It emitted a drop/create of the unnamed foreign key on
   authorship_signals.retyped_from_id, and warned in the same breath that the
   directive "will fail as rendered" because the constraint has no name. The
   live schema and the model already agree here — autogenerate simply cannot
   match an unnamed constraint — so the whole pair is removed. Nothing about
   that table is changing.

2. It added the column as nullable=False with no default. There are already
   ten challenges, and SQLite will not add a NOT NULL column to a populated
   table without one. server_default="" gives the existing rows a value, and
   "" is exactly what the column means: no note, i.e. no reason recorded.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '0fdb3add310d'
down_revision: Union[str, Sequence[str], None] = '1a05c81ad5bb'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    with op.batch_alter_table('challenges', schema=None) as batch_op:
        batch_op.add_column(
            sa.Column('autograde_note', sa.Text(), nullable=False, server_default='')
        )


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table('challenges', schema=None) as batch_op:
        batch_op.drop_column('autograde_note')

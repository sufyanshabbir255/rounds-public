"""track when an instructor last read their alerts

Revision ID: f707a6622a79
Revises: 0fdb3add310d
Create Date: 2026-11-23 09:12:11.404300

Hand-edited after autogenerate, for the same reason as 0fdb3add310d: it emitted
a drop/create of the unnamed foreign key on authorship_signals.retyped_from_id
and warned in the same breath that the directive "will fail as rendered"
because the constraint has no name. The live schema and the model already
agree — autogenerate simply cannot match an unnamed constraint — so the pair is
removed. Nothing about that table changes here.

The column itself is nullable with no default on purpose. NULL means "has never
opened the alerts page", which is the correct state for every existing
instructor and every account created later: everything flagged so far is
unseen, so the badge starts by showing the real backlog rather than a
reassuring zero.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'f707a6622a79'
down_revision: Union[str, Sequence[str], None] = '0fdb3add310d'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    with op.batch_alter_table('users', schema=None) as batch_op:
        batch_op.add_column(sa.Column('alerts_seen_at', sa.DateTime(), nullable=True))


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table('users', schema=None) as batch_op:
        batch_op.drop_column('alerts_seen_at')

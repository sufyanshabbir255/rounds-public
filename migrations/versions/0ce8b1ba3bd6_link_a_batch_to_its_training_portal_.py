"""link a batch to its training portal cohort

Revision ID: 0ce8b1ba3bd6
Revises: f707a6622a79
Create Date: 2026-12-18

Hand-edited after autogenerate, for the third time and the same reason: it
emitted a drop/create of the unnamed foreign key on
authorship_signals.retyped_from_id and warned that the directive "will fail as
rendered" because the constraint has no name. The model and the live schema
already agree; autogenerate simply cannot match an unnamed constraint. Removed.

The column is nullable with no default. NULL means "this batch has no
counterpart in the training portal", which is true of every batch that exists
today and will stay true of any run outside the portal.

The unique index is created explicitly rather than through the column's
unique=True, so it carries a name. SQLite cannot drop an unnamed index, which
would make the downgrade impossible to write.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '0ce8b1ba3bd6'
down_revision: Union[str, Sequence[str], None] = 'f707a6622a79'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    with op.batch_alter_table('batches', schema=None) as batch_op:
        batch_op.add_column(sa.Column('portal_batch_id', sa.String(length=64), nullable=True))
        batch_op.create_index('ix_batches_portal_batch_id', ['portal_batch_id'], unique=True)


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table('batches', schema=None) as batch_op:
        batch_op.drop_index('ix_batches_portal_batch_id')
        batch_op.drop_column('portal_batch_id')

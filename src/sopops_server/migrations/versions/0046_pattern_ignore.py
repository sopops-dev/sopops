"""Patterns can be ignored (`patterns.ignored_at`, `ignored_by`): hidden from the patterns page, the review queue and
Insights callouts until someone restores them.

Revision ID: 0046
Revises: 0045
Create Date: 2026-11-29
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0046"
down_revision: Union[str, None] = "0045"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("patterns") as batch:
        batch.add_column(sa.Column("ignored_at", sa.DateTime(timezone=True), nullable=True))
        batch.add_column(sa.Column("ignored_by", sa.String(256), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("patterns") as batch:
        batch.drop_column("ignored_by")
        batch.drop_column("ignored_at")

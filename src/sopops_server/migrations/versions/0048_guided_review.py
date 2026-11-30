"""Persist the guided first-review session on its scoped import."""

import sqlalchemy as sa
from alembic import op

revision = "0048"
down_revision = "0047"
branch_labels = depends_on = None


def upgrade():
    op.add_column("imports", sa.Column("guided_review", sa.JSON(), nullable=True))


def downgrade():
    with op.batch_alter_table("imports") as batch:
        batch.drop_column("guided_review")

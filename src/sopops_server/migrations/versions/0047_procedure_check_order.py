"""Record whether the published procedure explicitly required its step sequence."""

import sqlalchemy as sa
from alembic import op

revision = "0047"
down_revision = "0046"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("procedure_checks", sa.Column("order_matters", sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade() -> None:
    with op.batch_alter_table("procedure_checks") as batch:
        batch.drop_column("order_matters")

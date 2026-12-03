"""Allow a workspace to limit its clustering evidence window."""
import sqlalchemy as sa
from alembic import op

revision = "0052"
down_revision = "0051"
branch_labels = depends_on = None


def upgrade():
    op.add_column("workspaces", sa.Column("pattern_window_days", sa.Integer(), nullable=True))


def downgrade():
    op.drop_column("workspaces", "pattern_window_days")

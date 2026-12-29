"""Keep the last Insights overview per set of filters, to show while a new one is worked out."""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0054"
down_revision = "0053"
branch_labels = depends_on = None


def upgrade():
    op.create_table("insight_results",
                    sa.Column("id", sa.String(36), primary_key=True),
                    sa.Column("workspace_id", sa.String(128), nullable=False),
                    sa.Column("key", sa.String(64), nullable=False),
                    sa.Column("result", sa.JSON().with_variant(JSONB(), "postgresql"), nullable=False),
                    sa.Column("computed_at", sa.DateTime(timezone=True), nullable=False),
                    sa.Column("refreshing_since", sa.DateTime(timezone=True)),
                    sa.UniqueConstraint("workspace_id", "key", name="uq_insight_results_key"))


def downgrade():
    op.drop_table("insight_results")

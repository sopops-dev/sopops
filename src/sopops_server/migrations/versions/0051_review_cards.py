"""Group patterns under a stable, workspace-wide correction."""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0051"
down_revision = "0050"
branch_labels = depends_on = None


def upgrade():
    op.create_table("review_cards",
                    sa.Column("id", sa.String(36), primary_key=True),
                    sa.Column("workspace_id", sa.String(128), nullable=False, index=True),
                    sa.Column("title", sa.String(256), nullable=False),
                    sa.Column("anchor", sa.JSON().with_variant(JSONB(), "postgresql"), nullable=False),
                    sa.Column("conditions", sa.Text(), nullable=False))
    op.create_table("review_card_members",
                    sa.Column("pattern_id", sa.String(36), sa.ForeignKey("patterns.id", ondelete="CASCADE"), primary_key=True),
                    sa.Column("card_id", sa.String(36), sa.ForeignKey("review_cards.id"), nullable=False, index=True),
                    sa.Column("fingerprint", sa.String(64), nullable=False))
    op.create_table("review_card_fixes",
                    sa.Column("id", sa.String(36), primary_key=True),
                    sa.Column("card_id", sa.String(36), sa.ForeignKey("review_cards.id"), nullable=False, index=True),
                    sa.Column("sources", sa.JSON().with_variant(JSONB(), "postgresql"), nullable=False),
                    sa.Column("reviewer", sa.String(256)),
                    sa.Column("note", sa.Text(), nullable=False),
                    sa.Column("observed_through", sa.DateTime(timezone=True), nullable=False),
                    sa.Column("at", sa.DateTime(timezone=True), nullable=False))


def downgrade():
    op.drop_table("review_card_fixes")
    op.drop_table("review_card_members")
    op.drop_table("review_cards")

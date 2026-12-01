"""Remove agent and session tags and the workspace tag exclusion setting."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0050"
down_revision = "0049"
branch_labels = depends_on = None


def upgrade():
    op.execute("UPDATE sessions SET status_reason = 'Excluded by a previous workspace setting.' "
               "WHERE status = 'excluded' AND status_reason LIKE 'Not checked: tagged %'")
    op.drop_table("session_tags")
    op.drop_table("agent_tags")
    op.drop_column("workspaces", "analysis_skip_tags")


def downgrade():
    op.add_column("workspaces", sa.Column(
        "analysis_skip_tags", sa.JSON().with_variant(JSONB(), "postgresql"), nullable=False, server_default="[]",
    ))
    op.create_table(
        "agent_tags",
        sa.Column("workspace", sa.String(128), primary_key=True),
        sa.Column("agent", sa.String(256), primary_key=True),
        sa.Column("tag", sa.String(64), primary_key=True),
    )
    op.create_table(
        "session_tags",
        sa.Column("session_id", sa.String(36), primary_key=True),
        sa.Column("tag", sa.String(64), primary_key=True),
        sa.Column("workspace_id", sa.String(128), nullable=False),
        sa.ForeignKeyConstraint(["session_id"], ["sessions.id"], name="fk_session_tags_session", ondelete="CASCADE"),
    )
    op.create_index("ix_session_tags_workspace_tag", "session_tags", ["workspace_id", "tag"])

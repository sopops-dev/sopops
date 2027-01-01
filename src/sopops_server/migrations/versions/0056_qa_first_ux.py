"""QA-first UX schema: workspace ui_mode/prompt_source, prompt sync tables, rule buckets, and fix handoffs.

Existing workspaces with a published release or authored files migrate to `ui_mode = 'classic'` so current customers
keep their workflow intact with zero day-1 disruption. New workspaces default to `ui_mode = 'qa'`.

Revision ID: 0056
Revises: 0055
Create Date: 2026-12-31
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0056"
down_revision: Union[str, None] = "0055"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("workspaces") as batch:
        batch.add_column(sa.Column("ui_mode", sa.String(16), nullable=False, server_default="qa"))
        batch.add_column(sa.Column("prompt_source", sa.String(32), nullable=True))

    with op.batch_alter_table("capture_settings") as batch:
        batch.add_column(sa.Column("write_scope_detected", sa.Boolean(), nullable=True))

    # Preserve existing workspaces that already published a release or authored files in classic mode.
    op.execute(
        sa.text(
            "UPDATE workspaces SET ui_mode = 'classic' "
            "WHERE current_release IS NOT NULL "
            "OR EXISTS (SELECT 1 FROM file_versions WHERE file_versions.workspace = workspaces.workspace)"
        )
    )

    op.create_table(
        "agent_prompt_state",
        sa.Column("workspace_id", sa.String(128), nullable=False),
        sa.Column("agent_id", sa.String(256), nullable=False),
        sa.Column("prompt_source", sa.String(32), nullable=False),
        sa.Column("raw_prompt_hash", sa.String(16), nullable=False),
        sa.Column("normalized_prompt_hash", sa.String(64), nullable=False),
        sa.Column("implicit_version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("release_number", sa.Integer(), nullable=True),
        sa.Column("pending_normalized_hash", sa.String(64), nullable=True),
        sa.Column("pending_seen_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_extracted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.workspace"], name="fk_agent_prompt_state_workspace"),
        sa.PrimaryKeyConstraint("workspace_id", "agent_id"),
    )

    op.create_table(
        "agent_prompt_versions",
        sa.Column("id", sa.String(36), nullable=False),
        sa.Column("workspace_id", sa.String(128), nullable=False),
        sa.Column("agent_id", sa.String(256), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("prompt_source", sa.String(32), nullable=False),
        sa.Column("raw_prompt_hash", sa.String(16), nullable=False),
        sa.Column("normalized_prompt_hash", sa.String(64), nullable=False),
        sa.Column("release_number", sa.Integer(), nullable=True),
        sa.Column("fidelity_score", sa.Float(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.workspace"], name="fk_agent_prompt_versions_workspace"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("workspace_id", "agent_id", "version", name="uq_agent_prompt_versions_ver"),
    )
    op.create_index("ix_agent_prompt_versions_ws_agent", "agent_prompt_versions", ["workspace_id", "agent_id"])

    op.create_table(
        "rule_buckets",
        sa.Column("workspace_id", sa.String(128), nullable=False),
        sa.Column("procedure_id", sa.String(256), nullable=False),
        sa.Column("rule_id", sa.String(64), nullable=False),
        sa.Column("bucket", sa.String(16), nullable=False),
        sa.Column("source", sa.String(16), nullable=False, server_default="auto"),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_by", sa.String(256), nullable=True),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.workspace"], name="fk_rule_buckets_workspace"),
        sa.PrimaryKeyConstraint("workspace_id", "procedure_id", "rule_id"),
    )

    op.create_table(
        "fix_handoffs",
        sa.Column("id", sa.String(36), nullable=False),
        sa.Column("workspace_id", sa.String(128), nullable=False),
        sa.Column("item_key", sa.String(64), nullable=False),
        sa.Column("verdict_id", sa.String(36), nullable=False),
        sa.Column("agent_id", sa.String(256), nullable=True),
        sa.Column("raw_prompt_hash", sa.String(16), nullable=True),
        sa.Column("status", sa.String(16), nullable=False, server_default="generating"),
        sa.Column("find_text", sa.Text(), nullable=True),
        sa.Column("replace_text", sa.Text(), nullable=True),
        sa.Column("unified_diff", sa.Text(), nullable=True),
        sa.Column("rationale", sa.Text(), nullable=True),
        sa.Column("coding_agent_prompt", sa.Text(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("model", sa.String(256), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.workspace"], name="fk_fix_handoffs_workspace"),
        sa.ForeignKeyConstraint(["verdict_id"], ["verdicts.id"], name="fk_fix_handoffs_verdict"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_fix_handoffs_ws_item", "fix_handoffs", ["workspace_id", "item_key"])


def downgrade() -> None:
    op.drop_index("ix_fix_handoffs_ws_item", table_name="fix_handoffs")
    op.drop_table("fix_handoffs")
    op.drop_table("rule_buckets")
    op.drop_index("ix_agent_prompt_versions_ws_agent", table_name="agent_prompt_versions")
    op.drop_table("agent_prompt_versions")
    op.drop_table("agent_prompt_state")

    with op.batch_alter_table("capture_settings") as batch:
        batch.drop_column("write_scope_detected")

    with op.batch_alter_table("workspaces") as batch:
        batch.drop_column("prompt_source")
        batch.drop_column("ui_mode")

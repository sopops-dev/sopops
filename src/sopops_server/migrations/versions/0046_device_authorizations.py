"""Device sign-in (`device_authorizations`): an agent asks for a token, and a person signed in approves it by a short
code (`sopops_server.device`, RFC 8628).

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
    op.create_table(
        "device_authorizations",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("device_code_hash", sa.String(64), nullable=False),
        sa.Column("user_code", sa.String(16), nullable=False),
        sa.Column("client_name", sa.String(64), nullable=False),
        sa.Column("client_key", sa.String(64), nullable=True),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("interval", sa.Integer(), nullable=False),
        sa.Column("workspace", sa.String(128), nullable=True),
        sa.Column("approved_by", sa.String(36), nullable=True),
        sa.Column("token_id", sa.String(36), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_polled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("device_code_hash"),
    )
    op.create_index("ix_device_authorizations_user_code", "device_authorizations", ["user_code"])
    op.create_index("ix_device_authorizations_client", "device_authorizations", ["client_key", "created_at"])


def downgrade() -> None:
    op.drop_index("ix_device_authorizations_client", table_name="device_authorizations")
    op.drop_index("ix_device_authorizations_user_code", table_name="device_authorizations")
    op.drop_table("device_authorizations")

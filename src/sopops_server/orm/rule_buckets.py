"""Active vs. Shadow visibility per rule (`rule_buckets`)."""

from __future__ import annotations

from datetime import datetime

from sqlmodel import Column, DateTime, Field, ForeignKeyConstraint, SQLModel


class RuleBucket(SQLModel, table=True):
    """Controls whether a rule surfaces in the Active Inbox (`active`) or stays quietly tracked (`shadow`)."""

    __tablename__ = "rule_buckets"
    __table_args__ = (
        ForeignKeyConstraint(["workspace_id"], ["workspaces.workspace"], name="fk_rule_buckets_workspace"),
    )

    workspace_id: str = Field(primary_key=True, max_length=128)
    procedure_id: str = Field(primary_key=True, max_length=256)
    rule_id: str = Field(primary_key=True, max_length=64)
    bucket: str = Field(max_length=16)
    source: str = Field(default="auto", max_length=16)
    updated_at: datetime = Field(sa_column=Column(DateTime(timezone=True), nullable=False))
    updated_by: str | None = Field(default=None, max_length=256)

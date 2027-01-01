"""Raw-prompt fix handoffs (`fix_handoffs`) for confirmed Inbox bugs."""

from __future__ import annotations

from datetime import datetime

from sqlmodel import Column, DateTime, Field, ForeignKeyConstraint, Index, SQLModel, Text


class FixHandoff(SQLModel, table=True):
    """A suggested edit against the agent's live raw prompt/instructions plus a coding-agent prompt."""

    __tablename__ = "fix_handoffs"
    __table_args__ = (
        Index("ix_fix_handoffs_ws_item", "workspace_id", "item_key"),
        ForeignKeyConstraint(["workspace_id"], ["workspaces.workspace"], name="fk_fix_handoffs_workspace"),
        ForeignKeyConstraint(["verdict_id"], ["verdicts.id"], name="fk_fix_handoffs_verdict"),
    )

    id: str = Field(primary_key=True, max_length=36)
    workspace_id: str = Field(max_length=128)
    item_key: str = Field(max_length=64)
    verdict_id: str = Field(max_length=36)
    agent_id: str | None = Field(default=None, max_length=256)
    raw_prompt_hash: str | None = Field(default=None, max_length=16)
    status: str = Field(default="generating", max_length=16)
    find_text: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    replace_text: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    unified_diff: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    rationale: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    coding_agent_prompt: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    error: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    model: str | None = Field(default=None, max_length=256)
    created_at: datetime = Field(sa_column=Column(DateTime(timezone=True), nullable=False))
    updated_at: datetime = Field(sa_column=Column(DateTime(timezone=True), nullable=False))

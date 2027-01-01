"""Implicit prompt version state (`agent_prompt_state`, `agent_prompt_versions`)."""

from __future__ import annotations

from datetime import datetime

from sqlmodel import Column, DateTime, Field, ForeignKeyConstraint, Index, SQLModel, UniqueConstraint


class AgentPromptState(SQLModel, table=True):
    """Live raw prompt state and implicit version per agent."""

    __tablename__ = "agent_prompt_state"
    __table_args__ = (
        ForeignKeyConstraint(["workspace_id"], ["workspaces.workspace"], name="fk_agent_prompt_state_workspace"),
    )

    workspace_id: str = Field(primary_key=True, max_length=128)
    agent_id: str = Field(primary_key=True, max_length=256)
    prompt_source: str = Field(max_length=32)
    raw_prompt_hash: str = Field(max_length=16)
    normalized_prompt_hash: str = Field(max_length=64)
    implicit_version: int = Field(default=1)
    release_number: int | None = Field(default=None)
    pending_normalized_hash: str | None = Field(default=None, max_length=64)
    pending_seen_count: int = Field(default=0)
    last_extracted_at: datetime | None = Field(default=None, sa_column=Column(DateTime(timezone=True), nullable=True))
    last_seen_at: datetime = Field(sa_column=Column(DateTime(timezone=True), nullable=False))


class AgentPromptVersion(SQLModel, table=True):
    """Append-only log of implicit prompt versions (`v1 -> v2`)."""

    __tablename__ = "agent_prompt_versions"
    __table_args__ = (
        UniqueConstraint("workspace_id", "agent_id", "version", name="uq_agent_prompt_versions_ver"),
        Index("ix_agent_prompt_versions_ws_agent", "workspace_id", "agent_id"),
        ForeignKeyConstraint(["workspace_id"], ["workspaces.workspace"], name="fk_agent_prompt_versions_workspace"),
    )

    id: str = Field(primary_key=True, max_length=36)
    workspace_id: str = Field(max_length=128)
    agent_id: str = Field(max_length=256)
    version: int
    prompt_source: str = Field(max_length=32)
    raw_prompt_hash: str = Field(max_length=16)
    normalized_prompt_hash: str = Field(max_length=64)
    release_number: int | None = Field(default=None)
    fidelity_score: float | None = Field(default=None)
    created_at: datetime = Field(sa_column=Column(DateTime(timezone=True), nullable=False))

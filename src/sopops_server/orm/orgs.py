"""The `orgs` table."""

from __future__ import annotations

from datetime import datetime

from sqlmodel import JSON, Boolean, Column, DateTime, Field, SQLModel, String, true


class Org(SQLModel, table=True):
    """A team: it owns workspaces, and people join it as members. `allowed_domains`: email domains (`example.com`)
    whose verified addresses may join as members without an invite. `platforms`: the team's primary call platform
    (`livekit`, `elevenlabs`, `vapi`, or `otel`), stored as a single-element list for compatibility; None until
    someone picks; `[]` when a legacy multi-platform selection was migrated to unset so existing work continues and
    an owner or admin picks one in Settings. `support_access`: whether this sopops's own support staff may open a
    support session on the org's workspace (on by default; an owner or admin turns it off, and then starting one is
    refused).

    `external_id`: the team this one mirrors at a login provider that owns the teams, as
    `<provider>:<their org id>`, so two providers can't collide. NULL for every team made here, and that is
    what keeps such a team safe: mirroring only ever touches rows that carry one."""

    __tablename__ = "orgs"

    id: str = Field(primary_key=True, max_length=36)
    name: str = Field(max_length=128)
    slug: str = Field(max_length=128, unique=True)
    allowed_domains: list[str] = Field(default_factory=list, sa_column=Column(JSON, nullable=False))
    platforms: list[str] | None = Field(default=None, sa_column=Column(JSON, nullable=True))
    external_id: str | None = Field(default=None, sa_column=Column(String(256), nullable=True, index=True, unique=True))
    support_access: bool = Field(default=True, sa_column=Column(Boolean(), nullable=False, server_default=true()))
    created_at: datetime = Field(sa_column=Column(DateTime(timezone=True), nullable=False))

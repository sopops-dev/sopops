"""The `insight_results` table."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlmodel import Column, DateTime, Field, SQLModel, UniqueConstraint

from .columns import JSONDoc


class InsightResult(SQLModel, table=True):
    """The last results computed for one Insights page of a workspace and one set of filters, shown while new ones are worked out."""

    __tablename__ = "insight_results"
    __table_args__ = (UniqueConstraint("workspace_id", "key", name="uq_insight_results_key"),)

    id: str = Field(primary_key=True, max_length=36)
    workspace_id: str = Field(max_length=128)
    key: str = Field(max_length=64, description="A hash of the page, the filters and the response's shape.")
    result: dict[str, Any] = Field(sa_column=Column(JSONDoc, nullable=False))
    computed_at: datetime = Field(sa_column=Column(DateTime(timezone=True), nullable=False))
    refreshing_since: datetime | None = Field(default=None, sa_column=Column(DateTime(timezone=True), nullable=True))

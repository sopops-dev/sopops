"""Workspace-level corrections, their pattern memberships, and recorded fixes."""

from datetime import datetime

from sqlmodel import Column, DateTime, Field, SQLModel, Text

from .columns import JSONDoc


class ReviewCard(SQLModel, table=True):
    __tablename__ = "review_cards"
    id: str = Field(primary_key=True, max_length=36)
    workspace_id: str = Field(index=True, max_length=128)
    title: str = Field(max_length=256)
    anchor: dict[str, str] = Field(sa_column=Column(JSONDoc, nullable=False))
    conditions: str = Field(sa_column=Column(Text, nullable=False))


class CardMember(SQLModel, table=True):
    __tablename__ = "review_card_members"
    pattern_id: str = Field(primary_key=True, foreign_key="patterns.id", ondelete="CASCADE", max_length=36)
    card_id: str = Field(index=True, foreign_key="review_cards.id", max_length=36)
    fingerprint: str = Field(max_length=64)


class CardFix(SQLModel, table=True):
    __tablename__ = "review_card_fixes"
    id: str = Field(primary_key=True, max_length=36)
    card_id: str = Field(index=True, foreign_key="review_cards.id", max_length=36)
    sources: list[dict[str, str]] = Field(sa_column=Column(JSONDoc, nullable=False))
    reviewer: str | None = Field(default=None, max_length=256)
    note: str = Field(sa_column=Column(Text, nullable=False))
    observed_through: datetime = Field(sa_column=Column(DateTime(timezone=True), nullable=False))
    at: datetime = Field(sa_column=Column(DateTime(timezone=True), nullable=False))

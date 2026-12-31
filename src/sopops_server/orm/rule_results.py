"""The `rule_results` table."""

from __future__ import annotations

from typing import Any

from sqlmodel import (
    Column,
    Field,
    ForeignKeyConstraint,
    Index,
    SQLModel,
    Text,
    UniqueConstraint,
)

from .columns import JSONDoc


class RuleResult(SQLModel, table=True):
    """One session x one rule (step, OR option, never or warning sign) of a checked procedure."""

    __tablename__ = "rule_results"
    __table_args__ = (
        UniqueConstraint("session_id", "procedure_id", "rule_id", name="uq_rule_results_session_rule"),
        Index("ix_rule_results_procedure_rule", "workspace_id", "procedure_id", "rule_id", "session_id"),
        # Every column the per-rule counts read, so they don't read the table (its texts and evidence make it large).
        Index("ix_rule_results_wording", "workspace_id", "procedure_id", "rule_id", "kind", "index", "rule_text_hash", "option", "option_of",
              postgresql_include=["session_id", "status", "id"]),
        ForeignKeyConstraint(["session_id"], ["sessions.id"], name="fk_rule_results_session", ondelete="CASCADE"),
    )

    id: str = Field(primary_key=True, max_length=36)
    workspace_id: str = Field(max_length=128)
    session_id: str = Field(max_length=36)
    procedure_id: str = Field(max_length=256)
    rule_id: str = Field(max_length=64, description="sop's stable rule id (lock.json, `sop export`).")
    kind: str = Field(max_length=16)  # step | option | never | warning
    index: int = Field(description="1-based position within its kind; an option has its step's.")
    option: int | None = Field(default=None, description="An option: its 1-based place among its step's OR options.")
    option_of: str | None = Field(default=None, max_length=64, description="An option: its step's rule id.")
    rule_text: str = Field(sa_column=Column(Text, nullable=False))
    rule_text_hash: str = Field(max_length=64)
    grade_breach: bool | None = None
    required: bool | None = None
    status: str = Field(max_length=16)  # step: done|out_of_order|skipped|not_reached|not_applicable; never: violated|ok; warning: present|unheeded|absent
    evidence: list[dict[str, Any]] = Field(sa_column=Column(JSONDoc, nullable=False))  # [{turn, quote, source}]
    reason: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    # the decision before any review (`sopops_server.ai.decide`): the probability that decided the rule, nearest its
    # threshold, and that threshold; the decided status; whether the reasoning model reviewed it. Null in review mode
    # (no decision) and on results checked before these were kept. Spot checks weigh close calls with them.
    decision_p: float | None = Field(default=None)
    decision_threshold: float | None = Field(default=None)
    decided_status: str | None = Field(default=None, max_length=16)
    reviewed: bool | None = Field(default=None)

"""Versioned grade and the rule judgments that limit it."""
from .base import BaseModel


class CapReason(BaseModel):
    procedure_id: str
    rule_id: str
    reason: str


class Grade(BaseModel):
    version: int = 1
    score: float | None = None
    letter: str | None = None
    before_cap: float | None = None
    capped: bool = False
    cap_reasons: list[CapReason] = []
    ungraded_reason: str | None = None
    goal_points: int | None = None
    step_credit: float | None = None
    steps: int | None = None
    procedures: int | None = None
    all_goals: bool | None = None

"""The last Insights overview per workspace and set of filters: shown at once, while a new one is worked out behind it.

A window of a busy workspace takes seconds to add up. `overview` answers with the saved result when there is one, and says
whether a newer one is on its way (`refreshing`); the caller then runs `refresh`. One refresh runs at a time per result,
in any process: it claims the row first. A claim lapses after LEASE, so a refresh that failed or whose process stopped
is tried again, though not on every request."""

from __future__ import annotations

import hashlib
import json
import logging
import uuid
from datetime import datetime, timedelta, timezone
from functools import cache
from typing import TYPE_CHECKING, Any

from sqlalchemy.dialects import postgresql, sqlite
from sqlmodel import Session, delete, or_, select, update

from .insights import Filters
from .orm import InsightResult
from .schemas import OverviewResponse

if TYPE_CHECKING:
    from .store import Store

log = logging.getLogger("sopops.insights")

FRESH = timedelta(seconds=10)  # a result this new is shown as it is: longer than a page waits between looks (3 s)
LEASE = timedelta(minutes=3)
KEEP = timedelta(days=7)  # older results are neither shown nor kept


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _utc(at: datetime) -> datetime:
    return at.astimezone(timezone.utc) if at.tzinfo else at.replace(tzinfo=timezone.utc)  # SQLite drops the zone


@cache
def _shape() -> str:
    return json.dumps(OverviewResponse.model_json_schema(), sort_keys=True)


def key(f: Filters, start: bool, end: bool) -> str:
    """The same view asked for again has the same key: a window ending now by its length, a given `start` or `end` as it
    is. The response's shape is part of it, so a release that changes the shape starts over."""
    window = [f.start.isoformat() if start else (f.end - f.start).total_seconds(), f.end.isoformat() if end else None]
    return hashlib.sha256(json.dumps([window, f.agent, f.procedure, f.releases, f.channel, f.test, _shape()]).encode()).hexdigest()


def overview(store: Store, f: Filters, k: str) -> tuple[dict[str, Any], bool]:
    """(the overview, whether the caller must now run `refresh`). Computes and saves it when nothing is saved."""
    I, now = InsightResult, _now()
    with Session(store.engine) as db:
        row = db.exec(select(I).where(I.workspace_id == f.workspace, I.key == k, I.computed_at > now - KEEP)).first()
        if row is None:
            return refresh(store, f, k), False
        out, at = row.result, _utc(row.computed_at)
        claimed = False
        if now - at > FRESH:
            free = or_(I.refreshing_since.is_(None), I.refreshing_since < now - LEASE)
            claimed = db.exec(update(I).where(I.id == row.id, I.computed_at == row.computed_at, free).values(refreshing_since=now),
                              execution_options={"synchronize_session": False}).rowcount == 1
            db.commit()
    return {**out, "computed_at": at, "refreshing": now - at > FRESH}, claimed


def refresh(store: Store, f: Filters, k: str) -> dict[str, Any]:
    out = OverviewResponse.model_validate(store.insights.overview(f)).model_dump(mode="json")
    now = _now()
    try:
        _save(store, f.workspace, k, out, now)
    except Exception:  # the numbers are still good to show
        log.exception("couldn't save the Insights overview of %s", f.workspace)
    return {**out, "computed_at": now, "refreshing": False}


def refresh_behind(store: Store, f: Filters, k: str) -> None:
    """`refresh` after the response is sent. On a failure the claim stands, so the next try waits for LEASE."""
    try:
        refresh(store, f, k)
    except Exception:
        log.exception("couldn't refresh the Insights overview of %s", f.workspace)


def _save(store: Store, ws: str, k: str, out: dict[str, Any], now: datetime) -> None:
    I = InsightResult
    dialect = postgresql if store.engine.dialect.name == "postgresql" else sqlite
    new = {"result": out, "computed_at": now, "refreshing_since": None}
    with Session(store.engine) as db:
        db.execute(dialect.insert(I.__table__).values(id=str(uuid.uuid4()), workspace_id=ws, key=k, **new)
                   .on_conflict_do_update(index_elements=["workspace_id", "key"], set_=new))
        db.exec(delete(I).where(I.workspace_id == ws, I.computed_at < now - KEEP))
        db.commit()

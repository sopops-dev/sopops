"""Migrate orgs.platforms from multi-select to a single primary call platform.

Each non-null row in `orgs.platforms` is normalized:
- a single native platform (`livekit`, `elevenlabs`, `vapi`) or `otel` stays `[val]`;
- only `["other"]` becomes `["otel"]`;
- multiple selections (including mixes of native and `other`) or empty lists become `[]` (legacy unset, so existing
  work continues uninterrupted while an owner or admin picks a primary in Settings);
- `NULL` stays `NULL` (never selected yet).

Revision ID: 0055
Revises: 0054
Create Date: 2026-12-31
"""

import json
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0055"
down_revision: Union[str, None] = "0054"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

VALID = frozenset({"livekit", "elevenlabs", "vapi", "otel"})

orgs = sa.table("orgs", sa.column("id", sa.String), sa.column("platforms", sa.JSON))


def _parse(raw: object) -> list[str]:
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return []
    if not isinstance(raw, list):
        return []
    out: list[str] = []
    for item in raw:
        if isinstance(item, str):
            val = item.strip().lower()
            if val and val not in out:
                out.append(val)
    return out


def _migrate_value(raw: object) -> list[str]:
    vals = _parse(raw)
    if len(vals) == 1:
        only = vals[0]
        if only == "other":
            return ["otel"]
        if only in VALID:
            return [only]
    return []


def upgrade() -> None:
    db = op.get_bind()
    rows = db.execute(sa.select(orgs.c.id, orgs.c.platforms).where(orgs.c.platforms.is_not(None))).all()
    for org_id, raw in rows:
        if raw is None:
            continue
        migrated = _migrate_value(raw)
        if raw != migrated:
            db.execute(sa.update(orgs).where(orgs.c.id == org_id).values(platforms=migrated))


def downgrade() -> None:
    db = op.get_bind()
    rows = db.execute(sa.select(orgs.c.id, orgs.c.platforms).where(orgs.c.platforms.is_not(None))).all()
    for org_id, raw in rows:
        if raw is None:
            continue
        vals = _parse(raw)
        if vals == ["otel"]:
            db.execute(sa.update(orgs).where(orgs.c.id == org_id).values(platforms=["other"]))
        elif vals == []:
            db.execute(sa.update(orgs).where(orgs.c.id == org_id).values(platforms=sa.null()))

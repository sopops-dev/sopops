"""Dynamic variable normalization and implicit prompt versioning (`v1 -> v2`).

Live voice agents often inject per-call values (today's date, clock times, caller names, UUIDs, booking IDs) into
their system prompt. `normalize_dynamic_prompt` strips volatile values before hashing so normal per-call variables
never trigger spurious re-extraction, while real rule or instruction changes bump the implicit version cleanly.
"""

from __future__ import annotations

import hashlib
import logging
import re
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher
from typing import TYPE_CHECKING, Any

from sqlmodel import Session

from .. import configs
from ..errors import workspace_id
from ..onboarding.types import SourcePrompt
from ..orm import AgentPromptState, PromptText

if TYPE_CHECKING:
    from ..ai.lm import AI
    from ..jobs import Jobs
    from ..store import Store

log = logging.getLogger("sopops.prompt_sync")

MIN_REEXTRACT_INTERVAL = timedelta(minutes=15)
DEBOUNCE_SESSIONS = 2

_ISO_TS = re.compile(r"\b\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?)?\b")
_WEEKDAY_DATE = re.compile(
    r"\b(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday),?\s+"
    r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|"
    r"Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\s+\d{1,2}(?:st|nd|rd|th)?(?:,?\s+\d{4})?\b",
    re.IGNORECASE,
)
_MONTH_DATE = re.compile(
    r"\b(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|"
    r"Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\s+\d{1,2}(?:st|nd|rd|th)?,?\s+\d{4}\b",
    re.IGNORECASE,
)
_CLOCK_TIME = re.compile(r"\b(?:[01]?\d|2[0-3]):[0-5]\d(?::[0-5]\d)?(?:\s*(?:AM|PM|UTC|GMT|EST|EDT|CST|CDT|MST|MDT|PST|PDT))?\b", re.IGNORECASE)
_UUID = re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.IGNORECASE)
_HEX_TOKEN = re.compile(r"\b[0-9a-f]{16,}\b", re.IGNORECASE)
_EMAIL = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_PHONE = re.compile(r"(?<!\w)(?:\+?\d{1,3}[\s.-]?)?(?:\(\d{3}\)|\d{3})[\s.-]?\d{3}[\s.-]?\d{4}(?!\w)")
_CURRENCY = re.compile(r"\$\d[\d,]*(?:\.\d{1,2})?")
_LONG_NUM = re.compile(r"\b\d{6,}\b")
_DYNAMIC_KV = re.compile(
    r"(?im)^([ \t]*(?:current\s+(?:date|time|datetime)|today'?s\s+date|now|caller(?:\s+name|\s+phone|\s+id)?|"
    r"customer(?:\s+name|\s+id|\s+email)?|user(?:\s+name|\s+id)?|session\s+id|call\s+id|room\s+name|booking\s+id|order\s+id)\s*:\s*).+$"
)
_WS = re.compile(r"\s+")
_RULE_WORDS = re.compile(
    r"\b(?:never|must|always|required|forbid|forbidden|prohibit|prohibited|do\s+not|don't|cannot|can't|"
    r"transfer|escalate|verify|confirm|refuse|only|except|unless|before|after|\d+)\b",
    re.IGNORECASE,
)


def normalize_dynamic_prompt(text: str) -> str:
    """Strip volatile per-call values so dynamic variables do not look like prompt edits."""
    s = (text or "").replace("\r\n", "\n")
    s = _DYNAMIC_KV.sub(r"\1<DYNAMIC>", s)
    s = _ISO_TS.sub("<DATE>", s)
    s = _WEEKDAY_DATE.sub("<DATE>", s)
    s = _MONTH_DATE.sub("<DATE>", s)
    s = _CLOCK_TIME.sub("<TIME>", s)
    s = _UUID.sub("<ID>", s)
    s = _EMAIL.sub("<EMAIL>", s)
    s = _PHONE.sub("<PHONE>", s)
    s = _CURRENCY.sub("<AMOUNT>", s)
    s = _HEX_TOKEN.sub("<ID>", s)
    s = _LONG_NUM.sub("<ID>", s)
    return _WS.sub(" ", s).strip()


def normalized_hash(text: str) -> str:
    return hashlib.sha256(normalize_dynamic_prompt(text).encode()).hexdigest()


def is_dynamic_noise(prev_raw: str, new_raw: str) -> bool:
    """True when two prompts differ only by short non-rule value substitutions (e.g., injected names/context)."""
    a = normalize_dynamic_prompt(prev_raw)
    b = normalize_dynamic_prompt(new_raw)
    if a == b:
        return True
    toks_a, toks_b = a.split(), b.split()
    if not toks_a or not toks_b:
        return False
    matcher = SequenceMatcher(None, toks_a, toks_b, autojunk=False)
    if matcher.ratio() < 0.97:
        return False
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            continue
        old_span = " ".join(toks_a[i1:i2])
        new_span = " ".join(toks_b[j1:j2])
        if len(old_span) >= 80 or len(new_span) >= 80:
            return False
        if _RULE_WORDS.search(old_span) or _RULE_WORDS.search(new_span):
            return False
    return True


def _utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt


def on_otel_session_prompt(
    store: Store,
    workspace: str,
    agent_id: str,
    raw_prompt: str,
    *,
    platform: str = "livekit",
    tools: list[str] | None = None,
    ai: AI | None = None,
    debounce_sessions: int = DEBOUNCE_SESSIONS,
    min_interval: timedelta = MIN_REEXTRACT_INTERVAL,
) -> int | None:
    """Track a runtime system prompt captured on a closed OTel session.

    - First sight for `(workspace, agent_id)`: auto-structures immediately (v1) and auto-publishes an internal
      release so the first call gets graded right away.
    - Same normalized prompt or dynamic-variable noise: touches `last_seen_at` and returns the existing release.
    - Real prompt edit: debounces across `debounce_sessions` distinct sessions and respects `min_interval` before
      bumping to `v2` and auto-publishing a new internal release.
    """
    from ..onboarding.auto_structure import auto_structure_prompts

    prompt = (raw_prompt or "").strip()
    if not prompt:
        return None
    ws = workspace_id(workspace)
    agent = (agent_id or "default-agent").strip()[:256] or "default-agent"
    now = datetime.now(timezone.utc)
    norm = normalized_hash(prompt)
    raw_h = configs.prompt_hash(prompt)

    with Session(store.engine) as db:
        state = db.get(AgentPromptState, (ws, agent))
        prev_text: str | None = None
        if state is not None:
            pt = db.get(PromptText, (ws, state.raw_prompt_hash))
            prev_text = pt.text if pt is not None else None

    if state is None:
        store.set_prompt_source(ws, "otel_span")
        res = auto_structure_prompts(
            store,
            ws,
            [SourcePrompt(name=agent, platform=platform if platform in ("livekit", "elevenlabs", "vapi", "retell") else "livekit", platform_id=agent, prompt=prompt, tools=list(tools or []))],
            prompt_source="otel_span",
            ai=ai,
        )
        return res.release_number

    if norm == state.normalized_prompt_hash or (prev_text is not None and is_dynamic_noise(prev_text, prompt)):
        with Session(store.engine) as db, db.begin():
            row = db.get(AgentPromptState, (ws, agent))
            if row is not None:
                row.last_seen_at = now
                row.pending_normalized_hash = None
                row.pending_seen_count = 0
                db.add(row)
        return state.release_number

    # Real candidate change: debounce across sessions & enforce min_interval
    with Session(store.engine) as db, db.begin():
        row = db.get(AgentPromptState, (ws, agent))
        if row is None:
            return state.release_number
        if row.pending_normalized_hash == norm:
            row.pending_seen_count += 1
        else:
            row.pending_normalized_hash = norm
            row.pending_seen_count = 1
        row.last_seen_at = now
        seen_count = row.pending_seen_count
        last_ext = _utc(row.last_extracted_at)
        rel_num = row.release_number
        db.add(row)

    too_soon = last_ext is not None and (now - last_ext) < min_interval
    if seen_count < max(1, debounce_sessions) or too_soon:
        return rel_num

    res = auto_structure_prompts(
        store,
        ws,
        [SourcePrompt(name=agent, platform=platform if platform in ("livekit", "elevenlabs", "vapi", "retell") else "livekit", platform_id=agent, prompt=prompt, tools=list(tools or []))],
        prompt_source="otel_span",
        ai=ai,
    )
    return res.release_number


def _resolve_existing_agent_id(store: Store, ws: str, platform: str, platform_or_sop_id: str) -> str | None:
    """Find an existing sop agent id matching either the sop id or `(platform, platform_id)`."""
    try:
        agents = store.items(ws).get("agents") or []
    except Exception:
        return None
    target = platform_or_sop_id.strip()
    for a in agents:
        if a.get("id") == target:
            return a["id"]
    for a in agents:
        if a.get("platform") == platform and str(a.get("platform_id") or "").strip() == target:
            return a["id"]
    return None


def on_platform_prompt_read(
    store: Store,
    workspace: str,
    agent_id: str,
    platform: str,
    raw_prompt: str,
    *,
    agent_name: str | None = None,
    tools: list[str] | None = None,
    ai: AI | None = None,
    min_interval: timedelta = MIN_REEXTRACT_INTERVAL,
) -> int | None:
    """Track a canonical template prompt read via platform API polling (`elevenlabs`, `vapi`, `retell`).

    `agent_id` may be either the platform's agent/assistant ID or the sop agent ID. Unlike OTel runtime spans,
    canonical GET-agent templates need no multi-session debounce: a non-noise change triggers
    `auto_structure_prompts` immediately (rate-limited to once per `min_interval` per `(workspace, agent)`),
    bumping `implicit_version` (`v1 -> v2`) and auto-publishing an internal release without pushing back to the platform.
    """
    from ..onboarding.auto_structure import auto_structure_prompts

    prompt = (raw_prompt or "").strip()
    if not prompt:
        return None
    ws = workspace_id(workspace)
    raw_id = (agent_id or "default-agent").strip()[:256] or "default-agent"
    plat = platform if platform in ("elevenlabs", "vapi", "retell", "livekit") else "livekit"
    existing_sop_id = _resolve_existing_agent_id(store, ws, plat, raw_id)
    state_key = existing_sop_id or raw_id
    prompt_source = f"api_key_{plat}" if plat in ("elevenlabs", "vapi", "retell") else "sop_studio"
    now = datetime.now(timezone.utc)
    norm = normalized_hash(prompt)

    with Session(store.engine) as db:
        state = db.get(AgentPromptState, (ws, state_key))
        prev_text: str | None = None
        if state is not None:
            pt = db.get(PromptText, (ws, state.raw_prompt_hash))
            prev_text = pt.text if pt is not None else None

    if state is not None:
        if norm == state.normalized_prompt_hash or (prev_text is not None and is_dynamic_noise(prev_text, prompt)):
            with Session(store.engine) as db, db.begin():
                row = db.get(AgentPromptState, (ws, state_key))
                if row is not None:
                    row.last_seen_at = now
                    db.add(row)
            return state.release_number
        last_ext = _utc(state.last_extracted_at)
        if last_ext is not None and (now - last_ext) < min_interval:
            return state.release_number

    res = auto_structure_prompts(
        store,
        ws,
        [SourcePrompt(name=(existing_sop_id or agent_name or raw_id).strip(), platform=plat, platform_id=raw_id, prompt=prompt, tools=list(tools or []))],
        prompt_source=prompt_source,
        ai=ai,
    )
    return res.release_number

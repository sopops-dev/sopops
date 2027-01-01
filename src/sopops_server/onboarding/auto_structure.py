"""Silent auto-structuring of raw prompts/instructions into canonical `sop` files with 100% sentence overlap.

Runs in the background (or directly on 1-screen Connect) without requiring manual block authoring or prompt hosting:
1. Stores each agent's raw prompt in `prompt_texts`.
2. Splits and structures into canonical `instructions/*.md`, `procedures/*.yaml`, `agents/*.yaml`, and `sop.yaml`.
   Uses `pipeline.extract` when an AI model is available, or a deterministic fallback parser when no model is configured.
3. Enforces 100% sentence overlap: any sentence dropped during extraction is preserved verbatim in an instruction block
   attached to the agent, then recompiled and verified with `sop.compare`.
4. Merges into existing workspace files and auto-publishes an internal release (`store.release`) — NEVER calling
   `push_on_release`, so customer agents on Vapi/ElevenLabs/Retell are never mutated in `qa` mode.
5. Initializes `rule_buckets` (Active vs. Shadow), preserving any user overrides across implicit `v1 -> v2` re-extractions.
6. Records `AgentPromptState` and `AgentPromptVersion`.
"""

from __future__ import annotations

import logging
import re
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from sqlalchemy.dialects import postgresql, sqlite
from sqlmodel import Session, select

from .. import configs, forms
from ..capture.prompt_sync import normalized_hash
from ..errors import workspace_id
from ..orm import AgentPromptState, AgentPromptVersion, PromptText, RuleBucket
from ..sop import Files, Invalid
from . import fidelity, pipeline
from . import text as tx
from .types import (
    Proposal,
    ProposedAgent,
    ProposedInstruction,
    ProposedProcedure,
    ProposedSettings,
    ProposedStep,
    SourcePrompt,
)

if TYPE_CHECKING:
    from ..ai.lm import AI
    from ..store import Store

log = logging.getLogger("sopops.auto_structure")

_SOFT_TONE = re.compile(
    r"\b(?:tone|friendly|warm|polite|concise|brief|conversational|persona|greet(?:ing)?|goodbye|farewell|"
    r"sign[\s-]?off|closing\s+phrase|exclamation|empathy|empathetic|enthusiastic)\b",
    re.IGNORECASE,
)
_NEVER_LINE = re.compile(r"^\s*(?:[-*•]\s*)?(?:never|do\s+not|don't|must\s+not)\b", re.IGNORECASE)
_STEP_LINE = re.compile(r"^\s*(?:\d+[.)]|[-*•])\s+(.+)$")


@dataclass
class AutoStructureResult:
    workspace: str
    agents: list[str]
    release_number: int
    implicit_versions: dict[str, int]
    fidelity_scores: dict[str, float]
    active_rules: int
    shadow_rules: int


def auto_structure_prompts(
    store: Store,
    workspace: str,
    sources: list[SourcePrompt],
    prompt_source: str,
    *,
    ai: AI | None = None,
    author: str = "sopops",
) -> AutoStructureResult:
    """Compile raw prompts/instructions into canonical `sop` files and auto-publish an internal release."""
    ws = workspace_id(workspace)
    if not sources:
        raise ValueError("at least one source prompt is required")

    now = datetime.now(timezone.utc)
    # 1. Persist raw prompts in prompt_texts
    raw_hashes: dict[str, str] = {}
    with Session(store.engine) as db, db.begin():
        store.sessions._ensure_workspace(db, ws)
        dialect = postgresql if store.sessions.postgres else sqlite
        for src in sources:
            h = configs.prompt_hash(src.prompt)
            raw_hashes[src.name] = h
            db.execute(
                dialect.insert(PromptText.__table__)
                .values(workspace_id=ws, hash=h, text=src.prompt, created_at=now)
                .on_conflict_do_nothing()
            )

    # 2. Extract proposal (LLM when available, deterministic fallback otherwise)
    resolved_ai = ai
    if resolved_ai is None:
        try:
            resolved_ai = store.ai_keys.ai(ws)
        except Exception:
            resolved_ai = None

    proposal: Proposal | None = None
    if resolved_ai is not None and getattr(resolved_ai, "reasoning", None):
        try:
            proposal = pipeline.extract(sources, resolved_ai, store.sop)
        except Exception as e:
            log.warning("auto_structure: LLM extraction failed for %s (%s); using deterministic fallback", ws, e)
            proposal = None

    if proposal is None:
        proposal = _fallback_proposal(sources)

    # 3. Enforce 100% sentence overlap / fidelity guard
    proposal = _enforce_full_overlap(proposal, store.sop)
    files, issues = fidelity.files_of(proposal, store.sop.export)
    if any(i.severity == "error" for i in issues) or not store.sop.compile(files).valid:
        proposal = _enforce_full_overlap(_fallback_proposal(sources), store.sop)
        files, _ = fidelity.files_of(proposal, store.sop.export)

    # 4. Merge cleanly with any existing workspace files (never wipe other agents/blocks)
    existing_head = {r["path"]: r["content"] for r in store.head(ws, content=True)}
    merged = _merge_workspace_files(existing_head, files, store.sop)

    # 5. Write canonical sop files and auto-publish internal release (NEVER pushes to external platforms)
    store.edit(ws, merged, author=author, note=f"Auto-structured from {prompt_source}")
    rel, _ = store.release(ws, author=author, note=f"Auto-published ({prompt_source})")
    release_number: int = rel["number"]

    # 6. Initialize / preserve rule_buckets from exported rules in this release
    active_count, shadow_count = _sync_rule_buckets(store, ws, merged, now)

    # 7. Record AgentPromptState + AgentPromptVersion
    fidelity_map = {f.agent: float(f.score) for f in proposal.fidelity}
    versions: dict[str, int] = {}
    agent_ids: list[str] = []
    src_by_agent = {a.id: s for a, s in zip(proposal.agents, sources)}

    with Session(store.engine) as db, db.begin():
        for a in proposal.agents:
            src = src_by_agent.get(a.id)
            if src is None:
                continue
            agent_ids.append(a.id)
            raw_h = configs.prompt_hash(src.prompt)
            norm_h = normalized_hash(src.prompt)
            f_score = fidelity_map.get(a.id, 1.0)
            state = db.get(AgentPromptState, (ws, a.id))
            if state is None:
                ver = 1
                state = AgentPromptState(
                    workspace_id=ws,
                    agent_id=a.id,
                    prompt_source=prompt_source,
                    raw_prompt_hash=raw_h,
                    normalized_prompt_hash=norm_h,
                    implicit_version=ver,
                    release_number=release_number,
                    pending_normalized_hash=None,
                    pending_seen_count=0,
                    last_extracted_at=now,
                    last_seen_at=now,
                )
            else:
                ver = state.implicit_version + 1
                state.prompt_source = prompt_source
                state.raw_prompt_hash = raw_h
                state.normalized_prompt_hash = norm_h
                state.implicit_version = ver
                state.release_number = release_number
                state.pending_normalized_hash = None
                state.pending_seen_count = 0
                state.last_extracted_at = now
                state.last_seen_at = now
            db.add(state)
            db.add(
                AgentPromptVersion(
                    id=str(uuid.uuid4()),
                    workspace_id=ws,
                    agent_id=a.id,
                    version=ver,
                    prompt_source=prompt_source,
                    raw_prompt_hash=raw_h,
                    normalized_prompt_hash=norm_h,
                    release_number=release_number,
                    fidelity_score=f_score,
                    created_at=now,
                )
            )
            versions[a.id] = ver

    return AutoStructureResult(
        workspace=ws,
        agents=agent_ids,
        release_number=release_number,
        implicit_versions=versions,
        fidelity_scores=fidelity_map,
        active_rules=active_count,
        shadow_rules=shadow_count,
    )


def _fallback_proposal(sources: list[SourcePrompt]) -> Proposal:
    """Deterministic valid `sop` proposal when no LLM key is configured or extraction fails.

    Preserves the full raw prompt verbatim in agent context/instructions (100% overlap) and extracts explicit
    bullet/numbered/never rules into a starter procedure so sessions can be checked immediately.
    """
    ids = pipeline.agent_ids(sources)
    taken: set[str] = set()
    instructions: list[ProposedInstruction] = []
    procedures: list[ProposedProcedure] = []
    agents: list[ProposedAgent] = []
    originals: dict[str, str] = {}

    for agent_id, src in zip(ids, sources):
        originals[agent_id] = src.prompt
        steps: list[ProposedStep] = []
        nevers: list[ProposedStep] = []
        seen_steps: set[str] = set()
        seen_nevers: set[str] = set()

        for line in (src.prompt or "").splitlines():
            clean = line.strip()
            if not clean or clean.startswith("#"):
                continue
            if _NEVER_LINE.match(clean):
                text = re.sub(r"^\s*[-*•]\s*", "", clean).strip()
                key = text.casefold()
                if text and key not in seen_nevers and len(nevers) < 8:
                    seen_nevers.add(key)
                    nevers.append(ProposedStep(text=text))
                continue
            m = _STEP_LINE.match(clean)
            if m:
                text = m.group(1).strip()
                key = text.casefold()
                if text and key not in seen_steps and len(steps) < 8:
                    seen_steps.add(key)
                    tool = next((t for t in src.tools if t and t in text), None)
                    steps.append(ProposedStep(text=text, tool=tool, required=bool(tool)))

        blocks: list[str] = []
        if steps or nevers:
            if not steps:
                steps.append(ProposedStep(text="Follow the agent's stated rules throughout the call"))
            pid = tx.unique(f"{agent_id}-core-rules", taken)
            procedures.append(
                ProposedProcedure(
                    id=pid,
                    name=f"{src.name} core rules",
                    goal="Handle the caller's request while following every stated policy and tool requirement.",
                    when="On every call handled by this agent.",
                    steps=steps,
                    never=nevers,
                    used_by=[agent_id],
                )
            )
            blocks.append(pid)

        platform = src.platform if src.platform in ("livekit", "elevenlabs", "vapi", "retell") else "livekit"
        agents.append(
            ProposedAgent(
                id=agent_id,
                name=src.name,
                platform=platform,
                platform_id=(src.platform_id or agent_id).strip(),
                context=(src.prompt or "").strip(),
                blocks=blocks,
                variables={},
                tools=list(src.tools),
            )
        )

    return Proposal(
        settings=ProposedSettings(),
        instructions=instructions,
        procedures=procedures,
        groups=[],
        agents=agents,
        originals=originals,
    )


def _enforce_full_overlap(proposal: Proposal, sop: Any) -> Proposal:
    """Ensure 0 sentences from any agent's original prompt are dropped silently."""
    checked = fidelity.check(proposal, sop)
    taken = {i.id for i in checked.instructions} | {p.id for p in checked.procedures} | {g.id for g in checked.groups}
    changed = False

    for report in checked.fidelity:
        missing = [s.strip() for s in report.missing if s and s.strip()]
        if not missing:
            continue
        agent = next((a for a in checked.agents if a.id == report.agent), None)
        if agent is None:
            continue
        preserved_id = tx.unique(f"{agent.id}-preserved", taken)
        preserved_text = "\n\n".join(dict.fromkeys(missing))
        checked.instructions.append(
            ProposedInstruction(
                id=preserved_id,
                title=f"{agent.name} preserved details",
                text=preserved_text,
                used_by=[agent.id],
            )
        )
        agent.blocks = [*agent.blocks, preserved_id]
        changed = True

    return fidelity.check(checked, sop) if changed else checked


def _merge_workspace_files(existing: Files, incoming: Files, sop: Any) -> Files:
    """Merge incoming auto-structured files into existing workspace head without clobbering unrelated agents/groups."""
    if not existing or forms.CONFIG not in existing:
        return dict(incoming)
    merged = dict(existing)
    for path, content in incoming.items():
        if path == forms.CONFIG:
            continue
        merged[path] = content
    # Merge sop.yaml (variables + groups)
    try:
        old_exp = sop.export(existing)
        new_exp = sop.export(incoming)
        old_cfg = old_exp.get("config") or {}
        new_cfg = new_exp.get("config") or {}
        cfg = {
            "variables": {**(old_cfg.get("variables") or {}), **(new_cfg.get("variables") or {})},
            "procedures_heading": old_cfg.get("sops_heading") or new_cfg.get("sops_heading") or forms.DEFAULT_HEADING,
            "groups": {**(old_cfg.get("groups") or {}), **(new_cfg.get("groups") or {})},
        }
        merged[forms.CONFIG] = forms.write("config", "config", cfg, None, sop.export)[1]
    except Invalid:
        merged[forms.CONFIG] = incoming[forms.CONFIG]
    return merged


def _default_bucket(kind: str, text: str, required: bool) -> str:
    if kind == "never" or required:
        return "active"
    if kind == "warning":
        return "shadow"
    if _SOFT_TONE.search(text or ""):
        return "shadow"
    return "active"


def _sync_rule_buckets(store: Store, ws: str, files: Files, now: datetime) -> tuple[int, int]:
    """Initialize Active/Shadow rule buckets for exported rules while preserving user-chosen overrides."""
    exported = store.sop.export(files)
    active_count = 0
    shadow_count = 0

    with Session(store.engine) as db, db.begin():
        existing_rows = db.exec(select(RuleBucket).where(RuleBucket.workspace_id == ws)).all()
        existing_by_key = {(r.procedure_id, r.rule_id): r for r in existing_rows}

        for proc in exported.get("sops", []):
            pid = proc["id"]
            for rule in proc.get("rules", []):
                rid = rule["id"]
                kind = rule.get("kind", "step")
                text = rule.get("text", "")
                required = bool(rule.get("required", False))
                cur = existing_by_key.get((pid, rid))
                if cur is not None and cur.source == "user":
                    bucket = cur.bucket
                else:
                    bucket = _default_bucket(kind, text, required)
                    if cur is None:
                        db.add(
                            RuleBucket(
                                workspace_id=ws,
                                procedure_id=pid,
                                rule_id=rid,
                                bucket=bucket,
                                source="auto",
                                updated_at=now,
                            )
                        )
                    else:
                        cur.bucket = bucket
                        cur.updated_at = now
                        db.add(cur)
                if bucket == "active":
                    active_count += 1
                else:
                    shadow_count += 1

    return active_count, shadow_count

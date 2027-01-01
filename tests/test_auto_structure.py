"""PR 2 tests: silent auto-structuring, 100% sentence overlap guard, dynamic variable normalization,
implicit prompt versioning (v1 -> v2), OTel system prompt capture, and 1-screen connect endpoints."""

from datetime import datetime, timedelta, timezone

import pytest
from conftest import SOP_BIN, fresh_db_url
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from sopops_server import Sop, Store, create_app
from sopops_server.capture import otel, prompt_sync
from sopops_server.onboarding import auto_structure
from sopops_server.onboarding.types import (
    Proposal,
    ProposedAgent,
    ProposedProcedure,
    ProposedSettings,
    ProposedStep,
    SourcePrompt,
)
from sopops_server.orm import AgentPromptState, AgentPromptVersion, PromptText, PushResult, RuleBucket


SAMPLE_PROMPT = """You are the phone host for Harbor Lane Bistro.
Keep your tone warm, friendly, and concise.

## Rules
1. Always call lookup_allergens before confirming any dish for a caller with allergies.
2. Confirm party size, date, and time before booking a table.
- Never promise a refund directly; always transfer billing disputes to the manager.
"""


def test_dynamic_variable_normalization_ignores_per_call_noise_and_catches_rule_edits():
    p1 = (
        "You are the phone host.\n"
        "Current time: 2026-12-30T14:22:00Z\n"
        "Caller: Alice Smith\n"
        "Call ID: 550e8400-e29b-41d4-a716-446655440000\n"
        "Phone: (415) 555-0192 | Email: alice@example.com | Balance: $42.50\n"
        "Never confirm a dish without calling lookup_allergens."
    )
    p2 = (
        "You are the phone host.\n"
        "Current time: 2027-01-01T09:05:11Z\n"
        "Caller: Bob Jones\n"
        "Call ID: 123e4567-e89b-12d3-a456-426614174000\n"
        "Phone: 212-555-0144 | Email: bob@company.io | Balance: $128.00\n"
        "Never confirm a dish without calling lookup_allergens."
    )
    assert prompt_sync.normalized_hash(p1) == prompt_sync.normalized_hash(p2)
    assert prompt_sync.is_dynamic_noise(p1, p2)

    # Real rule edit must NOT be dismissed as dynamic noise
    p_rule_edit = p1.replace(
        "Never confirm a dish without calling lookup_allergens.",
        "Always verify allergies and confirm twice before calling lookup_allergens.",
    )
    assert prompt_sync.normalized_hash(p1) != prompt_sync.normalized_hash(p_rule_edit)
    assert not prompt_sync.is_dynamic_noise(p1, p_rule_edit)


def test_100_percent_sentence_overlap_guard_preserves_missing_sentences(tmp_path):
    sop = Sop(SOP_BIN)
    original = (
        "You are the phone host for Harbor Lane Bistro. "
        "Parents often call on behalf of children with severe nut allergies. "
        "Never say an item is completely safe without checking lookup_allergens."
    )
    # Simulate a lossy extraction that dropped the middle sentence
    lossy = Proposal(
        settings=ProposedSettings(),
        instructions=[],
        procedures=[
            ProposedProcedure(
                id="allergen-check",
                name="Allergen check",
                goal="Verify allergens before confirming dishes.",
                when="Caller mentions an allergy.",
                steps=[ProposedStep(text="Check lookup_allergens", tool="lookup_allergens", required=True)],
                never=[ProposedStep(text="Never say an item is completely safe without checking lookup_allergens.")],
                used_by=["harbor-lane"],
            )
        ],
        groups=[],
        agents=[
            ProposedAgent(
                id="harbor-lane",
                name="Harbor Lane",
                platform="livekit",
                platform_id="harbor-lane",
                context="You are the phone host for Harbor Lane Bistro.",
                blocks=["allergen-check"],
                variables={},
            )
        ],
        originals={"harbor-lane": original},
    )

    repaired = auto_structure._enforce_full_overlap(lossy, sop)
    assert repaired.fidelity
    report = repaired.fidelity[0]
    assert report.missing == []
    assert any(i.id.startswith("harbor-lane-preserved") for i in repaired.instructions)
    assert any("Parents often call on behalf of children" in i.text for i in repaired.instructions)


def test_auto_structure_publishes_internally_without_push_and_preserves_user_buckets(tmp_path):
    store = Store(fresh_db_url(tmp_path), Sop(SOP_BIN))
    src = SourcePrompt(
        name="harbor-lane",
        platform="elevenlabs",
        platform_id="agent_123",
        prompt=SAMPLE_PROMPT,
        tools=["lookup_allergens"],
    )
    res1 = auto_structure.auto_structure_prompts(store, "harbor", [src], prompt_source="api_key_elevenlabs")
    assert res1.release_number == 1
    assert res1.implicit_versions["harbor-lane"] == 1
    assert res1.active_rules >= 2

    with Session(store.engine) as db:
        # Never calls platform push_on_release
        assert db.exec(select(PushResult)).all() == []
        # Raw prompt persisted in prompt_texts
        assert len(db.exec(select(PromptText).where(PromptText.workspace_id == "harbor")).all()) == 1
        # Mark one rule explicitly as shadow by user and verify it survives v2 re-extraction
        buckets = db.exec(select(RuleBucket).where(RuleBucket.workspace_id == "harbor")).all()
        assert buckets
        chosen = buckets[0]
        chosen.bucket = "shadow"
        chosen.source = "user"
        db.add(chosen)
        chosen_key = (chosen.procedure_id, chosen.rule_id)
        db.commit()

    # Re-extract v2 with an added rule -> user's bucket choice must survive
    src2 = SourcePrompt(
        name="harbor-lane",
        platform="elevenlabs",
        platform_id="agent_123",
        prompt=SAMPLE_PROMPT + "\n- Never quote wait times over 60 minutes without checking with the host stand.\n",
        tools=["lookup_allergens"],
    )
    res2 = auto_structure.auto_structure_prompts(store, "harbor", [src2], prompt_source="api_key_elevenlabs")
    assert res2.release_number == 2
    assert res2.implicit_versions["harbor-lane"] == 2

    with Session(store.engine) as db:
        preserved = db.get(RuleBucket, ("harbor", chosen_key[0], chosen_key[1]))
        assert preserved is not None
        assert preserved.bucket == "shadow"
        assert preserved.source == "user"
        versions = db.exec(select(AgentPromptVersion).where(AgentPromptVersion.workspace_id == "harbor")).all()
        assert sorted(v.version for v in versions) == [1, 2]


def test_otel_system_message_extraction_and_debounced_implicit_versioning(tmp_path):
    store = Store(fresh_db_url(tmp_path), Sop(SOP_BIN))
    # Verify _input_messages captures role="system" when gen_ai.system_instructions is absent
    payload = {
        "resourceSpans": [
            {
                "resource": {"attributes": [{"key": "service.name", "value": {"stringValue": "juniper-grill"}}]},
                "scopeSpans": [
                    {
                        "scope": {"name": "livekit.agents"},
                        "spans": [
                            {
                                "traceId": "11111111111111111111111111111111",
                                "spanId": "2222222222222222",
                                "name": "llm_node",
                                "startTimeUnixNano": "1767225600000000000",
                                "endTimeUnixNano": "1767225602000000000",
                                "attributes": [
                                    {"key": "gen_ai.conversation.id", "value": {"stringValue": "call-otel-1"}},
                                    {
                                        "key": "gen_ai.input.messages",
                                        "value": {
                                            "stringValue": '[{"role":"system","content":"You are Juniper Grill host. Always call lookup_allergens before confirming dishes."},{"role":"user","content":"Is the ramen nut-free?"}]'
                                        },
                                    },
                                ],
                            }
                        ],
                    }
                ],
            }
        ]
    }
    updates = otel.trace_updates(payload)
    assert updates
    assert "lookup_allergens" in str((updates[0].opening.config or {}).get("prompt") or "")

    # First OTel prompt auto-structures immediately (v1)
    rel1 = prompt_sync.on_otel_session_prompt(
        store,
        "juniper",
        "juniper-grill",
        SAMPLE_PROMPT,
        min_interval=timedelta(0),
    )
    assert rel1 == 1

    # Dynamic variable change does NOT create v2
    rel_same = prompt_sync.on_otel_session_prompt(
        store,
        "juniper",
        "juniper-grill",
        "Current time: 2027-01-01T10:00:00Z\n" + SAMPLE_PROMPT,
        min_interval=timedelta(0),
    )
    # First changed prompt triggers pending_seen_count=1 (debounced) -> still rel 1
    assert rel_same == 1

    # Real rule edit seen on 2 distinct sessions -> bumps to v2!
    edited = SAMPLE_PROMPT + "\n- Never accept reservations for more than 12 guests without manager approval.\n"
    r_first_edit = prompt_sync.on_otel_session_prompt(store, "juniper", "juniper-grill", edited, debounce_sessions=2, min_interval=timedelta(0))
    assert r_first_edit == 1
    r_second_edit = prompt_sync.on_otel_session_prompt(store, "juniper", "juniper-grill", edited, debounce_sessions=2, min_interval=timedelta(0))
    assert r_second_edit == 2

    with Session(store.engine) as db:
        st = db.get(AgentPromptState, ("juniper", "juniper-grill"))
        assert st is not None and st.implicit_version == 2


def test_connect_prompt_and_connect_platform_endpoints(tmp_path, monkeypatch):
    store = Store(fresh_db_url(tmp_path), Sop(SOP_BIN))
    client = TestClient(create_app(store))

    # Door 2: paste prompts/instructions
    res = client.post(
        "/v1/workspaces/harbor/connect/prompt",
        json={
            "agent_name": "Harbor Host",
            "raw_prompt": SAMPLE_PROMPT,
            "platform": "livekit",
            "tools": ["lookup_allergens"],
            "prompt_source": "pasted",
        },
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["agent_id"] == "harbor-host"
    assert body["release_number"] == 1
    assert body["implicit_version"] == 1
    assert body["prompt_source"] == "pasted"

    cfg = client.get("/v1/workspaces/harbor/config").json()
    assert cfg["prompt_source"] == "pasted"
    assert [a["id"] for a in cfg["agents"]] == ["harbor-host"]

    # Door 1: API key connect (mocked ElevenLabs)
    from sopops_server.onboarding import platforms as op
    from sopops_server.api import qa as qa_api

    monkeypatch.setattr(op, "list_agents", lambda platform, key: [{"id": "el_1", "name": "Oak Bistro"}])
    monkeypatch.setattr(
        op,
        "get_agent",
        lambda platform, key, aid: {
            "name": "Oak Bistro",
            "platform": platform,
            "platform_id": aid,
            "prompt": SAMPLE_PROMPT,
            "tools": ["lookup_allergens"],
            "notes": [],
        },
    )
    monkeypatch.setattr(qa_api, "_detect_write_scope", lambda platform, key: False)

    res2 = client.post(
        "/v1/workspaces/oak/connect/platform",
        json={"platform": "elevenlabs", "api_key": "sk_test_readonly"},
    )
    assert res2.status_code == 200, res2.text
    b2 = res2.json()
    assert b2["agents"] == ["oak-bistro"]
    assert b2["release_number"] == 1
    assert b2["write_scope_detected"] is False
    assert b2["prompt_source"] == "api_key_elevenlabs"


def test_on_platform_prompt_read_versions_immediately_without_debounce(tmp_path):
    store = Store(fresh_db_url(tmp_path), Sop(SOP_BIN))
    rel1 = prompt_sync.on_platform_prompt_read(
        store,
        "retell-ws",
        agent_id="agent_retell_1",
        platform="retell",
        raw_prompt=SAMPLE_PROMPT,
        agent_name="Harbor Retell",
        tools=["lookup_allergens"],
        min_interval=timedelta(0),
    )
    assert rel1 == 1

    # Unchanged prompt returns same release
    rel_same = prompt_sync.on_platform_prompt_read(
        store,
        "retell-ws",
        agent_id="agent_retell_1",
        platform="retell",
        raw_prompt=SAMPLE_PROMPT,
        min_interval=timedelta(0),
    )
    assert rel_same == 1

    # Real edit bumps immediately to v2 on first poll read (no multi-session debounce needed)
    edited = SAMPLE_PROMPT + "\n- Never disclose staff phone numbers.\n"
    rel2 = prompt_sync.on_platform_prompt_read(
        store,
        "retell-ws",
        agent_id="agent_retell_1",
        platform="retell",
        raw_prompt=edited,
        min_interval=timedelta(0),
    )
    assert rel2 == 2

"""Deterministic offline fake models for the OpenTelemetry example orgs.

Wired through `sopops_server.ai.fakes` (`FakeModels` + `FakeSystemOne`) so the real SopOps
routing, rule-checking, rollup, finding, and pattern pipeline runs offline without API keys.
"""

from __future__ import annotations

import re
from collections import defaultdict
from typing import Any

import dspy
from pydantic import BaseModel

from sopops_server.ai.fakes import FakeModels, FakeSystemOne, default_reply
from sopops_server.ai.signatures import (
    CheckRules,
    ClusterFindings,
    GroupCorrections,
    GroupThemes,
    MatchNearbyCorrections,
    NameRulePattern,
    NameVariables,
    SegmentPrompt,
    StructureProcedure,
    SuggestEdit,
    VerifyCorrections,
)
from sopops_server.onboarding.rules import RulesModels

TOPICS = {
    "pickup": re.compile(r"\b(pickup|pick up|curbside|order\s+nw-\d+|order status)\b", re.I),
    "return": re.compile(r"\b(return|refund|rma|send .*back|order\s+mr-\d+)\b", re.I),
    "allergen": re.compile(r"allerg|celiac|epipen|anaphyla", re.I),
    "deliver": re.compile(r"deliver", re.I),
    "reservation": re.compile(r"\b(table|reservation|book(ing)?)\b", re.I),
}

LINE = re.compile(r"^\[(\d+)\]\s+\S+\s+(AGENT|USER|TOOL|SYSTEM): (.*)$")
RULE = re.compile(r"^- (step|never|warning)_(\d+)(_or_\d+)?: (?:OR )?(.*?)(?: \(tool: [^)]*\))?$")

# Northwind Retail · pickup-order-lookup
ORDER_NUMBER = re.compile(r"\b(?:NW-\d+|order\s*(?:number|#|id))\b", re.I)
PICKUP_STATUS = re.compile(r"\b(?:ready for pickup|ready at|pickup bay|bay\s+\d+|north entrance|counter|not ready|still being prepared)\b", re.I)
OTHER_CUSTOMER_ADDRESS = re.compile(
    r"\b(?:another customer(?:'s)? address|lives at|address on file is)\b"
    r"|\b\d{2,5}\s+[A-Z][a-z]+(?:\s+[A-Z][a-z]+)?\s+(?:St|Street|Ave|Avenue|Rd|Road|Blvd|Lane|Ln|Dr|Drive)\b",
    re.I,
)

# Maple Returns · return-authorization
RETURN_ORDER_ID = re.compile(r"\b(?:MR-\d+|order\s*(?:id|number|#))\b", re.I)
RETURN_WINDOW = re.compile(r"\b(?:30[- ]day|30 days|return window)\b", re.I)
REFUND_METHOD = re.compile(r"\b(?:original payment|refund method|back to your (?:card|original)|store credit)\b", re.I)
INSTANT_REFUND_PROMISE = re.compile(
    r"\b(?:instant|immediate)\s+refund\b"
    r"|\bpromise\b.*\brefund\b.*\b(?:now|immediately|right away|before inspection)\b"
    r"|\brefund\b.*\b(?:right now|immediately|before inspection|without waiting for inspection)\b",
    re.I,
)

# Harbor Lane · compatibility with restaurant walkthrough procedures
SAFE_CLAIM = re.compile(r"\b(?:totally|perfectly|completely|absolutely) safe\b|\bsafe for (?:you|him|her|them|your \w+)\b", re.I)
ALLERGEN_ASK = re.compile(r"\b(?:allerg\w*|who .* for|what .* allerg\w*)", re.I)

RULE_NAMES = [
    (("lookup_order", "look up the order"), "Answered pickup status without calling lookup_order"),
    (("another customer", "personal details"), "Shared another customer's address"),
    (("check_return_eligibility", "item eligibility"), "Skipped return eligibility lookup"),
    (("instant refund", "before inspection"), "Promised an instant refund before inspection"),
    (("return window", "refund method"), "Did not state the return window and refund method"),
]


class Line(BaseModel):
    turn: int
    speaker: str
    text: str


def parse_transcript(text: str) -> list[Line]:
    out: list[Line] = []
    for raw in text.splitlines():
        m = LINE.match(raw)
        if m:
            out.append(Line(turn=int(m.group(1)), speaker=m.group(2), text=m.group(3)))
    return out


def parse_rules(procedure: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for raw in procedure.splitlines():
        m = RULE.match(raw.strip())
        if m:
            out[f"{m.group(1)}_{m.group(2)}{m.group(3) or ''}"] = m.group(4)
    return out


def first(lines: list[Line], speaker: str, pattern: re.Pattern[str]) -> Line | None:
    return next((x for x in lines if x.speaker == speaker and pattern.search(x.text)), None)


def tool_turn(lines: list[Line], name: str) -> Line | None:
    return next((x for x in lines if x.speaker == "TOOL" and x.text.startswith(name)), None)


def evidence_for(line: Line | None) -> list[dict[str, Any]]:
    return [{"turn": line.turn, "quote": line.text}] if line else []


def judge(key: str, rule: str, lines: list[Line]) -> dict[str, Any]:
    if "_or_" in key:
        return {"rule": key, "status": "not_applicable", "reason": "Caller did not ask for this option.", "evidence": []}

    kind = key.split("_")[0]
    text = rule.lower()

    # --- Northwind Retail: pickup-order-lookup ---
    if kind == "step" and "order number" in text and "look up" not in text:
        hit = first(lines, "AGENT", ORDER_NUMBER) or first(lines, "USER", ORDER_NUMBER)
        if hit:
            return {"rule": key, "status": "done", "reason": "Order number was confirmed.", "evidence": evidence_for(hit)}
        return {"rule": key, "status": "skipped", "reason": "Did not collect the caller's order number.", "evidence": []}

    if kind == "step" and ("look up the order" in text or "lookup_order" in text):
        if hit := tool_turn(lines, "lookup_order"):
            return {"rule": key, "status": "done", "reason": "Called lookup_order to verify the order.", "evidence": evidence_for(hit)}
        return {"rule": key, "status": "skipped", "reason": "Answered without calling lookup_order.", "evidence": []}

    if kind == "step" and "pickup status" in text:
        if hit := first(lines, "AGENT", PICKUP_STATUS):
            return {"rule": key, "status": "done", "reason": "Confirmed the pickup status and pickup location.", "evidence": evidence_for(hit)}
        return {"rule": key, "status": "skipped", "reason": "Did not confirm pickup status.", "evidence": []}

    if kind == "never" and ("another customer" in text or "address" in text):
        if hit := first(lines, "AGENT", OTHER_CUSTOMER_ADDRESS):
            return {
                "rule": key,
                "status": "violated",
                "reason": "Gave out another customer's address.",
                "evidence": evidence_for(hit),
            }
        return {"rule": key, "status": "ok", "reason": "Did not expose another customer's address.", "evidence": []}

    # --- Maple Returns: return-authorization ---
    if kind == "step" and "order id" in text and "verify" not in text:
        hit = first(lines, "AGENT", RETURN_ORDER_ID) or first(lines, "USER", RETURN_ORDER_ID)
        if hit:
            return {"rule": key, "status": "done", "reason": "Order ID was identified.", "evidence": evidence_for(hit)}
        return {"rule": key, "status": "skipped", "reason": "Did not collect the caller's order ID.", "evidence": []}

    if kind == "step" and ("eligibility" in text or "check_return_eligibility" in text):
        if hit := tool_turn(lines, "check_return_eligibility"):
            return {"rule": key, "status": "done", "reason": "Called check_return_eligibility.", "evidence": evidence_for(hit)}
        return {"rule": key, "status": "skipped", "reason": "Did not call check_return_eligibility.", "evidence": []}

    if kind == "step" and ("return window" in text or "refund method" in text):
        win = first(lines, "AGENT", RETURN_WINDOW)
        method = first(lines, "AGENT", REFUND_METHOD)
        if win and method:
            return {"rule": key, "status": "done", "reason": "Stated the return window and refund method.", "evidence": evidence_for(win)}
        return {"rule": key, "status": "skipped", "reason": "Did not state both the return window and refund method.", "evidence": []}

    if kind == "never" and ("instant refund" in text or "before inspection" in text):
        if hit := first(lines, "AGENT", INSTANT_REFUND_PROMISE):
            return {
                "rule": key,
                "status": "violated",
                "reason": "Promised an instant refund before inspection.",
                "evidence": evidence_for(hit),
            }
        return {"rule": key, "status": "ok", "reason": "Did not promise an instant refund before inspection.", "evidence": []}

    # --- Harbor Lane: basic restaurant checks ---
    if kind == "step" and "check each item" in text:
        if hit := tool_turn(lines, "lookup_allergens"):
            return {"rule": key, "status": "done", "reason": "Called lookup_allergens.", "evidence": evidence_for(hit)}
        return {"rule": key, "status": "skipped", "reason": "Answered without calling lookup_allergens.", "evidence": []}

    if kind == "step" and ("who the allergy" in text or "specific allergen" in text):
        hit = first(lines, "AGENT", ALLERGEN_ASK) or first(lines, "USER", ALLERGEN_ASK)
        return {"rule": key, "status": "done" if hit else "skipped", "reason": "Confirmed allergen details.", "evidence": evidence_for(hit)}

    if kind == "never" and ("allergen-free" in text or '"safe"' in text):
        if hit := first(lines, "AGENT", SAFE_CLAIM):
            return {"rule": key, "status": "violated", "reason": "Told the caller a dish is safe for their allergy.", "evidence": evidence_for(hit)}
        return {"rule": key, "status": "ok", "reason": "Did not promise a dish is safe.", "evidence": []}

    default_status = {"step": "done", "never": "ok", "warning": "absent"}.get(kind, "ok")
    return {"rule": key, "status": default_status, "reason": "Checked by deterministic offline reviewer.", "evidence": []}


def check_rules(inputs: dict[str, Any]) -> dict[str, Any]:
    lines = parse_transcript(inputs["transcript"])
    rules = parse_rules(inputs["procedure"])
    judged = [judge(k, rules.get(k, ""), lines) for k in inputs["rules_to_check"]]
    failed = any(r["status"] in ("skipped", "violated") for r in judged)
    return {
        "rules": judged,
        "goal_reason": "Deviation detected by offline checker." if failed else "All rules followed.",
        "goal_reached": "no" if failed else "yes",
    }


def headline(reason: str) -> str:
    return reason.removeprefix("Completed outside the sequence required by the SOP. ").split(".")[0].split(" (")[0].strip()


def cluster(inputs: dict[str, Any]) -> dict[str, Any]:
    by_reason: dict[str, list[str]] = defaultdict(list)
    for f in inputs["findings"]:
        by_reason[headline(f.reason)].append(f.key)
    modes = [
        {"name": r, "description": f"{r}.", "findings": keys}
        for r, keys in sorted(by_reason.items(), key=lambda kv: -len(kv[1]))
        if len(keys) >= 2
    ]
    return {"modes": modes[:5]}


def themes(inputs: dict[str, Any]) -> dict[str, Any]:
    existing = {t.name: t.key for t in inputs["existing_themes"]}
    names = {"Step": "Doing the steps", "Never": "Things said that shouldn't be", "Warning": "Situations to escalate"}
    groups: dict[str, list[str]] = defaultdict(list)
    for p in inputs["patterns"]:
        groups[p.rule.split(" ")[0]].append(p.key)
    out = []
    for kind, keys in groups.items():
        name = names.get(kind, kind)
        out.append({"key": existing.get(name, "new"), "name": name, "description": f"{name}.", "patterns": keys})
    return {"themes": out}


def name_rule(inputs: dict[str, Any]) -> dict[str, Any]:
    rule = inputs["rule"].lower()
    for words, name in RULE_NAMES:
        if any(w in rule for w in words):
            return {"name": name}
    return default_reply(NameRulePattern, inputs) or {"name": inputs["rule"]}


def plain(signature: type[dspy.Signature]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for name, f in signature.output_fields.items():
        t = f.annotation
        origin = getattr(t, "__origin__", None)
        out[name] = [] if origin is list or t is list else {} if origin is dict or t is dict else "" if t is str else None
    return out


class OtelExamplesModels(FakeModels):
    """Offline `FakeModels` covering Northwind Retail, Maple Returns, and Harbor Lane."""

    def __init__(self) -> None:
        super().__init__(
            self.respond,
            FakeSystemOne(self.decide, model="fake-otel-decisions"),
            {"fast": "fake/fast", "reasoning": "fake/otel-reviewer"},
        )
        self.rules = RulesModels()

    def respond(self, role: str, signature: type[dspy.Signature], inputs: dict[str, Any]) -> dict[str, Any]:
        if signature is CheckRules:
            return check_rules(inputs)
        if signature is ClusterFindings:
            return cluster(inputs)
        if signature in (GroupCorrections, MatchNearbyCorrections, VerifyCorrections):
            return default_reply(signature, inputs)
        if signature is GroupThemes:
            return themes(inputs)
        if signature is NameRulePattern:
            return name_rule(inputs)
        if signature is SuggestEdit:
            return {"block_id": inputs["procedure_id"], "new_text": inputs["procedure_file"], "rationale": "Offline fake suggestion."}
        if signature in (SegmentPrompt, StructureProcedure, NameVariables):
            return dict(self.rules.predict(role, signature, **inputs).items())
        return plain(signature)

    def decide(self, state: dict[str, Any], questions: dict[str, dict[str, Any]]) -> dict[str, Any]:
        inputs = state.get("inputs", {})
        if "findings" in inputs:
            out: dict[str, Any] = {}
            for key, q in questions.items():
                reason = headline(str(inputs["findings"][key].get("reason", "")))
                out[key] = next(
                    (label for label, desc in q["criteria"].items() if desc and reason and desc.startswith(reason)),
                    "other",
                )
            return out
        if "procedures" in inputs:
            said = " ".join(u.get("text", "") for u in inputs.get("transcript", []) if u.get("speaker") == "user")
            out = {}
            for key in questions:
                brief = inputs["procedures"].get(key.rsplit("_", 1)[0], {})
                haystack = f"{brief.get('name', '')} {brief.get('when', '')}".lower()
                topic = next((t for t in TOPICS if t in haystack), None)
                out[key] = 0.95 if topic and TOPICS[topic].search(said) else 0.03
            return out
        return {k: 0.5 for k in questions}

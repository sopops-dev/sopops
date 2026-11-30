"""One durable conversation per import. Only user actions grant read and share permission."""

import asyncio
import logging
import threading
from datetime import datetime, timezone
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Response, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.routing import WebSocketRoute
from sqlalchemy.orm.attributes import flag_modified
from sqlalchemy import update
from sqlmodel import select
from sqlmodel import Session

from ..orm import ImportRecord
from .service import FIRST_REVIEW
from .types import SourcePrompt
from ..tokens import Unauthorized, Forbidden, WS_SESSION, active
from ..errors import workspace_id

Label = Annotated[str, Field(min_length=1, max_length=256)]
Body = Annotated[str, Field(min_length=1, max_length=200000)]
Platform = Literal["LiveKit Cloud", "Self-hosted LiveKit", "ElevenLabs", "Vapi"]
log = logging.getLogger(__name__)
SOURCE_PLATFORM = {"LiveKit Cloud": "livekit", "Self-hosted LiveKit": "livekit", "ElevenLabs": "elevenlabs", "Vapi": "vapi"}

# step: the user approves each choice in the browser. auto ("YOLO"): the user approves once, up front, and the
# coding agent picks the agent and the call to review.
Mode = Literal["step", "auto"]


class Payload(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Pairing(Payload):
    id: str
    token: str
    expires_at: datetime


class Start(Payload):
    platform: Platform
    mode: Mode = "step"


class Candidate(Payload):
    id: Label
    name: Label
    instructions_path: Label


class Agents(Payload):
    agents: list[Candidate] = Field(max_length=5000)


class InstructionText(Payload):
    instructions: Body


class Source(Payload):
    source: Label | None


class Preview(Payload):
    call_ids: list[Label] = Field(max_length=50)


class Transcript(Payload):
    id: Label
    transcript: Body


class Finding(Payload):
    instruction: Body
    evidence: Body


class Share(Payload):
    finding: Finding | None = None
    instructions: Body | None = None
    calls: list[Transcript] = Field(max_length=50)


class Action(Payload):
    action: Literal[
        "start",
        "restart",
        "inspect",
        "dismiss",
        "select",
        "read",
        "all",
        "first",
        "sample",
        "verdict",
        "finish",
        "rescan",
    ]
    revision: int
    value: Label | None = None
    platform: Platform | None = None
    mode: Mode | None = None


VERDICTS = ["Followed", "Missed step", "Doesn’t apply"]
COMMANDS = {
    "inspect": (
        "Return only the current instructions for the requested agent. Do not access calls.",
        InstructionText,
    ),
    "discover": (
        "Find agent definitions for this platform. Return metadata only.",
        Agents,
    ),
    "locate": (
        "Locate transcript storage or local export indexes in this repository for the selected agent without reading call contents. Return null if unavailable.",
        Source,
    ),
    "preview": (
        "Read up to 50 transcripts from the past seven days locally. Return their IDs only, newest first.",
        Preview,
    ),
    "share": (
        "Send instructions only when needs_instructions is true. Send exactly approved_call_ids in order, reusing local transcript data from the preview. If the first call may miss a step, include an exact instruction and transcript quote as finding.",
        Share,
    ),
}


# In auto mode the coding agent's ranking stands in for the user's choices.
AUTO_TASKS = {
    "discover": "Find agent definitions for this platform. Return metadata only. List first the agent most worth reviewing: the one with real production traffic and the most complete instructions.",
    "preview": "Read up to 50 transcripts from the past seven days locally. Return their IDs only: first the one call most likely to show the agent missing an instruction, then the rest newest first. Only the first call will be shared.",
}


def task_for(s, stage):
    return (AUTO_TASKS.get(stage) if s.get("mode") == "auto" else None) or COMMANDS[stage][0]


def autopilot(s):
    """Auto mode: take the coding agent's first pick at each choice. The user approved this when starting."""
    while s.get("mode") == "auto":
        stage, who = s["stage"], s.get("client_name") or "Coding agent"
        if stage == "choose" and s.get("agents"):
            s["agent"] = s["agents"][0]
            advance(s, who, "select", "locate")
            s["logs"][-1]["value"] = s["agent"]["id"]
        elif stage == "permission":
            advance(s, who, "read", "preview")
        elif stage == "approval" and s.get("call_ids"):
            s["selection"] = s["call_ids"][:1]
            advance(s, who, "first", "share")
            s["logs"][-1]["count"] = 1
        else:
            return


# Optional work for the paired client. Results stay local until the matching command.
LOCAL_PREFETCH = {
    "discover": ["Index repository configuration and transcript export manifests to map agents to likely transcript sources. Read metadata only."],
    "choose": ["Reuse the discovery index while the user chooses. Resolve instruction-file references locally from indexed metadata."],
    "locate": ["Prepare the selected agent’s effective instructions locally while locating its transcript source."],
    "preview": ["Stage the approved agent’s recent transcripts locally while collecting their IDs. Partition the same seven-day window and share a single 50-call budget across helpers."],
}


HANDOFF = {
    "inspected": "Go back to the sopops onboarding tab to read the agent’s instructions.",
    "choose": "Go back to the sopops onboarding tab and choose the agent you want to review.",
    "permission": "Go back to the sopops onboarding tab to preview recent calls.",
    "approval": "Go back to the sopops onboarding tab to review calls.",
    "empty": "Open the agent repository in Claude / Codex, then go back to sopops and select Start over.",
    "received": "Go back to sopops onboarding to try a sample call review.",
    "sample": "Go back to the sopops onboarding tab to review the sample call.",
    "review": "Your call review is ready. Go back to the sopops onboarding tab to read it and record your verdict.",
}


def public(s):
    result = {
        k: v
        for k, v in s.items()
        if k not in ("past_reviews", "socket_id", "retrieved")
    }
    result["supports_finish"] = True
    if s["stage"] == "share":
        data = cached_agent(s, s["agent"])
        result["requested_call_ids"] = [
            id for id in s["selection"] if id not in data.get("calls", {})
        ]
        result["needs_instructions"] = "instructions" not in data
    return result


def cached_agent(s, agent):
    data = s.setdefault("retrieved", {}).setdefault("by_agent", {})
    return data.setdefault(agent["id"], {})


def reuse(s):
    """Resolve a pending command from this import's snapshot before polling peers see it."""
    cache = s.get("retrieved", {})
    while s["stage"] in COMMANDS:
        task = s["stage"]
        if task == "discover":
            if not cache.get("agents"):
                return
            result = {"agents": cache["agents"]}
        else:
            agent = s["inspection"]["agent"] if task == "inspect" else s.get("agent")
            if not agent:
                return
            data = cache.get("by_agent", {}).get(agent["id"], {})
            field = {
                "inspect": "instructions",
                "locate": "source",
                "preview": "call_ids",
            }.get(task)
            if field:
                if field not in data:
                    return
                result = {field: data[field]}
            else:
                if "instructions" not in data or any(
                    id not in data.get("calls", {}) for id in s["selection"]
                ):
                    return
                result = {"calls": []}
        reply(s, {"revision": s["revision"], "payload": result}, reused=True)


def note_progress(s, text):
    """A short status from the coding agent mid-task. Shown until the next step; doesn't change the step."""
    if not isinstance(text, str) or not 0 < len(text.strip()) <= 200 or not text.isprintable():
        raise ValueError("progress must be a short line of text.")
    if s["stage"] not in COMMANDS:
        return
    s["progress"] = {"text": text.strip(), "at": datetime.now(timezone.utc).isoformat()}


def advance(s, who, event, stage):
    s.pop("progress", None)
    s["revision"] += 1
    s["stage"] = stage
    s["logs"] = (
        s["logs"]
        + [{"at": datetime.now(timezone.utc).isoformat(), "by": who, "event": event}]
    )[-200:]


def change(s, req):
    if req.revision != s["revision"]:
        raise ValueError("This step changed. Use the current choices.")
    stage, a = s["stage"], req.action
    # Migrate already retrieved values from guided sessions created before caching.
    if (
        stage != "finished"
        and "retrieved" not in s
        and s.get("agents")
        and not s.get("cache_expired")
    ):
        s["retrieved"] = {"agents": s["agents"]}
        if s.get("agent") and "source" in s:
            cached_agent(s, s["agent"])["source"] = s["source"]
        for packet in [*s.get("past_reviews", []), s.get("packet")]:
            if packet:
                data = cached_agent(s, packet["agent"])
                data.update(instructions=packet["instructions"])
                data.setdefault("calls", {}).update(
                    {c["id"]: c for c in packet["calls"]}
                )
        inspection = s.get("inspection") or {}
        if inspection.get("instructions"):
            cached_agent(s, inspection["agent"])["instructions"] = inspection[
                "instructions"
            ]
    if stage == "finished":
        raise ValueError("Onboarding is complete.")
    if a == "start" and stage == "new" and req.platform:
        s.update(platform=req.platform, mode=req.mode or "step", paired=False)
        dest = "connect"
    elif a == "finish" and stage in ("received", "review", "sample"):
        for key in ("retrieved", "inspection", "agents", "agent", "source", "call_ids", "selection"):
            s.pop(key, None)
        s["online"] = False
        dest = "finished"
    elif a == "restart" and stage not in ("new", "finished"):
        if s.get("packet"):
            packet = s.pop("packet")
            if packet not in s.setdefault("past_reviews", []):
                s["past_reviews"].append(packet)
        for key in (
            "agent",
            "agents",
            "source",
            "call_ids",
            "selection",
            "verdict",
            "inspection",
        ):
            s.pop(key, None)
        dest = "discover" if s["paired"] else "connect"
    elif a == "inspect" and stage in ("choose", "permission", "approval"):
        candidates = s["agents"] if stage == "choose" else [s["agent"]]
        candidate = next((x for x in candidates if x["id"] == req.value), None)
        if not candidate:
            raise ValueError("Choose an available agent.")
        s["inspection"] = {"origin": stage, "agent": candidate}
        dest = "inspect"
    elif a == "dismiss" and stage in ("inspect", "inspected"):
        dest = s.pop("inspection")["origin"]
    elif (
        a == "select"
        and stage == "choose"
        and req.value in {x["id"] for x in s["agents"]}
    ):
        s["agent"] = next(x for x in s["agents"] if x["id"] == req.value)
        dest = "locate"
    elif a == "rescan" and (
        stage == "sample" or (stage == "approval" and not s["call_ids"])
    ):
        data = cached_agent(s, s["agent"])
        for key in ("source", "call_ids"):
            data.pop(key, None)
            s.pop(key, None)
        s.pop("verdict", None)
        dest = "locate"
    elif a == "read" and stage == "permission":
        dest = "preview"
    elif a in ("all", "first") and stage == "approval" and s["call_ids"]:
        s["selection"] = s["call_ids"] if a == "all" else s["call_ids"][:1]
        dest = "share"
    elif a == "sample" and (
        stage in ("permission", "received")
        or (stage == "approval" and not s["call_ids"])
    ):
        dest = "sample"
    elif a == "verdict" and stage in ("review", "sample") and req.value in VERDICTS:
        s["verdict"] = req.value
        dest = stage
    else:
        raise ValueError("This choice is unavailable at this step.")
    advance(s, "sopops", a, dest)
    if a in ("select", "verdict"):
        s["logs"][-1]["value"] = req.value
    elif a in ("all", "first", "instructions"):
        s["logs"][-1]["count"] = len(s["selection"])

    autopilot(s)
    reuse(s)


def reply(s, message, reused=False):
    stage = s["stage"]
    if message.get("revision") != s["revision"] or stage not in COMMANDS:
        raise ValueError("This request was superseded.")
    result = COMMANDS[stage][1].model_validate(message.get("payload")).model_dump()
    if stage == "inspect":
        cached_agent(s, s["inspection"]["agent"]).update(result)
        s["inspection"]["instructions"] = result["instructions"]
        dest = "inspected"
    elif stage == "discover":
        items = result["agents"]
        if len({a["id"] for a in items}) != len(items):
            raise ValueError("Return unique agent IDs.")
        s.setdefault("retrieved", {})["agents"] = items
        s["agents"] = items
        dest = "choose" if items else "empty"
        if len(items) == 1:
            s["agent"], dest = items[0], "locate"
    elif stage == "locate":
        cached_agent(s, s["agent"]).update(result)
        s.update(result, call_ids=[])
        dest = "permission" if result["source"] else "approval"
    elif stage == "preview":
        if len(set(result["call_ids"])) != len(result["call_ids"]):
            raise ValueError("Return unique call IDs.")
        cached_agent(s, s["agent"]).update(result)
        s.update(result)
        dest = "approval"
    else:
        prior = (
            s.get("retrieved", {})
            .get("by_agent", {})
            .get(s.get("agent", {}).get("id"), {})
        )
        calls = dict(prior.get("calls", {}))
        missing = [id for id in s["selection"] if id not in calls]
        if [x["id"] for x in result["calls"]] != missing:
            raise ValueError("The transcripts must match the approved selection.")
        result["instructions"] = result["instructions"] or prior.get("instructions")
        if not result["instructions"]:
            raise ValueError("Return the requested instructions.")
        calls.update({x["id"]: x for x in result["calls"]})
        result["calls"] = [calls[id] for id in s["selection"]]
        first_id = next(iter(s["selection"]), None)
        finding = result["finding"] or prior.get("findings", {}).get(first_id)
        result["finding"] = finding
        if finding and (
            not result["calls"]
            or finding["instruction"] not in result["instructions"]
            or finding["evidence"] not in result["calls"][0]["transcript"]
        ):
            raise ValueError(
                "Quote the original instruction and the first selected call."
            )
        data = cached_agent(s, s["agent"])
        data.update(instructions=result["instructions"], calls=calls)
        if finding:
            data.setdefault("findings", {})[first_id] = finding
        s["packet"] = {**result, "agent": s["agent"]}
        dest = "review" if result["calls"] else "received"
    advance(
        s,
        "sopops" if reused else s.get("client_name") or "Coding agent",
        stage + (".cached" if reused else ".completed"),
        dest,
    )
    if stage == "locate":
        s["logs"][-1]["value"] = result["source"] or "No source found"
    if stage in ("discover", "preview", "share"):
        field = {"discover": "agents", "preview": "call_ids", "share": "calls"}[stage]
        s["logs"][-1]["count"] = len(result[field])

    autopilot(s)
    if not reused:
        reuse(s)


def install(app, service):
    router = APIRouter()
    path = "/v1/workspaces/{workspace}/imports/{id}/guided"

    def state(workspace, id, mutate=None, owner=None):
        with Session(service.store.engine) as db:
            if mutate:
                # Serialize writes on SQLite and PostgreSQL, including concurrent tabs and late replies.
                db.execute(
                    update(ImportRecord)
                    .where(ImportRecord.id == id, ImportRecord.workspace == workspace)
                    .values(id=id)
                )
            row = db.get(ImportRecord, id)
            if not row or row.workspace != workspace or row.source != "agent":
                raise HTTPException(404, "Guided import not found.")
            s = dict(row.guided_review or {"stage": "new", "revision": 0, "logs": []})
            deadline = s.get("cache_until")
            if (
                deadline
                and datetime.now(timezone.utc).timestamp() >= deadline
                and not s.get("cache_expired")
            ):
                # Take the same write lock and recheck the deadline before evicting.
                if not mutate:
                    db.rollback()
                    return state(workspace, id, lambda current: None)
                s.pop("retrieved", None)
                s["cache_expired"] = True
                if s["stage"] in ("inspect", "inspected"):
                    s["stage"] = s.pop("inspection")["origin"]
                    s["revision"] += 1
            if owner and s.get("socket_id") != owner:
                raise Forbidden("A newer connection resumed this session.")
            if mutate:
                if "cache_until" not in s and s.get("paired"):
                    credential = service.tokens.for_import(id, db)
                    if credential and credential.expires_at:
                        s["cache_until"] = credential.expires_at.replace(
                            tzinfo=timezone.utc
                        ).timestamp()
                try:
                    mutate(s)
                except ValueError as err:
                    raise HTTPException(
                        409,
                        str(err)
                        if not isinstance(err, ValidationError)
                        else "Invalid fields in the reply.",
                    ) from None
                if s["stage"] == "finished":
                    service.tokens.revoke_import(db, id)
                row.guided_review = s
                flag_modified(row, "guided_review")
                db.commit()
            return public(s)

    def adopt(workspace, id):
        """After the first verdict on a real call, add the reviewed agent and its SOP to the workspace, the way the
        classic onboarding would: extract from the instructions the user shared, then apply as drafts."""
        claimed = {}

        def claim(s):
            packet = s.get("packet")
            if s["stage"] != "review" or not s.get("verdict") or not packet or s.get("adopted"):
                return
            s["adopted"] = {"status": "running", "agent": packet["agent"]["name"]}
            claimed.update(agent=packet["agent"], instructions=packet["instructions"], platform=s["platform"])

        state(workspace, id, claim)
        if claimed:
            threading.Thread(target=run_adopt, args=(workspace, id, claimed), daemon=True,
                             name=f"adopt-{id[:8]}").start()

    def run_adopt(workspace, id, c):
        try:
            source = SourcePrompt(name=c["agent"]["name"], platform=SOURCE_PLATFORM[c["platform"]],
                                  platform_id=c["agent"]["id"], prompt=c["instructions"])
            rec = service.start(workspace, [source], run=False, mode=FIRST_REVIEW)
            service.run(rec["id"], [source])
            done = service.get(workspace, rec["id"])
            if done["status"] != "ready":
                raise RuntimeError(done.get("error") or "The SOP couldn't be extracted.")
            service.apply(workspace, rec["id"], note="Added from your first call review")
            result = {"status": "done", "import_id": rec["id"]}
        except Exception as err:  # reported on the review; the review itself stands
            log.exception("adding the reviewed agent for guided import %s failed", id)
            result = {"status": "failed", "error": str(err)[:500]}

        def save(s):
            s["adopted"] = {**s.get("adopted", {}), **result}

        state(workspace, id, save)

    @router.get("/v1/workspaces/{workspace}/guided")
    def guided_summary(workspace: str):
        """Whether this team has finished a first call review (a verdict, on a real or sample call), so home stops
        sending it back there."""
        with Session(service.store.engine) as db:
            rows = db.exec(select(ImportRecord.guided_review).where(
                ImportRecord.workspace == workspace_id(workspace), ImportRecord.source == "agent",
                ImportRecord.guided_review.is_not(None))).all()
        done = any(r and (r.get("verdict") or r.get("stage") == "finished" or r.get("past_reviews")) for r in rows)
        return {"first_review_done": done}

    @router.get(path)
    def guided_state(workspace: str, id: str):
        return state(workspace, id)

    @router.post(path)
    def guided_action(workspace: str, id: str, req: Action):
        result = state(workspace, id, lambda s: change(s, req))
        if req.action == "verdict" and result["stage"] == "review" and not result.get("adopted"):
            adopt(workspace, id)
            result = state(workspace, id)
        return result

    @router.post(
        "/v1/workspaces/{workspace}/guided", status_code=201, response_model=Pairing
    )
    def start_guided(workspace: str, req: Start, response: Response):
        response.headers["Cache-Control"] = "no-store"
        ws = workspace_id(workspace)
        now = datetime.now(timezone.utc)
        id = str(uuid4())
        s = {"stage": "new", "revision": 0, "logs": []}
        change(s, Action(action="start", platform=req.platform, mode=req.mode, revision=0))
        with Session(service.store.engine) as db, db.begin():
            service.store.sessions._ensure_workspace(db, ws)
            db.add(
                ImportRecord(
                    id=id,
                    workspace=ws,
                    source="agent",
                    status="waiting",
                    mode="hosted",
                    created_at=now,
                    updated_at=now,
                    guided_review=s,
                )
            )
            pair = service.tokens.issue_pairing(db, ws, id)
            return {"id": id, "token": pair["token"], "expires_at": pair["expires_at"]}

    @router.post(path + "/pair", response_model=Pairing)
    def renew_guided_prompt(workspace: str, id: str, response: Response):
        response.headers["Cache-Control"] = "no-store"
        with Session(service.store.engine) as db, db.begin():
            db.execute(
                update(ImportRecord)
                .where(ImportRecord.id == id, ImportRecord.workspace == workspace)
                .values(id=id)
            )
            row = db.get(ImportRecord, id)
            if (
                not row
                or row.workspace != workspace
                or not row.guided_review
                or row.guided_review.get("stage") == "finished"
                or row.status in ("applied", "discarded")
            ):
                raise HTTPException(404, "Guided session unavailable.")
            current = service.tokens.for_import(id, db)
            if (
                current
                and WS_SESSION in current.scopes
                and active(current)
                and row.guided_review.get("online")
            ):
                raise HTTPException(409, "A coding agent is already connected.")
            service.tokens.revoke_import(db, id)
            pair = service.tokens.issue_pairing(db, workspace, id)
            return {"id": id, "token": pair["token"], "expires_at": pair["expires_at"]}

    app.include_router(router)

    async def socket(ws: WebSocket):
        token = ws.headers.get("authorization")
        try:
            cred, issued = await asyncio.to_thread(service.tokens.open_socket, token)
            rec = await asyncio.to_thread(
                service.record_of, cred.workspace, cred.import_id
            )
            if rec.status in ("applied", "discarded"):
                raise Forbidden("This import is finished.")
            s = await asyncio.to_thread(state, rec.workspace, rec.id)
            if s["stage"] == "new":
                raise Forbidden("Start setup first.")
        except (Unauthorized, Forbidden, HTTPException):
            await ws.close(code=1008)
            return
        await ws.accept()
        socket_id = uuid4().hex

        supplied = (ws.headers.get("x-sopops-client") or "").strip()
        # Display metadata only. Authentication is bound to the session credential.
        name = supplied if 0 < len(supplied) <= 64 and supplied.isprintable() else None

        def pair(s):
            if name:
                s["client_name"] = name
            expires = cred.expires_at
            if expires is not None:
                s["cache_until"] = expires.replace(tzinfo=timezone.utc).timestamp()
                s.pop("cache_expired", None)
            s.update(socket_id=socket_id, online=True)
            if not s["paired"]:
                s["paired"] = True
                advance(
                    s, s.get("client_name") or "Coding agent", "connected", "discover"
                )

        try:
            await asyncio.to_thread(state, rec.workspace, rec.id, pair)
            if issued:
                token = "Bearer " + issued["token"]
                await ws.send_json(
                    {
                        "event": "session.issued",
                        "session_token": issued["token"],
                        "expires_at": issued["expires_at"].isoformat(),
                    }
                )
            last = -1
            while True:
                await asyncio.to_thread(service.tokens.check, None, token, WS_SESSION)
                s = await asyncio.to_thread(
                    state, rec.workspace, rec.id, None, socket_id
                )
                if not s.get("online"):
                    break
                if last != s["revision"]:
                    stage = s["stage"]
                    event = s["logs"][-1]["event"]
                    msg = {
                        "revision": s["revision"],
                        "event": event,
                        "command": stage if stage in COMMANDS else "wait",
                    }
                    if stage in LOCAL_PREFETCH:
                        msg["local_prefetch"] = {
                            "agent_id": (s.get("agent") or {}).get("id"),
                            "tasks": LOCAL_PREFETCH[stage],
                            "delegate_if_available": True,
                        }
                    if stage in HANDOFF and event != "verdict":
                        msg["user_message"] = HANDOFF[stage].replace(
                            "Claude / Codex",
                            s.get("client_name") or "your coding agent",
                        )
                    if stage in COMMANDS:
                        model = COMMANDS[stage][1]
                        msg.update(
                            task=task_for(s, stage),
                            mode=s.get("mode", "step"),
                            schema=model.model_json_schema(),
                            platform=s["platform"],
                            agent=s["inspection"]["agent"]
                            if stage == "inspect"
                            else s.get("agent"),
                            approved_call_ids=s.get("requested_call_ids", []),
                            needs_instructions=s.get("needs_instructions", True),
                        )
                    await ws.send_json(msg)
                    last = s["revision"]
                try:
                    message = await asyncio.wait_for(ws.receive_json(), timeout=0.75)
                except asyncio.TimeoutError:
                    continue
                if not isinstance(message, dict):
                    await ws.send_json({"error": "Expected an object."})
                    continue
                if "progress" in message and "payload" not in message:
                    try:
                        await asyncio.to_thread(
                            state, rec.workspace, rec.id,
                            lambda s: note_progress(s, message["progress"]), socket_id,
                        )
                    except HTTPException as err:
                        await ws.send_json({"error": err.detail})
                    continue
                try:
                    await asyncio.to_thread(
                        state,
                        rec.workspace,
                        rec.id,
                        lambda s: reply(s, message),
                        socket_id,
                    )
                except HTTPException as err:
                    await ws.send_json({"error": err.detail})
                    last = -1
        except WebSocketDisconnect:
            pass
        except (Forbidden, Unauthorized, ValueError):
            await ws.close(code=1008)
        finally:

            def disconnect(s):
                if s.get("socket_id") == socket_id:
                    s["online"] = False

            await asyncio.to_thread(state, rec.workspace, rec.id, disconnect)

    # Socket clients authenticate with the import bearer token, independent of browser cookies.
    app.router.routes.append(WebSocketRoute("/v1/onboarding/guided/socket", socket))

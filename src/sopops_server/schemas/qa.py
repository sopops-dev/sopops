"""Schemas for simplified QA mode, UI mode switching, and 1-screen Connect."""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from .base import BaseModel

UiMode = Literal["qa", "studio", "classic"]
PromptSource = Literal[
    "api_key_vapi",
    "api_key_elevenlabs",
    "api_key_retell",
    "otel_span",
    "pasted",
    "repo_script",
    "sop_studio",
]


class UiModeIn(BaseModel):
    ui_mode: UiMode


class UiModeOut(BaseModel):
    workspace: str
    ui_mode: UiMode


class ConnectOtelIn(BaseModel):
    platform: Literal["livekit", "otel"] = "livekit"
    create_new_token: bool = Field(
        default=False,
        description="Mint a fresh ingest token even if the workspace already has an active one.",
    )


class ConnectOtelOut(BaseModel):
    workspace: str
    endpoint_path: str
    prompt_source: PromptSource
    token_prefix: str | None = None
    token: str | None = Field(
        default=None,
        description="Returned once when a new ingest token is minted; null when reusing an existing active token.",
    )
    has_existing_token: bool = False


class ConnectPromptIn(BaseModel):
    agent_name: str = Field(min_length=1, max_length=128)
    raw_prompt: str = Field(min_length=1, max_length=65536)
    platform: Literal["livekit", "elevenlabs", "vapi", "retell"] = "livekit"
    platform_id: str | None = Field(default=None, max_length=256)
    tools: list[str] = Field(default_factory=list)
    prompt_source: Literal["pasted", "repo_script"] = "pasted"


class ConnectPromptOut(BaseModel):
    workspace: str
    agent_id: str
    release_number: int
    implicit_version: int
    fidelity_score: float
    active_rules: int
    shadow_rules: int
    prompt_source: PromptSource


class ConnectPlatformIn(BaseModel):
    platform: Literal["elevenlabs", "vapi", "retell"]
    api_key: str = Field(min_length=1, max_length=512)
    agent_ids: list[str] | None = None


class ConnectPlatformOut(BaseModel):
    workspace: str
    platform: Literal["elevenlabs", "vapi", "retell"]
    agents: list[str]
    release_number: int
    active_rules: int
    shadow_rules: int
    write_scope_detected: bool | None = None
    backfill_started: bool = False
    prompt_source: PromptSource

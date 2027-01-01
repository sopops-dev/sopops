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

"""Device sign-in (RFC 8628): how an agent gets a workspace token by having a person approve it in sopops."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import Field

from .base import BaseModel


class DeviceStartIn(BaseModel):
    client_name: str = Field(default="", max_length=200, description="What to call this agent, shown to the person approving and used as the "
                             "token's name: letters, digits, spaces and `.-_:/()@+`, up to 64 characters (anything else is dropped).")


class DeviceStarted(BaseModel):
    device_code: str = Field(description="Secret: send it to `POST /v1/auth/device/token` to poll. Never show it to the person.")
    user_code: str = Field(description="Show this to the person (`XXXX-XXXX`): they check it matches on the approval page.")
    verification_uri: str = Field(description="Where the person approves: the sopops app's `/device` page.")
    verification_uri_complete: str = Field(description="The same page with the code filled in: the link to give the person.")
    interval: int = Field(description="Seconds to wait between polls. Polling sooner answers `slow_down`.")
    expires_in: int = Field(description="Seconds until the codes expire (10 minutes).")


class DeviceTokenIn(BaseModel):
    device_code: str = Field(max_length=256, description="From `POST /v1/auth/device`.")


class DeviceTokenOut(BaseModel):
    token: str = Field(description="A workspace token with the `ingest` scope, shown once. Send it as `Authorization: Bearer <token>`.")
    scopes: list[str]
    workspace: str = Field(description="The workspace the person picked.")
    api_url: str = Field(description="The workspace's API address (`SOPOPS_URL`): send sessions to `<api_url>/sessions`.")


class DeviceError(BaseModel):
    error: Literal["authorization_pending", "slow_down", "expired_token", "access_denied", "invalid_grant"] = Field(
        description="RFC 8628's error codes. `authorization_pending`: wait `interval` seconds and poll again. `slow_down`: the same, with the "
                    "new, longer `interval`. `expired_token`: start again. `access_denied`: the person said no. `invalid_grant`: an unknown "
                    "device code, or one already used.")
    detail: str = Field(description="What happened and what to do next, in a sentence.")
    interval: int | None = Field(default=None, description="With `authorization_pending` and `slow_down`: seconds to wait before polling again.")


class DeviceCodeIn(BaseModel):
    user_code: str = Field(max_length=32, description="The code the agent showed (`XXXX-XXXX`; case, spaces and dashes don't matter).")


class DeviceApproveIn(DeviceCodeIn):
    workspace: str = Field(max_length=128, description="The workspace the token is for. You must be able to make tokens there.")


class DeviceWorkspace(BaseModel):
    workspace: str
    org_name: str | None = Field(description="The team it belongs to (null with sign-in off).")


class DeviceInfo(BaseModel):
    user_code: str = Field(description="As `XXXX-XXXX`, to compare with what the agent shows.")
    client_name: str = Field(description="What the agent called itself. Anyone can send any name: the code is what to check.")
    expires_at: datetime
    scopes: list[str] = Field(description="What the token can do once approved.")
    workspaces: list[DeviceWorkspace] = Field(description="Where you can make tokens: the choices for `workspace`. Empty until your team has a workspace.")


class DeviceDecided(BaseModel):
    status: Literal["approved", "denied"]
    client_name: str
    workspace: str | None = Field(description="Where the token goes, when approved.")

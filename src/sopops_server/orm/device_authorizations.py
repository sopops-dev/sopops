"""The `device_authorizations` table."""

from __future__ import annotations

from datetime import datetime

from sqlmodel import Column, DateTime, Field, Index, SQLModel


class DeviceAuthorization(SQLModel, table=True):
    """A device sign-in (`sopops_server.device`, RFC 8628): an agent asked for a token, and a person signed in to
    sopops approves or denies it by the short `user_code`. Only the device code's sha256 is kept. Once the agent has
    its token the row is `consumed` and points at it (`token_id`); revoking the token is done like any other's."""

    __tablename__ = "device_authorizations"
    __table_args__ = (
        Index("ix_device_authorizations_user_code", "user_code"),
        Index("ix_device_authorizations_client", "client_key", "created_at"),
    )

    id: str = Field(primary_key=True, max_length=36)
    device_code_hash: str = Field(max_length=64, unique=True)
    user_code: str = Field(max_length=16, description="The code the person compares and types, without its dash.")
    client_name: str = Field(default="", max_length=64, description="What the agent called itself; the token is named after it.")
    client_key: str | None = Field(default=None, max_length=64, description="A hash of the client's address, for the rate limit.")
    status: str = Field(default="pending", max_length=16, description="pending, approved, denied or consumed.")
    interval: int = Field(default=5, description="Seconds the agent waits between polls; raised on each slow_down.")
    workspace: str | None = Field(default=None, max_length=128, description="Where the token goes, once approved.")
    approved_by: str | None = Field(default=None, max_length=36, description="The user who approved or denied it.")
    token_id: str | None = Field(default=None, max_length=36, description="The token it made, once consumed.")
    created_at: datetime = Field(sa_column=Column(DateTime(timezone=True), nullable=False))
    expires_at: datetime = Field(sa_column=Column(DateTime(timezone=True), nullable=False))
    last_polled_at: datetime | None = Field(default=None, sa_column=Column(DateTime(timezone=True), nullable=True))
    decided_at: datetime | None = Field(default=None, sa_column=Column(DateTime(timezone=True), nullable=True))

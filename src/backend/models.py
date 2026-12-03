"""Pydantic schemas and call state definitions for the API contract."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field


class CallStatus(StrEnum):
    """Lifecycle states for an outbound AI voice call."""

    RINGING = "ringing"
    ANSWERED = "answered"
    ACTIVE = "active"
    REJECTED = "rejected"
    ENDED = "ended"
    EXPIRED = "expired"
    FAILED = "failed"


TERMINAL_CALL_STATUSES: frozenset[CallStatus] = frozenset(
    {
        CallStatus.REJECTED,
        CallStatus.ENDED,
        CallStatus.EXPIRED,
        CallStatus.FAILED,
    }
)


class DeviceRegisterRequest(BaseModel):
    """Request payload for POST /api/devices/register."""

    device_id: str = Field(..., min_length=3, max_length=128)
    fcm_token: str = Field(..., min_length=10, max_length=4096)
    user_id: str | None = Field(default=None, min_length=1, max_length=128)
    platform: str = Field(default="android", pattern="^android$")
    device_name: str | None = Field(default=None, max_length=128)
    app_version: str | None = Field(default=None, max_length=64)


class DeviceRegisterResponse(BaseModel):
    """Response payload for POST /api/devices/register."""

    device_id: str
    user_id: str
    platform: str
    fcm_token_valid: bool
    registered_at: datetime


class CreateCallRequest(BaseModel):
    """Request payload for POST /api/calls."""

    device_id: str | None = Field(default=None, min_length=3, max_length=128)
    user_id: str | None = Field(default=None, min_length=1, max_length=128)
    caller_name: str = Field(default="RP Automate", min_length=1, max_length=100)
    reason: str | None = Field(default=None, max_length=256)
    idempotency_key: str | None = Field(default=None, min_length=4, max_length=128)
    metadata: dict[str, Any] = Field(default_factory=dict)


class CallResponse(BaseModel):
    """Canonical call representation returned by call lifecycle endpoints."""

    call_id: str
    user_id: str
    device_id: str
    room_name: str
    agent_name: str
    caller_name: str
    reason: str | None = None
    status: CallStatus
    created_at: datetime
    expires_at: datetime
    answered_at: datetime | None = None
    ended_at: datetime | None = None
    end_reason: str | None = None


class CallActionRequest(BaseModel):
    """Optional request body for answer, reject, and end endpoints."""

    device_id: str | None = Field(default=None, min_length=3, max_length=128)
    reason: str | None = Field(default=None, max_length=256)


class JoinCallResponse(BaseModel):
    """Response payload for GET /api/calls/{call_id}/join."""

    call_id: str
    room_name: str
    livekit_url: str
    access_token: str
    participant_identity: str
    expires_in_seconds: int
    status: CallStatus


class ErrorResponse(BaseModel):
    """Structured error response."""

    error: str
    detail: str

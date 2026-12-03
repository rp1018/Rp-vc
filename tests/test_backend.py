"""Comprehensive test suite for the RP Automate LiveKit outbound call backend."""

from __future__ import annotations

import base64
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from livekit import api as lk_api

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from backend.app import create_app
from backend.config import ConfigError, Settings
from backend.fcm_service import FCMService, FCMServiceError
from backend.livekit_service import (
    AgentDispatchError,
    LiveKitService,
    LiveKitServiceError,
)
from backend.models import CallStatus
from backend.storage import StateStore

TEST_AUTH_TOKEN = "test-secret-token-at-least-32-chars"
TEST_LK_URL = "wss://test-project.livekit.cloud"
TEST_LK_KEY = "APIkeyTest123456"
TEST_LK_SECRET = "SecretTest1234567890abcdef1234567890"


def _make_settings(**overrides) -> Settings:
    base = {
        "livekit_url": TEST_LK_URL,
        "livekit_api_key": TEST_LK_KEY,
        "livekit_api_secret": TEST_LK_SECRET,
        "livekit_agent_name": "my-agent",
        "api_auth_token": TEST_AUTH_TOKEN,
        "allowed_user_id": "rp-owner",
        "firebase_credentials_path": None,
        "database_path": ":memory:",
        "call_ring_timeout_seconds": 45,
        "livekit_token_ttl_seconds": 120,
        "reaper_interval_seconds": 5,
        "host": "127.0.0.1",
        "port": 8080,
        "allow_unconfigured_fcm": True,
    }
    base.update(overrides)
    return Settings(**base)


def _auth_headers(
    token: str = TEST_AUTH_TOKEN, extra: dict[str, str] | None = None
) -> dict[str, str]:
    headers = {"Authorization": f"Bearer {token}"}
    if extra:
        headers.update(extra)
    return headers


class FakeLiveKitService(LiveKitService):
    """In-memory fake LiveKitService that still generates real signed JWTs."""

    def __init__(self, settings: Settings) -> None:
        super().__init__(settings)
        self.created_rooms: list[tuple[str, dict]] = []
        self.dispatches: list[tuple[str, str, dict]] = []
        self.deleted_rooms: list[str] = []
        self.fail_create_room: bool = False
        self.fail_dispatch: bool = False

    async def create_room(self, room_name: str, metadata: dict) -> None:
        if self.fail_create_room:
            raise LiveKitServiceError("Simulated LiveKit room creation failure")
        self.created_rooms.append((room_name, metadata))

    async def dispatch_agent(
        self, *, room_name: str, agent_name: str, metadata: dict
    ) -> str:
        if self.fail_dispatch:
            raise AgentDispatchError("Simulated agent unavailable")
        self.dispatches.append((room_name, agent_name, metadata))
        return "dispatch-test-1"

    async def delete_room(self, room_name: str) -> None:
        self.deleted_rooms.append(room_name)


class FakeFCMService(FCMService):
    """In-memory fake FCMService capturing sent incoming-call payloads."""

    def __init__(self, settings: Settings) -> None:
        super().__init__(settings)
        self.sent_messages: list[dict] = []
        self.fail_error: FCMServiceError | None = None

    @property
    def is_configured(self) -> bool:
        return True

    async def send_incoming_call(
        self,
        *,
        fcm_token: str,
        call_id: str,
        caller_name: str,
        reason: str | None,
        created_at_iso: str,
        expires_at_iso: str,
        ttl_seconds: int,
    ) -> str:
        if self.fail_error is not None:
            raise self.fail_error
        msg = self.build_incoming_call_message(
            fcm_token=fcm_token,
            call_id=call_id,
            caller_name=caller_name,
            reason=reason,
            created_at_iso=created_at_iso,
            expires_at_iso=expires_at_iso,
            ttl_seconds=ttl_seconds,
        )
        self.sent_messages.append(
            {"fcm_token": fcm_token, **self.payload_dict(msg)}
        )
        return "projects/test/messages/msg-1"


@pytest.fixture()
def backend_ctx():
    settings = _make_settings()
    store = StateStore(":memory:")
    livekit = FakeLiveKitService(settings)
    fcm = FakeFCMService(settings)
    app = create_app(
        settings=settings,
        store=store,
        livekit=livekit,
        fcm=fcm,
        enable_reaper=False,
    )
    with TestClient(app) as client:
        yield SimpleNamespace(
            client=client,
            settings=settings,
            store=store,
            livekit=livekit,
            fcm=fcm,
            app=app,
        )
    store.close()


def _register_device(client: TestClient, device_id: str = "pixel-9-pro") -> dict:
    resp = client.post(
        "/api/devices/register",
        headers=_auth_headers(),
        json={
            "device_id": device_id,
            "fcm_token": "fcm-token-valid-1234567890",
            "platform": "android",
            "device_name": "Pixel 9 Pro",
            "app_version": "1.0.0",
        },
    )
    assert resp.status_code == 200
    return resp.json()


# ---------------------------------------------------------------------------
# 1 & 2. Backend startup & environment validation
# ---------------------------------------------------------------------------


def test_environment_validation_rejects_missing_vars() -> None:
    bad = _make_settings(livekit_url="")
    with pytest.raises(ConfigError, match="LIVEKIT_URL"):
        bad.validate()

    bad_token = _make_settings(api_auth_token="short")
    with pytest.raises(ConfigError, match="API_AUTH_TOKEN"):
        bad_token.validate()

    bad_fcm = _make_settings(
        firebase_credentials_path=None, allow_unconfigured_fcm=False
    )
    with pytest.raises(ConfigError, match="FIREBASE_CREDENTIALS_PATH"):
        bad_fcm.validate()

    missing_file = _make_settings(
        firebase_credentials_path="C:/nonexistent/firebase.json",
        allow_unconfigured_fcm=False,
    )
    with pytest.raises(ConfigError, match="does not exist"):
        missing_file.validate()


def test_backend_startup_health(backend_ctx) -> None:
    resp = backend_ctx.client.get("/health")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok", "fcm_configured": True}


# ---------------------------------------------------------------------------
# 3. Device registration
# ---------------------------------------------------------------------------


def test_device_registration_and_token_refresh(backend_ctx) -> None:
    data = _register_device(backend_ctx.client, "pixel-9-pro")
    assert data["device_id"] == "pixel-9-pro"
    assert data["user_id"] == "rp-owner"
    assert data["platform"] == "android"
    assert data["fcm_token_valid"] is True

    # Re-registering updates FCM token idempotently
    resp2 = backend_ctx.client.post(
        "/api/devices/register",
        headers=_auth_headers(),
        json={
            "device_id": "pixel-9-pro",
            "fcm_token": "fcm-token-refreshed-0987654321",
            "platform": "android",
        },
    )
    assert resp2.status_code == 200
    stored = backend_ctx.store.get_device("pixel-9-pro")
    assert stored is not None
    assert stored.fcm_token == "fcm-token-refreshed-0987654321"


# ---------------------------------------------------------------------------
# 4, 5, 6, 7. Call creation, room creation, agent dispatch, FCM payload
# ---------------------------------------------------------------------------


def test_call_creation_room_dispatch_and_fcm_payload(backend_ctx) -> None:
    _register_device(backend_ctx.client)

    resp = backend_ctx.client.post(
        "/api/calls",
        headers=_auth_headers(),
        json={"caller_name": "RP Automate", "reason": "Morning briefing"},
    )
    assert resp.status_code == 201
    call = resp.json()
    assert call["status"] == CallStatus.RINGING.value
    assert call["agent_name"] == "my-agent"
    assert call["room_name"].startswith("rp-call-")

    # Room created & agent dispatched into the same room
    assert len(backend_ctx.livekit.created_rooms) == 1
    assert backend_ctx.livekit.created_rooms[0][0] == call["room_name"]
    assert len(backend_ctx.livekit.dispatches) == 1
    dispatched_room, dispatched_agent, _ = backend_ctx.livekit.dispatches[0]
    assert dispatched_room == call["room_name"]
    assert dispatched_agent == "my-agent"

    # FCM payload is high-priority data-only and excludes LiveKit secrets/tokens
    assert len(backend_ctx.fcm.sent_messages) == 1
    fcm_msg = backend_ctx.fcm.sent_messages[0]
    assert fcm_msg["android_priority"] == "high"
    assert fcm_msg["data"]["type"] == "incoming_call"
    assert fcm_msg["data"]["call_id"] == call["call_id"]
    assert fcm_msg["data"]["caller_name"] == "RP Automate"
    assert fcm_msg["data"]["reason"] == "Morning briefing"
    assert "access_token" not in fcm_msg["data"]
    assert "room_name" not in fcm_msg["data"]


@pytest.mark.asyncio
async def test_livekit_service_real_sdk_calls_and_cleanup() -> None:
    """Verify LiveKitService calls official livekit.api.LiveKitAPI methods."""
    settings = _make_settings()
    service = LiveKitService(settings)

    mock_lkapi = MagicMock()
    mock_lkapi.room.create_room = AsyncMock(return_value=MagicMock())
    mock_lkapi.room.delete_room = AsyncMock(return_value=MagicMock())
    mock_lkapi.agent_dispatch.create_dispatch = AsyncMock(
        return_value=SimpleNamespace(id="disp_123")
    )
    mock_lkapi.aclose = AsyncMock()

    with patch("backend.livekit_service.api.LiveKitAPI", return_value=mock_lkapi):
        await service.create_room("rp-call-abc", {"call_id": "call_1"})
        dispatch_id = await service.dispatch_agent(
            room_name="rp-call-abc", agent_name="my-agent", metadata={"call_id": "call_1"}
        )
        await service.delete_room("rp-call-abc")

    assert dispatch_id == "disp_123"
    mock_lkapi.room.create_room.assert_awaited_once()
    mock_lkapi.agent_dispatch.create_dispatch.assert_awaited_once()
    mock_lkapi.room.delete_room.assert_awaited_once()
    assert mock_lkapi.aclose.await_count == 3


@pytest.mark.asyncio
async def test_fcm_service_payload_and_unregistered_error() -> None:
    settings = _make_settings()
    fcm = FCMService(settings)
    fcm._app = MagicMock()

    from firebase_admin import messaging

    with (
        patch(
            "backend.fcm_service.messaging.send",
            side_effect=messaging.UnregisteredError("Token expired"),
        ),
        pytest.raises(FCMServiceError) as exc_info,
    ):
        await fcm.send_incoming_call(
            fcm_token="expired-token-123456",
            call_id="call_1",
            caller_name="RP Automate",
            reason=None,
            created_at_iso="2026-12-02T00:00:00+00:00",
            expires_at_iso="2026-12-02T00:00:45+00:00",
            ttl_seconds=45,
        )
    assert exc_info.value.token_invalid is True


# ---------------------------------------------------------------------------
# 8 & 9. Answer flow & short-lived token generation
# ---------------------------------------------------------------------------


def test_answer_and_join_issues_short_lived_room_scoped_token(backend_ctx) -> None:
    _register_device(backend_ctx.client)
    call = backend_ctx.client.post(
        "/api/calls", headers=_auth_headers(), json={}
    ).json()
    call_id = call["call_id"]

    # Cannot join before answering
    early_join = backend_ctx.client.get(
        f"/api/calls/{call_id}/join", headers=_auth_headers()
    )
    assert early_join.status_code == 409

    # Answer call
    ans = backend_ctx.client.post(
        f"/api/calls/{call_id}/answer",
        headers=_auth_headers(extra={"X-Device-Id": "pixel-9-pro"}),
    )
    assert ans.status_code == 200
    assert ans.json()["status"] == CallStatus.ANSWERED.value

    # Join call -> returns LiveKit URL, room_name, and short-lived JWT
    join_resp = backend_ctx.client.get(
        f"/api/calls/{call_id}/join",
        headers=_auth_headers(extra={"X-Device-Id": "pixel-9-pro"}),
    )
    assert join_resp.status_code == 200
    join_data = join_resp.json()
    assert join_data["livekit_url"] == TEST_LK_URL
    assert join_data["room_name"] == call["room_name"]
    assert join_data["expires_in_seconds"] == 120
    assert join_data["status"] == CallStatus.ACTIVE.value

    # Verify JWT with LiveKit TokenVerifier and check short-lived TTL
    verifier = lk_api.TokenVerifier(TEST_LK_KEY, TEST_LK_SECRET)
    claims = verifier.verify(join_data["access_token"])
    assert claims.identity == "android-pixel-9-pro"
    assert claims.video.room_join is True
    assert claims.video.room == call["room_name"]

    payload_b64 = join_data["access_token"].split(".")[1]
    payload_b64 += "=" * (-len(payload_b64) % 4)
    raw_claims = json.loads(base64.urlsafe_b64decode(payload_b64))
    assert (raw_claims["exp"] - raw_claims["nbf"]) == 120


# ---------------------------------------------------------------------------
# 10 & 11. Reject flow & End-call flow
# ---------------------------------------------------------------------------


def test_reject_flow_cleans_up_room(backend_ctx) -> None:
    _register_device(backend_ctx.client)
    call = backend_ctx.client.post(
        "/api/calls", headers=_auth_headers(), json={}
    ).json()
    call_id = call["call_id"]

    rej = backend_ctx.client.post(
        f"/api/calls/{call_id}/reject",
        headers=_auth_headers(),
        json={"reason": "busy"},
    )
    assert rej.status_code == 200
    assert rej.json()["status"] == CallStatus.REJECTED.value
    assert rej.json()["end_reason"] == "busy"
    assert call["room_name"] in backend_ctx.livekit.deleted_rooms

    # Cannot answer or join after rejection
    assert (
        backend_ctx.client.post(
            f"/api/calls/{call_id}/answer", headers=_auth_headers()
        ).status_code
        == 409
    )
    assert (
        backend_ctx.client.get(
            f"/api/calls/{call_id}/join", headers=_auth_headers()
        ).status_code
        == 409
    )


def test_end_call_flow_cleans_up_room(backend_ctx) -> None:
    _register_device(backend_ctx.client)
    call = backend_ctx.client.post(
        "/api/calls", headers=_auth_headers(), json={}
    ).json()
    call_id = call["call_id"]

    backend_ctx.client.post(f"/api/calls/{call_id}/answer", headers=_auth_headers())
    backend_ctx.client.get(f"/api/calls/{call_id}/join", headers=_auth_headers())

    end = backend_ctx.client.post(
        f"/api/calls/{call_id}/end",
        headers=_auth_headers(),
        json={"reason": "user_hangup"},
    )
    assert end.status_code == 200
    assert end.json()["status"] == CallStatus.ENDED.value
    assert call["room_name"] in backend_ctx.livekit.deleted_rooms

    # Ending an already-ended call is rejected
    end_again = backend_ctx.client.post(
        f"/api/calls/{call_id}/end", headers=_auth_headers()
    )
    assert end_again.status_code == 409


# ---------------------------------------------------------------------------
# 12. Duplicate requests
# ---------------------------------------------------------------------------


def test_duplicate_requests_idempotency_and_active_call_guard(backend_ctx) -> None:
    _register_device(backend_ctx.client)

    headers = _auth_headers(extra={"Idempotency-Key": "req-abc-123"})
    r1 = backend_ctx.client.post("/api/calls", headers=headers, json={})
    r2 = backend_ctx.client.post("/api/calls", headers=headers, json={})
    assert r1.status_code == 201
    assert r2.status_code == 201
    assert r1.json()["call_id"] == r2.json()["call_id"]
    assert len(backend_ctx.livekit.created_rooms) == 1

    # Different idempotency key while call is still ringing -> 409 Conflict
    r3 = backend_ctx.client.post(
        "/api/calls",
        headers=_auth_headers(extra={"Idempotency-Key": "req-different-456"}),
        json={},
    )
    assert r3.status_code == 409


# ---------------------------------------------------------------------------
# 13. Expired calls
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_expired_calls_reaped_and_rejected(backend_ctx) -> None:
    _register_device(backend_ctx.client)
    call = backend_ctx.client.post(
        "/api/calls", headers=_auth_headers(), json={}
    ).json()
    call_id = call["call_id"]

    # Force expires_at into the past
    past = (datetime.now(timezone.utc) - timedelta(seconds=5)).isoformat()
    with backend_ctx.store._lock, backend_ctx.store._conn:
        backend_ctx.store._conn.execute(
            "UPDATE calls SET expires_at = ? WHERE call_id = ?", (past, call_id)
        )

    ans = backend_ctx.client.post(
        f"/api/calls/{call_id}/answer", headers=_auth_headers()
    )
    assert ans.status_code == 410
    assert call["room_name"] in backend_ctx.livekit.deleted_rooms

    # Reaper also cleans up expired ringing calls in bulk
    call2 = backend_ctx.client.post(
        "/api/calls", headers=_auth_headers(), json={}
    ).json()
    with backend_ctx.store._lock, backend_ctx.store._conn:
        backend_ctx.store._conn.execute(
            "UPDATE calls SET expires_at = ? WHERE call_id = ?", (past, call2["call_id"])
        )
    reaped = await backend_ctx.app.state.call_manager.reap_expired_calls()
    assert reaped == 1
    assert call2["room_name"] in backend_ctx.livekit.deleted_rooms


# ---------------------------------------------------------------------------
# 14. Unauthorized requests
# ---------------------------------------------------------------------------


def test_unauthorized_requests_blocked(backend_ctx) -> None:
    # Missing auth
    assert (
        backend_ctx.client.post("/api/devices/register", json={}).status_code == 401
    )
    # Wrong Bearer token
    assert (
        backend_ctx.client.post(
            "/api/calls", headers=_auth_headers(token="wrong-token"), json={}
        ).status_code
        == 401
    )
    # Wrong user header
    assert (
        backend_ctx.client.post(
            "/api/calls",
            headers=_auth_headers(extra={"X-User-Id": "attacker"}),
            json={},
        ).status_code
        == 403
    )

    _register_device(backend_ctx.client, "pixel-9-pro")
    call = backend_ctx.client.post(
        "/api/calls", headers=_auth_headers(), json={}
    ).json()
    # Wrong device_id attempting to answer/join
    assert (
        backend_ctx.client.post(
            f"/api/calls/{call['call_id']}/answer",
            headers=_auth_headers(extra={"X-Device-Id": "other-device"}),
        ).status_code
        == 403
    )


# ---------------------------------------------------------------------------
# 15 & 16. Agent unavailable & Network / FCM failures
# ---------------------------------------------------------------------------


def test_agent_unavailable_cleans_up_room(backend_ctx) -> None:
    _register_device(backend_ctx.client)
    backend_ctx.livekit.fail_dispatch = True

    resp = backend_ctx.client.post(
        "/api/calls", headers=_auth_headers(), json={}
    )
    assert resp.status_code == 503
    assert resp.json()["error"] == "agent_dispatch_failed"
    assert len(backend_ctx.livekit.created_rooms) == 1
    assert len(backend_ctx.livekit.deleted_rooms) == 1


def test_network_and_fcm_failures_cleanup_and_invalidate_token(backend_ctx) -> None:
    _register_device(backend_ctx.client)

    # LiveKit room creation network failure
    backend_ctx.livekit.fail_create_room = True
    r1 = backend_ctx.client.post("/api/calls", headers=_auth_headers(), json={})
    assert r1.status_code == 502
    assert r1.json()["error"] == "livekit_room_error"

    # FCM unregistered token failure -> cleans up room & marks device token invalid
    backend_ctx.livekit.fail_create_room = False
    backend_ctx.fcm.fail_error = FCMServiceError("Token expired", token_invalid=True)
    r2 = backend_ctx.client.post("/api/calls", headers=_auth_headers(), json={})
    assert r2.status_code == 502
    assert r2.json()["error"] == "fcm_delivery_failed"
    assert len(backend_ctx.livekit.deleted_rooms) == 1

    device = backend_ctx.store.get_device("pixel-9-pro")
    assert device is not None
    assert device.fcm_token_valid is False

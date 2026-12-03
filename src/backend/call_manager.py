"""Call lifecycle orchestration for RP Automate outbound app calls."""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timedelta, timezone

from backend.config import Settings
from backend.fcm_service import FCMService, FCMServiceError
from backend.livekit_service import (
    AgentDispatchError,
    LiveKitService,
    LiveKitServiceError,
)
from backend.models import (
    TERMINAL_CALL_STATUSES,
    CallActionRequest,
    CallResponse,
    CallStatus,
    CreateCallRequest,
    DeviceRegisterRequest,
    DeviceRegisterResponse,
    JoinCallResponse,
)
from backend.storage import CallRecord, StateStore

logger = logging.getLogger("backend.calls")


class BackendError(Exception):
    """Base domain error mapped to HTTP status codes."""

    def __init__(self, status_code: int, error: str, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.error = error
        self.detail = detail


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _to_call_response(call: CallRecord) -> CallResponse:
    return CallResponse(
        call_id=call.call_id,
        user_id=call.user_id,
        device_id=call.device_id,
        room_name=call.room_name,
        agent_name=call.agent_name,
        caller_name=call.caller_name,
        reason=call.reason,
        status=call.status,
        created_at=call.created_at,
        expires_at=call.expires_at,
        answered_at=call.answered_at,
        ended_at=call.ended_at,
        end_reason=call.end_reason,
    )


class CallManager:
    """Coordinates device registration, LiveKit rooms/dispatch, FCM, and call state."""

    def __init__(
        self,
        *,
        settings: Settings,
        store: StateStore,
        livekit: LiveKitService,
        fcm: FCMService,
    ) -> None:
        self._settings = settings
        self._store = store
        self._livekit = livekit
        self._fcm = fcm

    def register_device(
        self, user_id: str, req: DeviceRegisterRequest
    ) -> DeviceRegisterResponse:
        if req.user_id is not None and req.user_id != user_id:
            raise BackendError(
                403, "forbidden", "Cannot register a device for another user"
            )

        now = _utcnow()
        record = self._store.upsert_device(
            device_id=req.device_id,
            user_id=user_id,
            fcm_token=req.fcm_token,
            platform=req.platform,
            device_name=req.device_name,
            app_version=req.app_version,
            now=now,
        )
        logger.info("Registered device_id=%s for user_id=%s", record.device_id, user_id)
        return DeviceRegisterResponse(
            device_id=record.device_id,
            user_id=record.user_id,
            platform=record.platform,
            fcm_token_valid=record.fcm_token_valid,
            registered_at=record.registered_at,
        )

    async def create_call(
        self,
        user_id: str,
        req: CreateCallRequest,
        header_idempotency_key: str | None = None,
    ) -> CallResponse:
        if req.user_id is not None and req.user_id != user_id:
            raise BackendError(
                403, "forbidden", "Cannot initiate a call for another user"
            )

        idempotency_key = header_idempotency_key or req.idempotency_key
        if idempotency_key:
            existing = self._store.get_call_by_idempotency_key(idempotency_key)
            if existing is not None:
                if existing.user_id != user_id:
                    raise BackendError(403, "forbidden", "Unauthorized idempotency key")
                existing = await self._expire_if_needed(existing)
                return _to_call_response(existing)

        await self.reap_expired_calls()

        if req.device_id:
            device = self._store.get_device(req.device_id)
            if device is None:
                raise BackendError(404, "device_not_found", "Device is not registered")
            if device.user_id != user_id:
                raise BackendError(403, "forbidden", "Device belongs to another user")
            if not device.fcm_token_valid:
                raise BackendError(
                    409,
                    "invalid_fcm_token",
                    "Device FCM token is invalid or expired; re-register device",
                )
        else:
            device = self._store.get_latest_valid_device(user_id)
            if device is None:
                raise BackendError(
                    409,
                    "no_registered_device",
                    "No registered Android device with a valid FCM token",
                )

        active = self._store.get_in_progress_call_for_device(device.device_id)
        if active is not None:
            raise BackendError(
                409,
                "call_already_in_progress",
                f"Device already has an active or ringing call ({active.call_id})",
            )

        now = _utcnow()
        expires_at = now + timedelta(seconds=self._settings.call_ring_timeout_seconds)
        call_id = f"call_{uuid.uuid4().hex[:16]}"
        room_name = f"rp-call-{uuid.uuid4().hex[:12]}"
        agent_name = self._settings.livekit_agent_name

        room_metadata = {
            "call_id": call_id,
            "user_id": user_id,
            "device_id": device.device_id,
            "caller_name": req.caller_name,
            "reason": req.reason,
            **req.metadata,
        }

        try:
            await self._livekit.create_room(room_name, room_metadata)
        except LiveKitServiceError as exc:
            raise BackendError(502, "livekit_room_error", str(exc)) from exc

        try:
            await self._livekit.dispatch_agent(
                room_name=room_name,
                agent_name=agent_name,
                metadata=room_metadata,
            )
        except AgentDispatchError as exc:
            await self._livekit.delete_room(room_name)
            raise BackendError(503, "agent_dispatch_failed", str(exc)) from exc

        try:
            await self._fcm.send_incoming_call(
                fcm_token=device.fcm_token,
                call_id=call_id,
                caller_name=req.caller_name,
                reason=req.reason,
                created_at_iso=now.isoformat(),
                expires_at_iso=expires_at.isoformat(),
                ttl_seconds=self._settings.call_ring_timeout_seconds,
            )
        except FCMServiceError as exc:
            if exc.token_invalid:
                self._store.mark_device_token_invalid(device.device_id, now)
            await self._livekit.delete_room(room_name)
            raise BackendError(502, "fcm_delivery_failed", str(exc)) from exc

        record = self._store.create_call(
            call_id=call_id,
            user_id=user_id,
            device_id=device.device_id,
            room_name=room_name,
            agent_name=agent_name,
            caller_name=req.caller_name,
            reason=req.reason,
            status=CallStatus.RINGING,
            idempotency_key=idempotency_key,
            metadata=req.metadata,
            created_at=now,
            expires_at=expires_at,
        )
        logger.info("Created call_id=%s room=%s", call_id, room_name)
        return _to_call_response(record)

    async def get_call(
        self, user_id: str, call_id: str, device_id: str | None = None
    ) -> CallResponse:
        call = self._get_authorized_call(user_id, call_id, device_id)
        call = await self._expire_if_needed(call)
        return _to_call_response(call)

    async def answer_call(
        self, user_id: str, call_id: str, req: CallActionRequest | None = None
    ) -> CallResponse:
        device_id = req.device_id if req else None
        call = self._get_authorized_call(user_id, call_id, device_id)
        call = await self._expire_if_needed(call)

        if call.status == CallStatus.EXPIRED:
            raise BackendError(410, "call_expired", "Call has expired")
        if call.status != CallStatus.RINGING:
            raise BackendError(
                409,
                "invalid_state_transition",
                f"Cannot answer call in '{call.status}' state",
            )

        updated = self._store.update_call_status(
            call_id,
            status=CallStatus.ANSWERED,
            answered_at=_utcnow(),
        )
        logger.info("Answered call_id=%s", call_id)
        return _to_call_response(updated)

    async def reject_call(
        self, user_id: str, call_id: str, req: CallActionRequest | None = None
    ) -> CallResponse:
        device_id = req.device_id if req else None
        reason = (req.reason if req and req.reason else None) or "rejected_by_user"
        call = self._get_authorized_call(user_id, call_id, device_id)
        call = await self._expire_if_needed(call)

        if call.status == CallStatus.EXPIRED:
            raise BackendError(410, "call_expired", "Call has already expired")
        if call.status != CallStatus.RINGING:
            raise BackendError(
                409,
                "invalid_state_transition",
                f"Cannot reject call in '{call.status}' state",
            )

        updated = self._store.update_call_status(
            call_id,
            status=CallStatus.REJECTED,
            ended_at=_utcnow(),
            end_reason=reason,
        )
        await self._livekit.delete_room(call.room_name)
        logger.info("Rejected call_id=%s", call_id)
        return _to_call_response(updated)

    async def join_call(
        self, user_id: str, call_id: str, device_id: str | None = None
    ) -> JoinCallResponse:
        call = self._get_authorized_call(user_id, call_id, device_id)
        call = await self._expire_if_needed(call)

        if call.status == CallStatus.EXPIRED:
            raise BackendError(410, "call_expired", "Call has expired")
        if call.status == CallStatus.RINGING:
            raise BackendError(
                409,
                "call_not_answered",
                "Call must be answered before obtaining a join token",
            )
        if call.status in TERMINAL_CALL_STATUSES:
            raise BackendError(
                409,
                "call_not_active",
                f"Cannot join call in '{call.status}' state",
            )

        if call.status == CallStatus.ANSWERED:
            call = self._store.update_call_status(call_id, status=CallStatus.ACTIVE)

        participant_identity = f"android-{call.device_id}"
        token = self._livekit.generate_participant_token(
            room_name=call.room_name,
            participant_identity=participant_identity,
            participant_name=call.user_id,
        )
        logger.info("Issued join token for call_id=%s", call_id)
        return JoinCallResponse(
            call_id=call.call_id,
            room_name=call.room_name,
            livekit_url=self._settings.livekit_url,
            access_token=token,
            participant_identity=participant_identity,
            expires_in_seconds=self._settings.livekit_token_ttl_seconds,
            status=call.status,
        )

    async def end_call(
        self, user_id: str, call_id: str, req: CallActionRequest | None = None
    ) -> CallResponse:
        device_id = req.device_id if req else None
        reason = (req.reason if req and req.reason else None) or "ended_by_client"
        call = self._get_authorized_call(user_id, call_id, device_id)
        call = await self._expire_if_needed(call)

        if call.status in TERMINAL_CALL_STATUSES:
            raise BackendError(
                409,
                "call_already_ended",
                f"Call is already in terminal state '{call.status}'",
            )

        updated = self._store.update_call_status(
            call_id,
            status=CallStatus.ENDED,
            ended_at=_utcnow(),
            end_reason=reason,
        )
        await self._livekit.delete_room(call.room_name)
        logger.info("Ended call_id=%s", call_id)
        return _to_call_response(updated)

    async def reap_expired_calls(self) -> int:
        """Transition timed-out ringing calls to EXPIRED and clean up rooms."""
        now = _utcnow()
        expired_calls = self._store.list_expired_ringing_calls(now)
        for call in expired_calls:
            self._store.update_call_status(
                call.call_id,
                status=CallStatus.EXPIRED,
                ended_at=now,
                end_reason="ring_timeout",
            )
            await self._livekit.delete_room(call.room_name)
            logger.info("Expired call_id=%s after ring timeout", call.call_id)
        return len(expired_calls)

    def _get_authorized_call(
        self, user_id: str, call_id: str, device_id: str | None
    ) -> CallRecord:
        call = self._store.get_call(call_id)
        if call is None:
            raise BackendError(404, "call_not_found", "Call not found")
        if call.user_id != user_id:
            raise BackendError(403, "forbidden", "Not authorized for this call")
        if device_id is not None and call.device_id != device_id:
            raise BackendError(
                403, "forbidden", "Device is not authorized for this call"
            )
        return call

    async def _expire_if_needed(self, call: CallRecord) -> CallRecord:
        now = _utcnow()
        if call.status == CallStatus.RINGING and now >= call.expires_at:
            updated = self._store.update_call_status(
                call.call_id,
                status=CallStatus.EXPIRED,
                ended_at=now,
                end_reason="ring_timeout",
            )
            await self._livekit.delete_room(call.room_name)
            return updated
        return call

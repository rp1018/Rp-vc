# RP Automate Outbound Call Backend — API Contract

## Authentication

All `/api/*` endpoints require:
- `Authorization: Bearer <API_AUTH_TOKEN>`
- Optional `X-User-Id: <ALLOWED_USER_ID>` (must match the configured owner if provided)
- Optional `X-Device-Id: <device_id>` (for device-scoped call actions)

## Endpoints

### 1. `POST /api/devices/register`
Registers or updates the owner's Android device and FCM registration token.

**Request (`DeviceRegisterRequest`):**
```json
{
  "device_id": "pixel-9-pro",
  "fcm_token": "<fcm_registration_token>",
  "platform": "android",
  "device_name": "Pixel 9 Pro",
  "app_version": "1.0.0"
}
```

**Response `200 OK` (`DeviceRegisterResponse`):**
```json
{
  "device_id": "pixel-9-pro",
  "user_id": "rp-owner",
  "platform": "android",
  "fcm_token_valid": true,
  "registered_at": "2026-12-02T16:00:00+00:00"
}
```

### 2. `POST /api/calls`
Creates a unique LiveKit room, dispatches `my-agent` into that room, and sends a high-priority data-only FCM push to the registered Android device. Supports `Idempotency-Key` header or `idempotency_key` body field.

**Request (`CreateCallRequest`):**
```json
{
  "device_id": "pixel-9-pro",
  "caller_name": "RP Automate",
  "reason": "Morning briefing",
  "idempotency_key": "optional-uuid",
  "metadata": {}
}
```

**Response `201 Created` (`CallResponse`):**
```json
{
  "call_id": "call_...",
  "user_id": "rp-owner",
  "device_id": "pixel-9-pro",
  "room_name": "rp-call-...",
  "agent_name": "my-agent",
  "caller_name": "RP Automate",
  "reason": "Morning briefing",
  "status": "ringing",
  "created_at": "...",
  "expires_at": "...",
  "answered_at": null,
  "ended_at": null,
  "end_reason": null
}
```

### 3. `POST /api/calls/{call_id}/answer`
Transitions a `ringing` call to `answered`. Returns `410 Gone` if expired, `409 Conflict` if not `ringing`.

### 4. `POST /api/calls/{call_id}/reject`
Transitions a `ringing` call to `rejected` and deletes the LiveKit room.

### 5. `GET /api/calls/{call_id}/join`
Authorized only after the call is `answered` (or `active`). Returns the LiveKit URL, room name, and a short-lived room-scoped JWT (`LIVEKIT_TOKEN_TTL_SECONDS`, default 120s).

**Response `200 OK` (`JoinCallResponse`):**
```json
{
  "call_id": "call_...",
  "room_name": "rp-call-...",
  "livekit_url": "wss://...",
  "access_token": "<short-lived-jwt>",
  "participant_identity": "android-pixel-9-pro",
  "expires_in_seconds": 120,
  "status": "active"
}
```

### 6. `POST /api/calls/{call_id}/end`
Ends an active/ringing/answered call and deletes the LiveKit room.

## FCM Data Payload (Android)

Sent as a high-priority data-only message (`AndroidConfig(priority="high")`) with no LiveKit secrets:
```json
{
  "type": "incoming_call",
  "call_id": "call_...",
  "caller_name": "RP Automate",
  "reason": "Morning briefing",
  "created_at": "...",
  "expires_at": "..."
}
```

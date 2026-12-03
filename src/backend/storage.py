"""SQLite-backed persistence for registered Android devices and call sessions."""

from __future__ import annotations

import json
import sqlite3
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from backend.models import CallStatus


@dataclass
class DeviceRecord:
    """Persisted Android device registration."""

    device_id: str
    user_id: str
    fcm_token: str
    platform: str
    device_name: str | None
    app_version: str | None
    fcm_token_valid: bool
    registered_at: datetime
    updated_at: datetime


@dataclass
class CallRecord:
    """Persisted call session."""

    call_id: str
    user_id: str
    device_id: str
    room_name: str
    agent_name: str
    caller_name: str
    reason: str | None
    status: CallStatus
    idempotency_key: str | None
    metadata_json: str
    created_at: datetime
    expires_at: datetime
    answered_at: datetime | None = None
    ended_at: datetime | None = None
    end_reason: str | None = None


def _dt_to_iso(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.isoformat()


def _iso_to_dt(val: str | None) -> datetime | None:
    if val is None:
        return None
    dt = datetime.fromisoformat(val)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


class StateStore:
    """Thread-safe SQLite store for devices and call records."""

    def __init__(self, db_path: str) -> None:
        if db_path != ":memory:":
            Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS devices (
                    device_id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    fcm_token TEXT NOT NULL,
                    platform TEXT NOT NULL,
                    device_name TEXT,
                    app_version TEXT,
                    fcm_token_valid INTEGER NOT NULL DEFAULT 1,
                    registered_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS calls (
                    call_id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    device_id TEXT NOT NULL,
                    room_name TEXT NOT NULL UNIQUE,
                    agent_name TEXT NOT NULL,
                    caller_name TEXT NOT NULL,
                    reason TEXT,
                    status TEXT NOT NULL,
                    idempotency_key TEXT UNIQUE,
                    metadata_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    answered_at TEXT,
                    ended_at TEXT,
                    end_reason TEXT
                )
                """
            )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_calls_status ON calls(status)"
            )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_calls_device_status ON calls(device_id, status)"
            )

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def upsert_device(
        self,
        *,
        device_id: str,
        user_id: str,
        fcm_token: str,
        platform: str,
        device_name: str | None,
        app_version: str | None,
        now: datetime,
    ) -> DeviceRecord:
        now_iso = _dt_to_iso(now)
        with self._lock, self._conn:
            existing = self.get_device(device_id)
            registered_at_iso = (
                _dt_to_iso(existing.registered_at) if existing else now_iso
            )
            self._conn.execute(
                """
                INSERT INTO devices (
                    device_id, user_id, fcm_token, platform, device_name,
                    app_version, fcm_token_valid, registered_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?)
                ON CONFLICT(device_id) DO UPDATE SET
                    user_id = excluded.user_id,
                    fcm_token = excluded.fcm_token,
                    platform = excluded.platform,
                    device_name = excluded.device_name,
                    app_version = excluded.app_version,
                    fcm_token_valid = 1,
                    updated_at = excluded.updated_at
                """,
                (
                    device_id,
                    user_id,
                    fcm_token,
                    platform,
                    device_name,
                    app_version,
                    registered_at_iso,
                    now_iso,
                ),
            )
        device = self.get_device(device_id)
        assert device is not None
        return device

    def get_device(self, device_id: str) -> DeviceRecord | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM devices WHERE device_id = ?", (device_id,)
            ).fetchone()
        return self._row_to_device(row) if row else None

    def get_latest_valid_device(self, user_id: str) -> DeviceRecord | None:
        with self._lock:
            row = self._conn.execute(
                """
                SELECT * FROM devices
                WHERE user_id = ? AND fcm_token_valid = 1
                ORDER BY updated_at DESC
                LIMIT 1
                """,
                (user_id,),
            ).fetchone()
        return self._row_to_device(row) if row else None

    def mark_device_token_invalid(self, device_id: str, now: datetime) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE devices SET fcm_token_valid = 0, updated_at = ? WHERE device_id = ?",
                (_dt_to_iso(now), device_id),
            )

    def create_call(
        self,
        *,
        call_id: str,
        user_id: str,
        device_id: str,
        room_name: str,
        agent_name: str,
        caller_name: str,
        reason: str | None,
        status: CallStatus,
        idempotency_key: str | None,
        metadata: dict,
        created_at: datetime,
        expires_at: datetime,
    ) -> CallRecord:
        with self._lock, self._conn:
            self._conn.execute(
                """
                INSERT INTO calls (
                    call_id, user_id, device_id, room_name, agent_name,
                    caller_name, reason, status, idempotency_key, metadata_json,
                    created_at, expires_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    call_id,
                    user_id,
                    device_id,
                    room_name,
                    agent_name,
                    caller_name,
                    reason,
                    status.value,
                    idempotency_key,
                    json.dumps(metadata),
                    _dt_to_iso(created_at),
                    _dt_to_iso(expires_at),
                ),
            )
        call = self.get_call(call_id)
        assert call is not None
        return call

    def get_call(self, call_id: str) -> CallRecord | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM calls WHERE call_id = ?", (call_id,)
            ).fetchone()
        return self._row_to_call(row) if row else None

    def get_call_by_idempotency_key(self, key: str) -> CallRecord | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM calls WHERE idempotency_key = ?", (key,)
            ).fetchone()
        return self._row_to_call(row) if row else None

    def get_in_progress_call_for_device(self, device_id: str) -> CallRecord | None:
        with self._lock:
            row = self._conn.execute(
                """
                SELECT * FROM calls
                WHERE device_id = ? AND status IN (?, ?, ?)
                ORDER BY created_at DESC
                LIMIT 1
                """,
                (
                    device_id,
                    CallStatus.RINGING.value,
                    CallStatus.ANSWERED.value,
                    CallStatus.ACTIVE.value,
                ),
            ).fetchone()
        return self._row_to_call(row) if row else None

    def list_expired_ringing_calls(self, now: datetime) -> list[CallRecord]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT * FROM calls
                WHERE status = ? AND expires_at <= ?
                """,
                (CallStatus.RINGING.value, _dt_to_iso(now)),
            ).fetchall()
        return [self._row_to_call(r) for r in rows]

    def update_call_status(
        self,
        call_id: str,
        *,
        status: CallStatus,
        answered_at: datetime | None = None,
        ended_at: datetime | None = None,
        end_reason: str | None = None,
    ) -> CallRecord:
        with self._lock, self._conn:
            self._conn.execute(
                """
                UPDATE calls
                SET status = ?,
                    answered_at = COALESCE(?, answered_at),
                    ended_at = COALESCE(?, ended_at),
                    end_reason = COALESCE(?, end_reason)
                WHERE call_id = ?
                """,
                (
                    status.value,
                    _dt_to_iso(answered_at),
                    _dt_to_iso(ended_at),
                    end_reason,
                    call_id,
                ),
            )
        call = self.get_call(call_id)
        assert call is not None
        return call

    @staticmethod
    def _row_to_device(row: sqlite3.Row) -> DeviceRecord:
        return DeviceRecord(
            device_id=row["device_id"],
            user_id=row["user_id"],
            fcm_token=row["fcm_token"],
            platform=row["platform"],
            device_name=row["device_name"],
            app_version=row["app_version"],
            fcm_token_valid=bool(row["fcm_token_valid"]),
            registered_at=_iso_to_dt(row["registered_at"]),  # type: ignore[arg-type]
            updated_at=_iso_to_dt(row["updated_at"]),  # type: ignore[arg-type]
        )

    @staticmethod
    def _row_to_call(row: sqlite3.Row) -> CallRecord:
        return CallRecord(
            call_id=row["call_id"],
            user_id=row["user_id"],
            device_id=row["device_id"],
            room_name=row["room_name"],
            agent_name=row["agent_name"],
            caller_name=row["caller_name"],
            reason=row["reason"],
            status=CallStatus(row["status"]),
            idempotency_key=row["idempotency_key"],
            metadata_json=row["metadata_json"],
            created_at=_iso_to_dt(row["created_at"]),  # type: ignore[arg-type]
            expires_at=_iso_to_dt(row["expires_at"]),  # type: ignore[arg-type]
            answered_at=_iso_to_dt(row["answered_at"]),
            ended_at=_iso_to_dt(row["ended_at"]),
            end_reason=row["end_reason"],
        )

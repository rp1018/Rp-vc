"""Firebase Cloud Messaging (FCM) integration for incoming call alerts."""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta
from typing import Any

import firebase_admin
from firebase_admin import credentials, exceptions, messaging

from backend.config import Settings

logger = logging.getLogger("backend.fcm")


class FCMServiceError(RuntimeError):
    """Raised when FCM fails to deliver a notification."""

    def __init__(self, message: str, *, token_invalid: bool = False) -> None:
        super().__init__(message)
        self.token_invalid = token_invalid


class FCMService:
    """Sends high-priority data-only incoming-call notifications via FCM."""

    def __init__(self, settings: Settings, app_name: str = "rp-automate-fcm") -> None:
        self._settings = settings
        self._app_name = app_name
        self._app: firebase_admin.App | None = None

        if settings.firebase_credentials_path:
            self._app = self._init_firebase_app(settings.firebase_credentials_path)

    def _init_firebase_app(self, cred_path: str) -> firebase_admin.App:
        try:
            return firebase_admin.get_app(self._app_name)
        except ValueError:
            cred = credentials.Certificate(cred_path)
            return firebase_admin.initialize_app(cred, name=self._app_name)

    @property
    def is_configured(self) -> bool:
        """Return True when Firebase Admin SDK is initialized."""
        return self._app is not None

    def build_incoming_call_message(
        self,
        *,
        fcm_token: str,
        call_id: str,
        caller_name: str,
        reason: str | None,
        created_at_iso: str,
        expires_at_iso: str,
        ttl_seconds: int,
    ) -> messaging.Message:
        """Build a high-priority data-only FCM message for Android incoming call UI."""
        data: dict[str, str] = {
            "type": "incoming_call",
            "call_id": call_id,
            "caller_name": caller_name,
            "created_at": created_at_iso,
            "expires_at": expires_at_iso,
        }
        if reason:
            data["reason"] = reason

        return messaging.Message(
            token=fcm_token,
            data=data,
            android=messaging.AndroidConfig(
                priority="high",
                ttl=timedelta(seconds=ttl_seconds),
            ),
        )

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
        """Send an incoming-call FCM push to the registered Android device."""
        if self._app is None:
            raise FCMServiceError(
                "Firebase Cloud Messaging is not configured on this server",
                token_invalid=False,
            )

        message = self.build_incoming_call_message(
            fcm_token=fcm_token,
            call_id=call_id,
            caller_name=caller_name,
            reason=reason,
            created_at_iso=created_at_iso,
            expires_at_iso=expires_at_iso,
            ttl_seconds=ttl_seconds,
        )

        try:
            message_id: str = await asyncio.to_thread(
                messaging.send, message, False, self._app
            )
            logger.info("Sent FCM incoming_call for call_id=%s", call_id)
            return message_id
        except messaging.UnregisteredError as exc:
            logger.warning("FCM token is unregistered/expired for call_id=%s", call_id)
            raise FCMServiceError(
                "Registered FCM token is expired or unregistered",
                token_invalid=True,
            ) from exc
        except (
            exceptions.InvalidArgumentError,
            messaging.SenderIdMismatchError,
        ) as exc:
            logger.warning(
                "Invalid FCM token or sender mismatch for call_id=%s: %s",
                call_id,
                type(exc).__name__,
            )
            raise FCMServiceError(
                "Registered FCM token is invalid",
                token_invalid=True,
            ) from exc
        except exceptions.FirebaseError as exc:
            logger.error(
                "FCM delivery failed for call_id=%s: %s",
                call_id,
                type(exc).__name__,
            )
            raise FCMServiceError(
                "Failed to deliver FCM notification",
                token_invalid=False,
            ) from exc
        except Exception as exc:
            logger.error(
                "Unexpected FCM error for call_id=%s: %s",
                call_id,
                type(exc).__name__,
            )
            raise FCMServiceError(
                "Unexpected error while sending FCM notification",
                token_invalid=False,
            ) from exc

    @staticmethod
    def payload_dict(message: messaging.Message) -> dict[str, Any]:
        """Return a safe serializable view of the FCM payload (excluding device token)."""
        return {
            "data": dict(message.data or {}),
            "android_priority": message.android.priority if message.android else None,
        }

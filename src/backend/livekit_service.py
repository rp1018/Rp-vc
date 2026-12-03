"""LiveKit room management, agent dispatch, and short-lived token generation."""

from __future__ import annotations

import json
import logging
from datetime import timedelta
from typing import Any

from livekit import api

from backend.config import Settings

logger = logging.getLogger("backend.livekit")


class LiveKitServiceError(RuntimeError):
    """Raised when LiveKit room creation or cleanup fails."""


class AgentDispatchError(LiveKitServiceError):
    """Raised when dispatching the AI agent into a room fails."""


class LiveKitService:
    """Wrapper around LiveKit Server APIs and AccessToken generation."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    def _new_client(self) -> api.LiveKitAPI:
        return api.LiveKitAPI(
            url=self._settings.livekit_url,
            api_key=self._settings.livekit_api_key,
            api_secret=self._settings.livekit_api_secret,
        )

    async def create_room(self, room_name: str, metadata: dict[str, Any]) -> None:
        """Create a unique LiveKit room for an outbound AI call."""
        lkapi = self._new_client()
        try:
            await lkapi.room.create_room(
                api.CreateRoomRequest(
                    name=room_name,
                    empty_timeout=self._settings.call_ring_timeout_seconds + 60,
                    departure_timeout=20,
                    max_participants=2,
                    metadata=json.dumps(metadata),
                )
            )
            logger.info("Created LiveKit room %s", room_name)
        except Exception as exc:
            logger.error(
                "Failed to create LiveKit room %s: %s", room_name, type(exc).__name__
            )
            raise LiveKitServiceError("Failed to create LiveKit room") from exc
        finally:
            await lkapi.aclose()

    async def dispatch_agent(
        self,
        *,
        room_name: str,
        agent_name: str,
        metadata: dict[str, Any],
    ) -> str:
        """Explicitly dispatch the configured LiveKit agent into the room."""
        lkapi = self._new_client()
        try:
            dispatch = await lkapi.agent_dispatch.create_dispatch(
                api.CreateAgentDispatchRequest(
                    agent_name=agent_name,
                    room=room_name,
                    metadata=json.dumps(metadata),
                )
            )
            logger.info(
                "Dispatched agent %s to room %s (dispatch_id=%s)",
                agent_name,
                room_name,
                getattr(dispatch, "id", "unknown"),
            )
            return str(getattr(dispatch, "id", ""))
        except Exception as exc:
            logger.error(
                "Failed to dispatch agent %s to room %s: %s",
                agent_name,
                room_name,
                type(exc).__name__,
            )
            raise AgentDispatchError("Failed to dispatch LiveKit agent") from exc
        finally:
            await lkapi.aclose()

    async def delete_room(self, room_name: str) -> None:
        """Delete a LiveKit room and disconnect any active participants/agents."""
        lkapi = self._new_client()
        try:
            await lkapi.room.delete_room(api.DeleteRoomRequest(room=room_name))
            logger.info("Deleted LiveKit room %s", room_name)
        except Exception as exc:
            # Room may already be closed/deleted by LiveKit empty_timeout.
            logger.warning(
                "Could not delete LiveKit room %s (%s)", room_name, type(exc).__name__
            )
        finally:
            await lkapi.aclose()

    def generate_participant_token(
        self,
        *,
        room_name: str,
        participant_identity: str,
        participant_name: str,
    ) -> str:
        """Generate a short-lived room-scoped JWT for the authorized Android device."""
        token = (
            api.AccessToken(
                api_key=self._settings.livekit_api_key,
                api_secret=self._settings.livekit_api_secret,
            )
            .with_identity(participant_identity)
            .with_name(participant_name)
            .with_ttl(timedelta(seconds=self._settings.livekit_token_ttl_seconds))
            .with_grants(
                api.VideoGrants(
                    room_join=True,
                    room=room_name,
                    can_publish=True,
                    can_subscribe=True,
                    can_publish_data=True,
                )
            )
        )
        return token.to_jwt()

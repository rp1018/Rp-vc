"""Configuration and startup validation for the RP Automate call backend."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv


class ConfigError(RuntimeError):
    """Raised when required backend configuration is missing or invalid."""


@dataclass(frozen=True)
class Settings:
    """Validated runtime settings for the backend server."""

    livekit_url: str
    livekit_api_key: str
    livekit_api_secret: str
    livekit_agent_name: str
    api_auth_token: str
    allowed_user_id: str
    firebase_credentials_path: str | None
    database_path: str
    call_ring_timeout_seconds: int
    livekit_token_ttl_seconds: int
    reaper_interval_seconds: int
    host: str
    port: int
    allow_unconfigured_fcm: bool

    @classmethod
    def from_env(cls, env_file: str | Path | None = ".env.local") -> Settings:
        """Load settings from optional dotenv file and process environment."""
        if env_file is not None:
            env_path = Path(env_file)
            if env_path.exists():
                load_dotenv(env_path, override=False)

        livekit_url = os.getenv("LIVEKIT_URL", "").strip()
        livekit_api_key = os.getenv("LIVEKIT_API_KEY", "").strip()
        livekit_api_secret = os.getenv("LIVEKIT_API_SECRET", "").strip()
        livekit_agent_name = os.getenv("LIVEKIT_AGENT_NAME", "my-agent").strip()
        api_auth_token = os.getenv("API_AUTH_TOKEN", "").strip()
        allowed_user_id = os.getenv("ALLOWED_USER_ID", "rp-owner").strip()
        firebase_credentials_path = (
            os.getenv("FIREBASE_CREDENTIALS_PATH", "").strip()
            or os.getenv("GOOGLE_APPLICATION_CREDENTIALS", "").strip()
            or None
        )
        database_path = os.getenv("BACKEND_DB_PATH", "data/rp_calls.db").strip()
        call_ring_timeout_seconds = int(os.getenv("CALL_RING_TIMEOUT_SECONDS", "45"))
        livekit_token_ttl_seconds = int(os.getenv("LIVEKIT_TOKEN_TTL_SECONDS", "120"))
        reaper_interval_seconds = int(os.getenv("REAPER_INTERVAL_SECONDS", "5"))
        host = os.getenv("BACKEND_HOST", "0.0.0.0").strip()
        port = int(os.getenv("BACKEND_PORT", "8080"))
        allow_unconfigured_fcm = (
            os.getenv("ALLOW_UNCONFIGURED_FCM", "false").strip().lower() == "true"
        )

        return cls(
            livekit_url=livekit_url,
            livekit_api_key=livekit_api_key,
            livekit_api_secret=livekit_api_secret,
            livekit_agent_name=livekit_agent_name,
            api_auth_token=api_auth_token,
            allowed_user_id=allowed_user_id,
            firebase_credentials_path=firebase_credentials_path,
            database_path=database_path,
            call_ring_timeout_seconds=call_ring_timeout_seconds,
            livekit_token_ttl_seconds=livekit_token_ttl_seconds,
            reaper_interval_seconds=reaper_interval_seconds,
            host=host,
            port=port,
            allow_unconfigured_fcm=allow_unconfigured_fcm,
        )

    def validate(self) -> None:
        """Validate required configuration values without leaking secrets."""
        missing: list[str] = []
        if not self.livekit_url:
            missing.append("LIVEKIT_URL")
        if not self.livekit_api_key:
            missing.append("LIVEKIT_API_KEY")
        if not self.livekit_api_secret:
            missing.append("LIVEKIT_API_SECRET")
        if not self.api_auth_token:
            missing.append("API_AUTH_TOKEN")
        if not self.livekit_agent_name:
            missing.append("LIVEKIT_AGENT_NAME")
        if not self.allowed_user_id:
            missing.append("ALLOWED_USER_ID")

        if missing:
            raise ConfigError(
                f"Missing required environment variable(s): {', '.join(missing)}"
            )

        if not (
            self.livekit_url.startswith("wss://")
            or self.livekit_url.startswith("ws://")
        ):
            raise ConfigError("LIVEKIT_URL must start with wss:// or ws://")

        if len(self.api_auth_token) < 16:
            raise ConfigError("API_AUTH_TOKEN must be at least 16 characters long")

        if self.call_ring_timeout_seconds < 10 or self.call_ring_timeout_seconds > 300:
            raise ConfigError(
                "CALL_RING_TIMEOUT_SECONDS must be between 10 and 300 seconds"
            )

        if self.livekit_token_ttl_seconds < 30 or self.livekit_token_ttl_seconds > 600:
            raise ConfigError(
                "LIVEKIT_TOKEN_TTL_SECONDS must be between 30 and 600 seconds"
            )

        if self.firebase_credentials_path:
            cred_path = Path(self.firebase_credentials_path)
            if not cred_path.is_file():
                raise ConfigError(
                    "FIREBASE_CREDENTIALS_PATH points to a file that does not exist"
                )
        elif not self.allow_unconfigured_fcm:
            raise ConfigError(
                "FIREBASE_CREDENTIALS_PATH (or GOOGLE_APPLICATION_CREDENTIALS) is required "
                "unless ALLOW_UNCONFIGURED_FCM=true"
            )

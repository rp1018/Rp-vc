"""CLI entrypoint for running the RP Automate call backend server."""

from __future__ import annotations

import logging

import uvicorn

from backend.app import create_app
from backend.config import ConfigError, Settings


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    try:
        settings = Settings.from_env()
        settings.validate()
    except ConfigError as exc:
        raise SystemExit(f"Configuration error: {exc}") from exc

    app = create_app(settings=settings)
    uvicorn.run(
        app,
        host=settings.host,
        port=settings.port,
        log_level="info",
    )


if __name__ == "__main__":
    main()

"""FastAPI application for the RP Automate LiveKit outbound app call backend."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from contextlib import asynccontextmanager
from typing import Annotated

from fastapi import Depends, FastAPI, Header, Query, Request, status
from fastapi.responses import JSONResponse

from backend.auth import require_auth
from backend.call_manager import BackendError, CallManager
from backend.config import Settings
from backend.fcm_service import FCMService
from backend.livekit_service import LiveKitService
from backend.models import (
    CallActionRequest,
    CallResponse,
    CreateCallRequest,
    DeviceRegisterRequest,
    DeviceRegisterResponse,
    ErrorResponse,
    JoinCallResponse,
)
from backend.storage import StateStore

logger = logging.getLogger("backend.app")


def get_call_manager(request: Request) -> CallManager:
    """Retrieve CallManager from FastAPI app state."""
    return request.app.state.call_manager


def create_app(
    *,
    settings: Settings | None = None,
    store: StateStore | None = None,
    livekit: LiveKitService | None = None,
    fcm: FCMService | None = None,
    enable_reaper: bool = True,
) -> FastAPI:
    """Create and configure the FastAPI application."""
    resolved_settings = settings or Settings.from_env()
    resolved_settings.validate()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app_store = store or StateStore(resolved_settings.database_path)
        app_livekit = livekit or LiveKitService(resolved_settings)
        app_fcm = fcm or FCMService(resolved_settings)
        app.state.settings = resolved_settings
        app.state.store = app_store
        app.state.call_manager = CallManager(
            settings=resolved_settings,
            store=app_store,
            livekit=app_livekit,
            fcm=app_fcm,
        )

        stop_event = asyncio.Event()
        reaper_task: asyncio.Task[None] | None = None

        async def _reaper_loop() -> None:
            while not stop_event.is_set():
                try:
                    await app.state.call_manager.reap_expired_calls()
                except Exception as exc:  # pragma: no cover - defensive loop guard
                    logger.warning("Call reaper error: %s", type(exc).__name__)
                try:
                    await asyncio.wait_for(
                        stop_event.wait(),
                        timeout=resolved_settings.reaper_interval_seconds,
                    )
                except TimeoutError:
                    continue

        if enable_reaper:
            reaper_task = asyncio.create_task(_reaper_loop())

        try:
            yield
        finally:
            stop_event.set()
            if reaper_task is not None:
                reaper_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await reaper_task
            if store is None:
                app_store.close()

    app = FastAPI(
        title="RP Automate LiveKit Call Backend",
        version="1.0.0",
        lifespan=lifespan,
    )

    @app.exception_handler(BackendError)
    async def _handle_backend_error(
        _request: Request, exc: BackendError
    ) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content=ErrorResponse(error=exc.error, detail=exc.detail).model_dump(),
        )

    @app.get("/health")
    async def health(request: Request) -> dict[str, str | bool]:
        fcm_configured = bool(
            getattr(request.app.state.call_manager._fcm, "is_configured", False)
        )
        return {"status": "ok", "fcm_configured": fcm_configured}

    @app.post(
        "/api/devices/register",
        response_model=DeviceRegisterResponse,
        status_code=status.HTTP_200_OK,
    )
    async def register_device(
        payload: DeviceRegisterRequest,
        user_id: Annotated[str, Depends(require_auth)],
        manager: Annotated[CallManager, Depends(get_call_manager)],
    ) -> DeviceRegisterResponse:
        return manager.register_device(user_id, payload)

    @app.post(
        "/api/calls",
        response_model=CallResponse,
        status_code=status.HTTP_201_CREATED,
    )
    async def create_call(
        payload: CreateCallRequest,
        user_id: Annotated[str, Depends(require_auth)],
        manager: Annotated[CallManager, Depends(get_call_manager)],
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ) -> CallResponse:
        return await manager.create_call(user_id, payload, idempotency_key)

    @app.get(
        "/api/calls/{call_id}",
        response_model=CallResponse,
    )
    async def get_call(
        call_id: str,
        user_id: Annotated[str, Depends(require_auth)],
        manager: Annotated[CallManager, Depends(get_call_manager)],
        x_device_id: str | None = Header(default=None, alias="X-Device-Id"),
    ) -> CallResponse:
        return await manager.get_call(user_id, call_id, x_device_id)

    @app.post(
        "/api/calls/{call_id}/answer",
        response_model=CallResponse,
    )
    async def answer_call(
        call_id: str,
        user_id: Annotated[str, Depends(require_auth)],
        manager: Annotated[CallManager, Depends(get_call_manager)],
        payload: CallActionRequest | None = None,
        x_device_id: str | None = Header(default=None, alias="X-Device-Id"),
    ) -> CallResponse:
        req = payload or CallActionRequest(device_id=x_device_id)
        if req.device_id is None and x_device_id is not None:
            req = req.model_copy(update={"device_id": x_device_id})
        return await manager.answer_call(user_id, call_id, req)

    @app.post(
        "/api/calls/{call_id}/reject",
        response_model=CallResponse,
    )
    async def reject_call(
        call_id: str,
        user_id: Annotated[str, Depends(require_auth)],
        manager: Annotated[CallManager, Depends(get_call_manager)],
        payload: CallActionRequest | None = None,
        x_device_id: str | None = Header(default=None, alias="X-Device-Id"),
    ) -> CallResponse:
        req = payload or CallActionRequest(device_id=x_device_id)
        if req.device_id is None and x_device_id is not None:
            req = req.model_copy(update={"device_id": x_device_id})
        return await manager.reject_call(user_id, call_id, req)

    @app.get(
        "/api/calls/{call_id}/join",
        response_model=JoinCallResponse,
    )
    async def join_call(
        call_id: str,
        user_id: Annotated[str, Depends(require_auth)],
        manager: Annotated[CallManager, Depends(get_call_manager)],
        device_id: str | None = Query(default=None),
        x_device_id: str | None = Header(default=None, alias="X-Device-Id"),
    ) -> JoinCallResponse:
        resolved_device_id = device_id or x_device_id
        return await manager.join_call(user_id, call_id, resolved_device_id)

    @app.post(
        "/api/calls/{call_id}/end",
        response_model=CallResponse,
    )
    async def end_call(
        call_id: str,
        user_id: Annotated[str, Depends(require_auth)],
        manager: Annotated[CallManager, Depends(get_call_manager)],
        payload: CallActionRequest | None = None,
        x_device_id: str | None = Header(default=None, alias="X-Device-Id"),
    ) -> CallResponse:
        req = payload or CallActionRequest(device_id=x_device_id)
        if req.device_id is None and x_device_id is not None:
            req = req.model_copy(update={"device_id": x_device_id})
        return await manager.end_call(user_id, call_id, req)

    return app

import re
import time
import traceback
import uuid
from contextlib import asynccontextmanager
from typing import Annotated

import structlog
from fastapi import Depends, FastAPI, HTTPException, status
from fastapi.exception_handlers import http_exception_handler
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from starlette.datastructures import Headers, MutableHeaders
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.database import get_session
from app.logging_config import configure_logging
from app.models import Alert, Device
from app.repository import DeviceRepository, SQLiteDeviceRepository
from app.schemas import AlertRead, DeviceCreate, DeviceRead, DeviceStatus, DeviceSummary, ProbeResult, StatusUpdate


logger = structlog.get_logger("netpulse.api")
REQUEST_ID_PATTERN = re.compile(r"[A-Za-z0-9_-]{1,64}\Z")


@asynccontextmanager
async def lifespan(app: FastAPI):
    configure_logging()
    yield


class TracedFastAPI(FastAPI):
    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await super().__call__(scope, receive, send)
            return

        structlog.contextvars.clear_contextvars()
        supplied_id = Headers(scope=scope).get("x-request-id", "")
        request_id = supplied_id if REQUEST_ID_PATTERN.fullmatch(supplied_id) else uuid.uuid4().hex
        structlog.contextvars.bind_contextvars(request_id=request_id)
        started = time.perf_counter()
        status_code = 500

        async def send_with_request_id(message):
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = message["status"]
                MutableHeaders(scope=message)["X-Request-ID"] = request_id
            await send(message)

        try:
            await super().__call__(scope, receive, send_with_request_id)
        except Exception as exc:
            logger.error(
                "request_failed",
                exception_type=type(exc).__name__,
                stack_trace="".join(
                    f'  File "{frame.filename}", line {frame.lineno}, in {frame.name}\n'
                    for frame in traceback.extract_tb(exc.__traceback__)
                ),
            )
            raise
        finally:
            try:
                route = scope.get("route")
                logger.info(
                    "request_completed",
                    method=scope["method"],
                    path=getattr(route, "path", "/<unmatched>"),
                    status_code=status_code,
                    duration_ms=round((time.perf_counter() - started) * 1000, 3),
                )
            finally:
                structlog.contextvars.clear_contextvars()


app = TracedFastAPI(title="NetPulse", lifespan=lifespan, redoc_url=None)
SessionDependency = Annotated[Session, Depends(get_session, scope="function")]


@app.exception_handler(StarletteHTTPException)
async def handle_http_exception(request, exc):
    if exc.status_code == 404 and request.scope.get("route") is None:
        logger.warning("route_not_found", error_type="route_not_found", device_id=None)
    return await http_exception_handler(request, exc)


def get_repository(session: SessionDependency) -> DeviceRepository:
    return SQLiteDeviceRepository(session)


RepositoryDependency = Annotated[DeviceRepository, Depends(get_repository)]


def get_device_or_404(repository: DeviceRepository, device_id: int) -> Device:
    device = repository.get(device_id)
    if device is None:
        logger.warning("device_not_found", error_type="device_not_found", device_id=device_id)
        raise HTTPException(status_code=404, detail="Device not found")
    return device


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/devices", response_model=DeviceRead, status_code=status.HTTP_201_CREATED)
def create_device(payload: DeviceCreate, repository: RepositoryDependency):
    logger.info("device_registration_requested")
    existing = repository.get_by_ip(str(payload.ip_address))
    if existing is not None:
        logger.warning("device_registration_conflict", error_type="device_conflict", device_id=existing.id)
        raise HTTPException(status_code=409, detail="Device IP address already exists")
    device = Device(name=payload.name, type=payload.type.value, ip_address=str(payload.ip_address), status=payload.status.value)
    try:
        repository.add(device)
    except IntegrityError:
        logger.warning("device_registration_conflict", error_type="device_conflict", device_id=None)
        raise HTTPException(status_code=409, detail="Device IP address already exists") from None
    logger.info("device_registered", device_id=device.id)
    return device


@app.get("/devices", response_model=list[DeviceRead])
def list_devices(repository: RepositoryDependency):
    return repository.list()


@app.get("/devices/summary", response_model=DeviceSummary)
def device_summary(repository: RepositoryDependency):
    devices = repository.list()
    online = sum(device.status == DeviceStatus.online.value for device in devices)
    return DeviceSummary(total=len(devices), online=online, offline=len(devices) - online)


@app.get("/devices/{device_id}", response_model=DeviceRead)
def read_device(device_id: int, repository: RepositoryDependency):
    return get_device_or_404(repository, device_id)


@app.patch("/devices/{device_id}/status", response_model=DeviceRead)
def update_status(device_id: int, payload: StatusUpdate, repository: RepositoryDependency):
    device = get_device_or_404(repository, device_id)
    if repository.change_status(device, payload.status.value):
        old_status = DeviceStatus.offline.value if device.status == DeviceStatus.online.value else DeviceStatus.online.value
        logger.info("device_status_changed", device_id=device.id, previous_status=old_status, status=device.status)
        if old_status == DeviceStatus.online.value and device.status == DeviceStatus.offline.value:
            alert = repository.add_alert(Alert(device_id=device.id, message="Device went offline"))
            logger.info("offline_alert_created", device_id=device.id, alert_id=alert.id)
    return device


@app.get("/alerts", response_model=list[AlertRead])
def list_alerts(repository: RepositoryDependency):
    return repository.list_alerts()


@app.get("/devices/{device_id}/probe", response_model=ProbeResult)
def probe_device(device_id: int, repository: RepositoryDependency):
    device = get_device_or_404(repository, device_id)
    return ProbeResult(device_id=device.id, status=device.status, reachable=device.status == DeviceStatus.online.value)

"""VisionWarden API local para React.

Cámaras RTSP, detección, eventos, preferencias y notificaciones.
Sin usuarios ni roles.
"""

from __future__ import annotations

import asyncio
import os
import re
import sqlite3
from functools import wraps
from pathlib import Path

from contextlib import asynccontextmanager
from typing import Literal
from urllib.parse import urlsplit, parse_qsl

from dotenv import load_dotenv

from fastapi import (
    FastAPI,
    BackgroundTasks,
    HTTPException,
    Query,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import Response, StreamingResponse
from fastapi.responses import JSONResponse
from fastapi.exceptions import RequestValidationError
from starlette.requests import Request
from pydantic import BaseModel, Field

from . import database as db
from . import notifications
from .capture import capture_service, test_connection
from .runtime import PROJECT_ROOT, runtime
from . import camera_service
from .camera_credentials import CredentialError
from .camera_connections import RTSPConnection, normalize, authenticated_url, draft_password, public_connection
from .camera_connections import SECRET_QUERY_KEYS
from .capture import probe_url
from . import operational_logs
from .operation_gate import gate, ResetAdmissionMiddleware
from .session_security import session, COOKIE, HEADER, ORIGINS, local_request
from .app_paths import desktop_mode, RESOURCE_ROOT
from . import gmail_oauth,mail_sender

gmail_oauth.set_on_connected(mail_sender.on_google_connected)


# ============================================================
# INICIALIZACIÓN
# ============================================================

@asynccontextmanager
async def lifespan(app: FastAPI):
    if not desktop_mode():
        load_dotenv(PROJECT_ROOT / ".env")
    session.start()

    # Inicializa SQLite y ejecuta migraciones pendientes.
    db.init_db()
    if db.reset_pending():
        gate.block()
    else:
        gate.reopen()
        camera_service.cleanup_credentials()
        from . import smtp_settings
        smtp_settings.cleanup()
        gmail_oauth.cleanup()
        if gmail_oauth.connected():
            mail_sender.on_google_connected()
    operational_logs.configure()

    # Recupera la preferencia visual persistida.
    preferences = db.get_preferences()
    runtime.set_show_keypoints(
        preferences.get("show_keypoints", True)
    )

    # La captura RTSP es independiente de la IA.
    await asyncio.to_thread(capture_service.sync_from_database)
    from .event_retention import retention
    await asyncio.to_thread(retention.start)

    yield

    gmail_oauth.cancel_authorization()
    await asyncio.to_thread(gmail_oauth.wait_authorization)
    await asyncio.to_thread(retention.stop)
    await asyncio.to_thread(runtime.stop)
    await asyncio.to_thread(capture_service.stop)
    operational_logs.technical('shutdown')
    operational_logs.close()
    session.close()
    gmail_oauth.clear_cache()


app = FastAPI(
    title="VisionWarden API",
    version="0.9.1",
    description=(
        "Backend local para cámaras, detección de caídas, "
        "eventos, configuración y preferencias."
    ),
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=list(ORIGINS),
    allow_methods=["GET", "POST", "PATCH", "DELETE"],
    allow_headers=["Content-Type", "X-VisionWarden-Session", "X-VisionWarden-Bootstrap"],
    allow_credentials=True,
)
app.add_middleware(ResetAdmissionMiddleware)


def _local_request(scope, headers):
    return local_request(scope, headers)


@app.middleware("http")
async def localhost_only(request, call_next):
    if not _local_request(request.scope, request.headers):
        return JSONResponse(status_code=403, content={"detail": "Acceso local requerido"})
    bootstrap = request.method == 'POST' and request.url.path == '/api/session'
    static = desktop_mode() and request.method in {'GET','HEAD'} and not (
        request.url.path.startswith(('/api/', '/ws/')) or request.url.path in
        {'/api','/ws','/openapi.json','/docs','/docs/oauth2-redirect','/redoc'})
    if request.method != 'OPTIONS' and not bootstrap and not static:
        cookie_allowed = request.method == 'GET' and (
            request.url.path.endswith('/snapshot.jpg') or
            request.url.path.endswith('/stream.mjpg') or
            request.url.path in {'/docs', '/docs/oauth2-redirect', '/openapi.json'})
        if not session.authorized(request.headers, cookie_allowed=cookie_allowed):
            return JSONResponse(status_code=401, content={'detail': 'Sesión local requerida'},
                                headers={'Cache-Control': 'no-store'})
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-store"
    return response


@app.post('/api/session')
def open_session(request: Request):
    # A custom header prevents bootstrap through cross-site forms/images.
    if request.headers.get('x-visionwarden-bootstrap') != '1':
        raise HTTPException(403, 'Inicio de sesión local requerido')
    if session.token is None:
        raise HTTPException(503, 'Sesión local no disponible')
    response = JSONResponse({'session_token': session.token})
    response.set_cookie(COOKIE, session.token, httponly=True, samesite='strict', path='/')
    return response


@app.get('/api/maintenance/retention')
def retention_status():
    from .event_retention import retention
    return retention.status()


from .smtp_settings import SMTPUpdate, SetupCompletion


@app.get('/api/setup/status')
def initial_setup_status():
    return mail_sender.setup_status()


@app.post('/api/setup/complete')
def initial_setup_complete(payload: SetupCompletion):
    try:return mail_sender.complete_setup(payload)
    except ValueError as exc:raise HTTPException(422,str(exc)) from None


@app.get('/api/mail/sender')
def mail_sender_public():
    return mail_sender.public()


@app.get('/api/mail/google/status')
def google_sender_status():
    return gmail_oauth.public()


@app.post('/api/mail/google/connect')
def google_sender_connect():
    try:return gmail_oauth.start_authorization()
    except gmail_oauth.GmailError as exc:
        status=409 if exc.error_code in {'CLIENT_NOT_CONFIGURED','CLIENT_CONFIG_INVALID','AUTHORIZATION_BUSY','RESET_PENDING'} else 503
        raise HTTPException(status,dict(error_code=exc.error_code,message=str(exc))) from None


@app.post('/api/mail/google/cancel')
def google_sender_cancel():
    gmail_oauth.cancel_authorization()
    return gmail_oauth.public()


@app.delete('/api/mail/google')
def google_sender_disconnect():
    try:
        result=gmail_oauth.clear(revoke=True)
        return dict(gmail_oauth.public(),disconnect=result)
    except gmail_oauth.GmailError as exc:
        raise HTTPException(503,dict(error_code=exc.error_code,message=str(exc))) from None


@app.get('/api/smtp/settings')
def smtp_public():
    from .smtp_settings import public
    return public()


@app.patch('/api/smtp/settings')
def smtp_save(payload: SMTPUpdate):
    from .smtp_settings import save
    try:return save(payload)
    except ValueError as exc:raise HTTPException(422,str(exc)) from None


@app.delete('/api/smtp/settings')
def smtp_remove():
    from .smtp_settings import clear
    return clear()


# ============================================================
# MODELOS DE ENTRADA
# ============================================================

EventStatus = Literal[
    "FALL_DETECTED",
    "RECOVERED",
    "ASSISTED",
    "UNKNOWN",
]


class CameraCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    location: str = Field("", max_length=100)
    source_url: str | None = Field(None, min_length=1, max_length=500)
    connection: RTSPConnection | None = None
    enabled: bool = True
    position: int = Field(ge=1, le=4)


class CameraUpdate(BaseModel):
    connection: RTSPConnection | None = None
    name: str | None = Field(
        None, min_length=1, max_length=100
    )
    location: str | None = Field(None, max_length=100)
    source_url: str | None = Field(
        None, min_length=1, max_length=500
    )
    enabled: bool | None = None
    position: int | None = Field(None, ge=1, le=4)


class ConnectionTest(BaseModel):
    connection: RTSPConnection
    camera_id: int | None = Field(None, ge=1)


class ConnectionTestResult(BaseModel):
    connected: bool
    camera_id: int | None = None
    video_available: bool
    width: int | None = None
    height: int | None = None
    latency_ms: int | None = None
    error_code: str | None = None


@app.exception_handler(RequestValidationError)
async def safe_validation_error(request, exc):
    # Pydantic errors normally echo input, which may contain RTSP passwords.
    return JSONResponse(status_code=422, content={"detail": [
        {"loc": list(error["loc"]), "type": error["type"], "msg": "Entrada inválida"}
        for error in exc.errors()
    ]})


@app.exception_handler(CredentialError)
async def credential_error(request, exc):
    return JSONResponse(status_code=503, content={"detail": "Windows Credential Manager no está disponible"})


@app.exception_handler(camera_service.CameraLimitError)
async def camera_limit_error(request, exc):
    return JSONResponse(status_code=409, content={"detail": "Límite de cuatro cámaras alcanzado"})


class SettingsUpdate(BaseModel):
    sensitivity: Literal[
        "MEDIUM", "HIGH", "VERY_HIGH"
    ] | None = None

    notification_email: str | None = Field(
        default=None, max_length=255
    )


class PreferencesUpdate(BaseModel):
    only_alerts: bool | None = None
    last_cleared_event_id: int | None = Field(None, ge=0)
    show_keypoints: bool | None = None


class EventStatusUpdate(BaseModel):
    status: EventStatus


class ResetRequest(BaseModel):
    confirmation: Literal['RESET_OPERATIONAL_DATA']


class ResetCategory(BaseModel):
    ok: bool
    error_code: str | None = None
    pending_count: int | None = None


class ResetResult(BaseModel):
    complete: bool
    retry_required: bool
    categories: dict[str, ResetCategory]


@app.post('/api/maintenance/reset', response_model=ResetResult)
async def reset_operational_data(payload: ResetRequest):
    from .operational_reset import reset
    result = await asyncio.to_thread(reset)
    if not result['complete']:
        return JSONResponse(status_code=409 if result['categories'].get('resources', {}).get('error_code') == 'RESET_BUSY' else 503,
                            content=result)
    return result


# ============================================================
# VALIDACIONES
# ============================================================

def _valid_email(value):
    if value is None or value.strip() == "":
        return None

    email = value.strip()

    if not re.fullmatch(
        r"[^\s@]+@[^\s@]+\.[^\s@]+", email
    ):
        raise HTTPException(
            status_code=422,
            detail="Email destinatario inválido",
        )

    return email


def _validate_source(url):
    if url.startswith("env:"):
        if not re.fullmatch(
            r"env:[A-Z][A-Z0-9_]*", url
        ):
            raise HTTPException(
                status_code=422,
                detail="Referencia de variable de entorno inválida",
            )
        return url

    try:
        parsed = urlsplit(url)
        normalize(RTSPConnection(mode="advanced", url=url))
    except ValueError:
        raise HTTPException(422, "URL RTSP inválida") from None

    if (
        parsed.scheme.lower() != "rtsp"
        or not parsed.hostname
    ):
        raise HTTPException(
            status_code=422,
            detail=(
                "source_url debe ser rtsp://host/... "
                "o env:NOMBRE_VARIABLE"
            ),
        )

    if "@" in parsed.netloc:
        raise HTTPException(
            status_code=422,
            detail=(
                "Las credenciales RTSP deben configurarse "
                "en .env y referenciarse con env:VARIABLE"
            ),
        )

    return url


def _camera_public(camera):
    item = dict(camera)
    item['stream_supported'] = bool(item['enabled'])
    analysis = runtime.camera_status(item['id'])
    item['runtime_status'] = analysis['status']
    item['analysis_status'] = analysis['status']
    item['analysis_error'] = analysis.get('error')
    item['metrics'] = analysis.get('metrics', {})
    if item['enabled']:
        state = capture_service.status(item['id'])
        state.pop('camera_id', None)
        item.update(state)
    else:
        item.update(capture_status='DISABLED', video_available=False, frame_age_ms=None)

    item['connection'] = public_connection(camera)
    item['enabled'] = bool(item['enabled'])
    item.pop('connection_json', None)
    item.pop('credential_ref', None)
    source = item.get('source_url') or ''
    # Keep the harmless env reference for older clients, redact all URL userinfo.
    if source and not source.startswith('env:'):
        try:
            parsed = urlsplit(source)
            item['source_url'] = '' if ('@' in parsed.netloc or any(
                key.lower() in SECRET_QUERY_KEYS for key, _ in parse_qsl(parsed.query))) else source
        except ValueError:
            item['source_url'] = ''
    item['rtsp_configured'] = bool(camera.get('connection_json') or (
        os.getenv(source[4:], '') if source.startswith('env:') else source
    ).strip())

    return item


# ============================================================
# HEALTH
# ============================================================

@app.get("/api/health")
def health():
    return {
        "ok": True,
        "service": "visionwarden",
        "db_ready": db.DB_FILE.exists(),
        "detector": runtime.status()["status"],
    }


# ============================================================
# CÁMARAS
# ============================================================


def serialized_camera_operation(function):
    @wraps(function)
    def operation(*args, **kwargs):
        # Selection-changing writes and monitor start share one lock.
        with camera_service.LOCK:
            return function(*args, **kwargs)
    return operation

@app.get("/api/cameras")
def list_cameras():
    return [
        _camera_public(camera)
        for camera in db.list_cameras()
    ]


@app.get("/api/cameras/{camera_id}")
def get_camera(camera_id: int):
    camera = db.get_camera(camera_id)

    if camera is None:
        raise HTTPException(404, "Cámara inexistente")

    return _camera_public(camera)


@app.post("/api/cameras", status_code=201)
@serialized_camera_operation
def create_camera(payload: CameraCreate, background_tasks: BackgroundTasks):
    if len(db.list_cameras()) >= 4:
        raise HTTPException(
            409,
            "Límite de cuatro cámaras alcanzado",
        )

    data = payload.model_dump(exclude={'connection'}, exclude_none=True)
    if payload.connection is None and not data.get('source_url'):
        raise HTTPException(422, 'Se requiere connection o source_url')
    if data.get('source_url'):
        data['source_url'] = _validate_source(data['source_url'])
    try:
        if payload.enabled and runtime.is_busy():
            raise HTTPException(409, 'Detené el monitoreo antes de agregar una cámara habilitada')
        created = camera_service.save_camera(connection=payload.connection, **data)
        if created['enabled']:
            background_tasks.add_task(capture_service.sync_from_database)
        return _camera_public(created)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None

    except sqlite3.IntegrityError:
        raise HTTPException(
            409,
            "La posición ya está ocupada",
        )


@app.patch("/api/cameras/{camera_id}")
@serialized_camera_operation
def update_camera(
    camera_id: int,
    payload: CameraUpdate,
    background_tasks: BackgroundTasks,
):
    current = db.get_camera(camera_id)
    if current is None:
        raise HTTPException(404, "Cámara inexistente")

    if (bool(payload.connection or payload.source_url or 'enabled' in payload.model_fields_set)
        and runtime.is_busy()):
        raise HTTPException(409, 'Detené el monitoreo antes de cambiar conexiones o habilitación')

    data = payload.model_dump(exclude_unset=True, exclude={"connection"}, exclude_none=True)

    if "source_url" in data:
        data["source_url"] = _validate_source(
            data["source_url"]
        )

    try:
        if payload.connection is not None:
            # A failed replacement must leave the saved connection/password intact.
            with camera_service.LOCK:
                current = db.get_camera(camera_id)
                candidate = authenticated_url(normalize(payload.connection), draft_password(payload.connection, current))
                if not probe_url(candidate, camera_id)["connected"]:
                    raise HTTPException(409, "La nueva conexión no obtuvo video; se conserva la anterior")
                updated = camera_service.save_camera(camera_id, connection=payload.connection, **data)
        else:
            updated = camera_service.save_camera(camera_id, **data)

        if payload.connection or payload.source_url or 'enabled' in data:
            # Return the confirmed write within React's timeout; old reader may
            # need its native read timeout before the new preview can start.
            background_tasks.add_task(capture_service.sync_from_database)

        return _camera_public(updated)

    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    except sqlite3.IntegrityError:
        raise HTTPException(
            409,
            "La posición ya está ocupada",
        )


@app.delete(
    "/api/cameras/{camera_id}",
    status_code=204,
)
@serialized_camera_operation
def delete_camera(camera_id: int, background_tasks: BackgroundTasks):
    current = db.get_camera(camera_id)
    if current and current['enabled'] and runtime.is_busy():
        raise HTTPException(409, 'Detené el monitoreo antes de eliminar una cámara habilitada')

    if not camera_service.delete_camera(camera_id):
        raise HTTPException(404, "Cámara inexistente")

    background_tasks.add_task(capture_service.sync_from_database)

    return Response(status_code=204)


@app.post("/api/cameras/{camera_id}/test", response_model=ConnectionTestResult)
async def test_camera(camera_id: int):
    camera = db.get_camera(camera_id)

    if camera is None:
        raise HTTPException(404, "Cámara inexistente")

    # No inicia IA ni envía emails.
    return await asyncio.to_thread(
        test_connection,
        camera,
    )


@app.post('/api/cameras/test-connection', response_model=ConnectionTestResult)
@app.post('/api/rtsp/test-connection', response_model=ConnectionTestResult)
async def test_draft(payload: ConnectionTest):
    camera = db.get_camera(payload.camera_id) if payload.camera_id else None
    if payload.camera_id and camera is None:
        raise HTTPException(404, 'Cámara inexistente')
    try:
        config = normalize(payload.connection)
        url = authenticated_url(config, draft_password(payload.connection, camera))
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    return await asyncio.to_thread(probe_url, url, payload.camera_id)


# ============================================================
# CONFIGURACIÓN
# ============================================================

@app.get("/api/settings")
def get_settings():
    return db.get_settings()


@app.patch("/api/settings")
def change_settings(payload: SettingsUpdate):
    data = payload.model_dump(exclude_unset=True)

    if "notification_email" in data:
        data["notification_email"] = _valid_email(
            data["notification_email"]
        )

    # La sensibilidad almacenada NO modifica el
    # threshold congelado del Random Forest v2.
    return db.update_settings(**data)


# ============================================================
# PREFERENCIAS
# ============================================================

@app.get("/api/preferences")
def preferences():
    return db.get_preferences()


@app.patch("/api/preferences")
def change_preferences(payload: PreferencesUpdate):
    data = payload.model_dump(exclude_unset=True)

    updated = db.update_preferences(**data)

    if "show_keypoints" in data:
        runtime.set_show_keypoints(
            updated["show_keypoints"]
        )

    return updated


@app.post("/api/preferences/clear-quick-view")
def clear_quick_view():
    return db.clear_quick_view()


# ============================================================
# EVENTOS
# ============================================================

@app.get("/api/events")
def events(
    limit: int = Query(100, ge=1, le=1000),
    status: EventStatus | None = None,
):
    return db.list_events(
        limit=limit,
        status=status,
    )


@app.get("/api/events/{event_id}")
def event_detail(event_id: int):
    item = db.get_event(event_id)

    if item is None:
        raise HTTPException(404, "Evento inexistente")

    return item


@app.patch("/api/events/{event_id}/status")
def change_event_status(
    event_id: int,
    payload: EventStatusUpdate,
):
    # Cambio manual autoritativo, persistido en SQLite.
    item = db.set_event_status(
        event_id,
        payload.status,
    )

    if item is None:
        raise HTTPException(404, "Evento inexistente")

    return item


@app.post("/api/events/{event_id}/acknowledge")
def acknowledge(event_id: int):
    if db.get_event(event_id) is None:
        raise HTTPException(404, "Evento inexistente")

    # Reconocer un aviso NO cambia el estado físico.
    return db.acknowledge_event(event_id)


@app.post("/api/events/{event_id}/resolve")
def resolve(event_id: int):
    if db.get_event(event_id) is None:
        raise HTTPException(404, "Evento inexistente")

    # Endpoint anterior, conservado por compatibilidad.
    # No crea un quinto estado.
    return db.resolve_event(event_id)


# ============================================================
# DASHBOARD
# ============================================================

@app.get("/api/overview")
def overview():
    return {
        "events": db.summary(),
        "monitoring": runtime.status(),
        "settings": db.get_settings(),
        "preferences": db.get_preferences(),
        "camera_count": len(db.list_cameras()),
    }


# ============================================================
# MONITOREO
# ============================================================

@app.get("/api/monitor/status")
def monitor_status():
    return runtime.status()


@app.post("/api/monitor/start")
@serialized_camera_operation
def start_monitor():
    try:
        started = runtime.start()
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from exc

    return {
        "started": started,
        **runtime.status(),
    }


@app.post("/api/monitor/stop")
async def stop_monitor():
    stopped = await asyncio.to_thread(runtime.stop)

    return {
        "stopped": stopped,
        **runtime.status(),
    }


# ============================================================
# VIDEO
# ============================================================

@app.get("/api/cameras/{camera_id}/snapshot.jpg")
def snapshot(camera_id: int):
    camera = db.get_camera(camera_id)
    if camera is None:
        raise HTTPException(404, "Cámara inexistente")
    if not camera["enabled"]:
        raise HTTPException(409, "Cámara no habilitada")

    _, jpeg = runtime.latest_frame(camera_id)

    if jpeg is None:
        raise HTTPException(
            503,
            "Aún no hay frame disponible",
        )

    return Response(
        jpeg,
        media_type="image/jpeg",
        headers={"Cache-Control": "no-store"},
    )


@app.get("/api/cameras/{camera_id}/stream.mjpg")
async def stream(camera_id: int):
    camera = db.get_camera(camera_id)
    if camera is None:
        raise HTTPException(404, "Cámara inexistente")
    if not camera["enabled"]:
        raise HTTPException(409, "Cámara no habilitada")

    await asyncio.to_thread(capture_service.sync_from_database)

    async def frames():
        previous = 0

        while True:
            current = db.get_camera(camera_id)
            if gate.blocked or not current or not current['enabled']:
                break
            seq, jpeg = runtime.latest_frame(camera_id)

            if (
                capture_service.status(camera_id)["capture_status"]
                == "STOPPED"
            ):
                break

            if jpeg is not None and seq != previous:
                previous = seq

                yield (
                    b"--frame\r\n"
                    b"Content-Type: image/jpeg\r\n\r\n"
                    + jpeg
                    + b"\r\n"
                )

            await asyncio.sleep(0.10)

    return StreamingResponse(
        frames(),
        media_type=(
            "multipart/x-mixed-replace; boundary=frame"
        ),
        headers={"Cache-Control": "no-store"},
    )


# ============================================================
# NOTIFICACIONES
# ============================================================

@app.post("/api/notifications/test-email")
async def test_email():
    email = db.get_settings().get(
        "notification_email"
    )

    if not email:
        raise HTTPException(
            409,
            "Primero configurá el correo destinatario",
        )

    try:
        await asyncio.to_thread(
            notifications.send_test_email,
            destination=email,
        )
    except Exception as exc:
        raise HTTPException(
            503,
            "No se pudo enviar el email de prueba",
        ) from exc

    return {
        "sent": True,
        "destination": email,
    }


# ============================================================
# WEBSOCKET
# ============================================================

@app.websocket("/ws/live")
async def live(websocket: WebSocket):
    if (gate.blocked or not _local_request(websocket.scope, websocket.headers) or
        not session.authorized(websocket.headers,
            cookie_allowed=websocket.headers.get('origin') in ORIGINS)):
        await websocket.close(code=1008)
        return
    await websocket.accept()

    try:
        while True:
            if gate.blocked:
                await websocket.close(code=1001)
                break
            await websocket.send_json({
                "type": "update",
                "monitoring": runtime.status(),
                "events": db.list_events(limit=20),
                "summary": db.summary(),
            })

            await asyncio.sleep(1)

    except (WebSocketDisconnect, RuntimeError):
        pass


if desktop_mode():
    from fastapi.staticfiles import StaticFiles
    frontend_directory=Path(os.getenv('VISIONWARDEN_FRONTEND_DIR',str(RESOURCE_ROOT/'frontend')))
    app.mount('/', StaticFiles(directory=frontend_directory, html=True), name='desktop-ui')

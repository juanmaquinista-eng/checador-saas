from collections import defaultdict, deque
import asyncio
import logging
import re
from contextlib import asynccontextmanager
from datetime import datetime, timezone
import csv
import io
from pathlib import Path
from zoneinfo import ZoneInfo
from fastapi import FastAPI, Depends, HTTPException, Request, status
from fastapi.responses import FileResponse, StreamingResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from sqlalchemy.orm import Session
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from datetime import timedelta
from app.config import settings
from app.biostar_config import (BioStarConnectionInput, save_connection_settings, runtime_configuration_payload)
from pydantic import BaseModel, Field, ValidationError
from fastapi.concurrency import run_in_threadpool
from app.db import Base, engine, get_db, SessionLocal
from app.models import AppUser, Role, Geofence, Punch, PunchType, SyncStatus, AttendanceAttempt, AuditLog, BioStarEmployee, MobileAccessPolicy, BioStarSyncRun, EventOutbox, Tenant
from app.schemas import LoginIn, UserCreate, UserOut, GeofenceIn, GeofenceOut, PunchIn, TokenOut, MobileAccountProvisionIn, MobileAccessUpdateIn
from app.security import hash_password, verify_password, create_access_token, get_current_user, require_admin, validate_admin_password, ensure_new_password, require_confirmation
from app.credential_policy import ensure_username
from app.account import close_sessions
from app.services import audit, evaluate_punch
from app.biostar import BioStarClient, BioStarError, get_tna_key
from app.biostar_sync import directory_entry, synchronize_directory, source_employee_status
from app.biostar_outbox import (bootstrap_legacy_outbox, process_outbox_cycle, outbox_summary, outbox_item_view, reconcile_item, requeue_item, ACCEPTED, UNCERTAIN, VERIFIED, FAILED, DUPLICATE_REVIEW, QUEUED, RETRY, PROCESSING)
from app.migrations import run_migrations
from app.config import current_tenant
from app.tenancy import ACTING_HEADER, DEFAULT_TENANT_ID, acting_company, set_tenant, tenant_from_bearer, tenant_of
from app.directory import router as directory_router
from app.platform_admin import router as platform_router
from app.schedules import router as schedules_router
from app import report_mail as _report_mail
from app import leader, licensing
from app import privacy as _privacy
from app import legal as _legal
from app import company_signup as _company_signup
from app.observability import CLIENT_IP, REQUEST_ID, configure_logging, new_request_id
from app.scopes import require_staff, allowed_biostar_ids, ensure_in_scope
from app.permissions import require_perm, has_perm, ensure_builtin_roles
from app.licensing import LicenseLimitError
from app.license_codec import LicenseFormatError
from app.gis import search_places, reverse_place, GeocodingError

STATIC_DIR = Path(__file__).parent / "static"
# shortcut: per server, so N servers allow N times more (the account lock in the DB holds); Redis past 2 servers
FAILED_LOGINS: dict[str, deque] = defaultdict(deque)
LOGGER = logging.getLogger("caneit.attendance")

@asynccontextmanager
async def lifespan(application: FastAPI):
    configure_logging()
    Base.metadata.create_all(bind=engine)
    from app.backups import create_backup
    application.state.schema_status = run_migrations(
        engine, backup=lambda: create_backup("pre-migracion"), app_version=licensing.APP_VERSION)
    from app.db import SessionLocal
    db = SessionLocal()
    try:
        migrated = bootstrap_legacy_outbox(db)
        if migrated:
            LOGGER.info("Se crearon %s registros de conciliación para checadas de versiones anteriores.", migrated)
        from app import settings_store
        from app.setup_wizard import mark_legacy_installations
        applied = settings_store.load_overrides(db)
        if applied:
            LOGGER.info("Configuración del panel aplicada (%s valores).", applied)
        existing = db.query(AppUser).filter(AppUser.role == Role.ADMIN, AppUser.tenant_id == DEFAULT_TENANT_ID).first()
        if not existing and not settings.bootstrap_admin_password:
            LOGGER.info("Sin administrador: abre https://localhost:%s/setup en el servidor para terminar la instalación.", settings.https_port)
        elif not existing:
            username = (settings.bootstrap_admin_username or "").strip()
            full_name = (settings.bootstrap_admin_full_name or "Administrador del sistema").strip()[:160]
            if settings.app_env == "production":
                # 0.8.3: in production every way of creating an administrator applies the full policy (common or
                # leaked passwords, user name or name inside, predictable user names), like the setup wizard does.
                from app.credential_policy import username_problems
                from app.security import validate_new_password
                password_errors = username_problems(username) + validate_new_password(settings.bootstrap_admin_password, username, full_name)
            else:
                password_errors = validate_admin_password(settings.bootstrap_admin_password)
            if password_errors:
                requirements = " ".join(password_errors)
                raise RuntimeError(
                    "No se puede crear el administrador inicial. Revisa "
                    "BOOTSTRAP_ADMIN_USERNAME y BOOTSTRAP_ADMIN_PASSWORD: " + requirements
                )
            username = (settings.bootstrap_admin_username or "").strip()
            if len(username) < 3 or len(username) > 80 or not re.fullmatch(r"[A-Za-z0-9_.-]+", username):
                raise RuntimeError("BOOTSTRAP_ADMIN_USERNAME debe tener entre 3 y 80 caracteres y utilizar solo letras, números, punto, guion o guion bajo.")
            username_collision = db.query(AppUser).filter(func.lower(AppUser.username) == username.lower(),
                                                             AppUser.tenant_id == DEFAULT_TENANT_ID).first()
            if username_collision:
                raise RuntimeError("El usuario administrador configurado ya pertenece a otra cuenta. Elige otro BOOTSTRAP_ADMIN_USERNAME.")
            admin = AppUser(
                username=username,
                full_name=(settings.bootstrap_admin_full_name or "Administrador del sistema").strip()[:160],
                password_hash=hash_password(settings.bootstrap_admin_password),
                role=Role.ADMIN,
                active=True,
            )
            db.add(admin)
            db.commit()
        mark_legacy_installations(db)
        ensure_builtin_roles(db)
    finally:
        db.close()

    # Start supervisors even when BioStar X is not configured yet. The admin can
    # save connection settings from the GUI while the server is running; each
    # supervisor reads the shared Settings object on every cycle.
    sync_tasks = [
        asyncio.create_task(periodic_biostar_directory_sync()),
        asyncio.create_task(periodic_biostar_outbox_sync()),
        asyncio.create_task(periodic_biostar_event_sync()),
        asyncio.create_task(periodic_maintenance()),
        asyncio.create_task(periodic_settings_refresh()),
    ]
    try:
        yield
    finally:
        for task in sync_tasks:
            task.cancel()
        for task in sync_tasks:
            try:
                await task
            except asyncio.CancelledError:
                pass
        try:
            leader.release()
        except Exception:  # noqa: BLE001 - the lease then simply expires
            LOGGER.warning("No se pudo liberar el turno de tareas programadas; otro servidor lo tomará al vencer.")


def _biostar_companies() -> list[int]:
    """Active companies the platform switched BioStar X on for; each one has its own connection."""
    with SessionLocal() as db:
        return [tid for (tid,) in db.query(Tenant.id).filter(Tenant.biostar_enabled.is_(True), Tenant.active.is_(True))]


async def _for_each_biostar_company(work) -> None:
    """Run ``work(db)`` once per company, with that company's settings and data, one failure not stopping the rest."""
    if not await asyncio.to_thread(leader.is_leader):
        return
    for tid in _biostar_companies():
        token = current_tenant.set(tid)
        db = SessionLocal()
        set_tenant(db, tid)
        try:
            await work(db)
        except Exception:
            LOGGER.exception("Error en el trabajo de BioStar X de la empresa %s.", tid)
            db.rollback()
        finally:
            db.close()
            current_tenant.reset(token)


def _biostar_configured() -> bool:
    return bool(settings.biostar_base_url and settings.biostar_username and settings.biostar_password)


async def periodic_biostar_directory_sync():
    """Periodic, read-only sync per company; reacts to connection settings changed in the GUI."""
    next_runs: dict[int, tuple] = {}  # company -> (settings signature, loop time of its next run)

    async def tick(db: Session):
        tid = tenant_of(db)
        if not (settings.biostar_user_sync_enabled and _biostar_configured()):
            next_runs.pop(tid, None)
            return
        now = asyncio.get_running_loop().time()
        interval = settings.biostar_user_sync_interval_minutes * 60
        signature = (settings.biostar_base_url, settings.biostar_username, settings.biostar_user_sync_enabled, interval)
        if tid not in next_runs or next_runs[tid][0] != signature:
            next_runs[tid] = (signature, now + interval)
        if now < next_runs[tid][1]:
            return
        next_runs[tid] = (signature, now + interval)
        result = await synchronize_directory(db, actor_id=None, trigger="scheduled")
        LOGGER.info("Directorio BioStar X de la empresa %s sincronizado: %s", tid, result)

    while True:
        await asyncio.sleep(2)
        await _for_each_biostar_company(tick)


async def periodic_biostar_outbox_sync():
    """Persistent queue worker per company; it activates after the company's connection settings are saved."""
    async def tick(db: Session):
        if _biostar_configured() and settings.biostar_virtual_device_id:
            result = await process_outbox_cycle(db)
            if any(result.values()):
                LOGGER.info("Cola BioStar X de la empresa %s procesada: %s", tenant_of(db), result)

    while True:
        await _for_each_biostar_company(tick)
        await asyncio.sleep(settings.biostar_outbox_interval_seconds)


async def periodic_biostar_event_sync():
    """Incremental read of BioStar X events (physical readers + mobile) for reports, per company."""
    from app.biostar_events import synchronize_events

    async def tick(db: Session):
        if settings.biostar_event_sync_enabled and _biostar_configured():
            result = await synchronize_events(db)
            if result.get("stored"):
                LOGGER.info("Eventos BioStar X de la empresa %s leídos: %s", tenant_of(db), result)

    await asyncio.sleep(10)
    while True:
        await _for_each_biostar_company(tick)
        await asyncio.sleep(max(1, settings.biostar_event_sync_interval_minutes) * 60)


FULL_BACKUP_STATUS: dict[str, object] = {}


async def _daily_full_backup() -> None:
    """0.7.2: with a backup password configured, the daily backup is also a complete, encrypted package."""
    from app.full_backup import copy_to_external, create_full_backup
    if not settings.backup_password:
        return
    now = datetime.now(timezone.utc).isoformat()
    try:
        info = await asyncio.to_thread(create_full_backup, settings.backup_password, "diario")
        FULL_BACKUP_STATUS.update(last_ok=now, last_file=info["file"], last_error=None)
        LOGGER.info("Respaldo completo diario creado: %s", info["file"])
        try:
            copied = await asyncio.to_thread(copy_to_external, Path(info["path"]))
            if copied:
                FULL_BACKUP_STATUS.update(last_copy=copied, copy_error=None)
                from app.observability import FULL_COPY_STATUS
                FULL_COPY_STATUS.update(last=now)
        except Exception as exc:  # noqa: BLE001 - network share unavailable, permissions…
            FULL_BACKUP_STATUS.update(copy_error=f"{type(exc).__name__}: {exc}"[:300], copy_error_at=now)
            LOGGER.error("No se pudo copiar el respaldo completo a la carpeta externa: %s", exc)
    except Exception as exc:  # noqa: BLE001
        FULL_BACKUP_STATUS.update(last_error=f"{type(exc).__name__}: {exc}"[:300], last_error_at=now)
        LOGGER.error("Falló el respaldo completo diario: %s", exc)


async def daily_backup_step() -> None:
    """0.9.2: the daily backup is always the encrypted full one; no unencrypted copies (external audit 2.3).
    (0.9.1 skipped the encrypted daily backup by mistake once a password was set: fixed here, with a test.)"""
    from app.backups import prune_backups
    if not settings.backup_enabled:
        return
    if settings.backup_password:
        await _daily_full_backup()
    else:
        FULL_BACKUP_STATUS.update(last_error="Sin contraseña de respaldos: no se creó el respaldo diario.",
                                  last_error_at=datetime.now(timezone.utc).isoformat())
        LOGGER.error("No se creó el respaldo diario: falta la contraseña de respaldos (Sistema → Respaldos).")
    prune_backups()


async def periodic_settings_refresh():
    """Every server: pick up the settings another server saved (a company's rules, the platform's mail…)."""
    from app import settings_store
    while True:
        await asyncio.sleep(15)
        try:
            await asyncio.to_thread(settings_store.refresh_if_changed)
        except Exception:  # noqa: BLE001 - try again on the next round
            LOGGER.exception("No se pudo releer la configuración guardada.")


async def periodic_maintenance():
    """Health checks + alerts every 5 min; daily backup, pruning and privacy retention."""
    from app.observability import health_report, send_alerts
    await asyncio.sleep(30)
    last_daily = None
    while True:
        if not await asyncio.to_thread(leader.is_leader):
            await asyncio.sleep(leader.RENEW)  # another server runs alerts, backups, retention and report e-mails
            continue
        db = SessionLocal()
        try:
            await send_alerts(await health_report(db))
            local_now = datetime.now(ZoneInfo(settings.app_timezone))
            if local_now.hour == settings.backup_hour and last_daily != local_now.date():
                last_daily = local_now.date()
                await daily_backup_step()
                LOGGER.info("Retención de privacidad: %s", await asyncio.to_thread(_privacy.apply_retention_all_companies))
                from app.security import prune_revoked
                prune_revoked(db)
        except Exception:
            LOGGER.exception("Error en mantenimiento periódico.")
            db.rollback()
        finally:
            db.close()
        await _report_mail.send_due()
        await asyncio.sleep(300)


app = FastAPI(
    title=settings.app_name,
    version=licensing.APP_VERSION,
    docs_url=None if settings.app_env == "production" else "/api/docs",
    redoc_url=None,
    lifespan=lifespan,
)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
from app.netpolicy import BodyLimit  # noqa: E402
app.add_middleware(BodyLimit)


@app.exception_handler(IntegrityError)
async def _taken_email(request: Request, exc: IntegrityError):
    """Two requests saved the same panel e-mail at the same instant: the database kept one, the other gets a 409."""
    from app.migrations import PANEL_EMAIL_INDEX
    if PANEL_EMAIL_INDEX not in str(exc.orig):
        raise exc
    return JSONResponse(status_code=409, content={"detail": "Ese correo ya lo usa otra cuenta del panel."})
from app.setup_wizard import router as setup_router, setup_completed  # noqa: E402
from app.system_admin import router as system_router  # noqa: E402
from app import account as _account  # noqa: E402
from app.users_admin import router as access_router, log_router as security_log_router  # noqa: E402
app.include_router(setup_router)
app.include_router(system_router)
app.include_router(_account.router)
app.include_router(access_router)
app.include_router(security_log_router)
app.include_router(directory_router)
app.include_router(platform_router)
app.include_router(schedules_router)
app.include_router(_report_mail.router)
app.include_router(_legal.router)
app.include_router(_company_signup.router)


from app.netpolicy import (_on_local_listener, _loopback, PROXY_MARKS, client_ip, _is_https, TUNNEL_PREFIXES,  # noqa: E402
                           TUNNEL_EXACT, _via_tunnel, _public_client, _tunnel_path_allowed, internet_blocked)


def _tile_origin() -> str:
    from urllib.parse import urlsplit
    parts = urlsplit(settings.gis_tile_url.replace("{s}", "a"))
    host = parts.netloc.replace("a.", "*.", 1) if "{s}" in settings.gis_tile_url else parts.netloc
    return f"{parts.scheme}://{host}" if parts.scheme == "https" and host else ""


@app.middleware("http")
async def security_headers(request: Request, call_next):
    request_id = new_request_id(request.headers.get("x-request-id"))
    token = REQUEST_ID.set(request_id)
    ip_token = CLIENT_IP.set(client_ip(request))
    tid = tenant_from_bearer(request.headers.get("authorization"))
    tenant_token = current_tenant.set(acting_company(request.url.path, request.headers.get(ACTING_HEADER), tid) or tid)
    try:
        response = await _security_headers(request, call_next)
    finally:
        REQUEST_ID.reset(token)
        CLIENT_IP.reset(ip_token)
        current_tenant.reset(tenant_token)
    response.headers["X-Request-ID"] = request_id
    return response


# 1.0.0 (SaaS): server, license, backups and the BioStar X connection belong to the platform (the principal company).
# A company's own BioStar X is guarded by permissions instead: configuring it needs «integration.edit» (platform only),
# seeing and syncing it needs the permissions the platform grants when it switches BioStar X on for the company.
PLATFORM_PATHS = ("/api/admin/system/", "/api/admin/license", "/api/admin/platform")
COMPANY_SYSTEM_PATHS = ("/api/admin/system/settings",)  # filtered per company in settings_store


def _platform_only(path: str) -> bool:
    return path.startswith(PLATFORM_PATHS) and not path.startswith(COMPANY_SYSTEM_PATHS)


async def _security_headers(request: Request, call_next):
    # In production, browser/API traffic must arrive through Caddy over TLS.
    # The local health endpoint is the only intentional plain-HTTP exception,
    # because the Windows service manager uses it for readiness checks.
    if settings.app_env == "production" and not _is_https(request) and request.url.path != "/api/health":
        response = JSONResponse(
            status_code=426,
            content={"detail": "HTTPS es obligatorio. Utiliza la dirección segura configurada en CANE-IT."},
            headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
        )
        return response

    if _platform_only(request.url.path) and tenant_from_bearer(request.headers.get("authorization")) not in (None, DEFAULT_TENANT_ID):
        return JSONResponse(status_code=403, content={"detail": "Esta sección la administra el proveedor del servicio."},
                            headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})

    if internet_blocked(request):
        # «Por internet, solo la app»: from the internet only the phone API and the activation page answer.
        return JSONResponse(status_code=404, content={"detail": "No disponible desde internet."},
                            headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers["Permissions-Policy"] = "geolocation=(self), camera=(), microphone=()"
    # 0.7.2: Leaflet ships with CANE-IT (no CDN). The only external origin left is the map tile server, and
    # only while online maps are on.
    tiles = _tile_origin() if settings.gis_online_maps else ""
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
        f"img-src 'self' data: blob:{(' ' + tiles) if tiles else ''}; connect-src 'self'; "
        "font-src 'self'; object-src 'none'; base-uri 'self'; frame-ancestors 'none'"
    )
    response.headers["Cache-Control"] = "no-store"
    # Uvicorn trusts proxy headers only from 127.0.0.1. Emit HSTS on the
    # validated HTTPS request; never cache a plaintext health-check response.
    if settings.app_env == "production" and _is_https(request):
        response.headers["Strict-Transport-Security"] = "max-age=31536000"
    return response



@app.get("/", include_in_schema=False)
def index(db: Session = Depends(get_db)):
    if not setup_completed(db):
        from fastapi.responses import RedirectResponse
        return RedirectResponse("/setup", status_code=303)
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/api/gis/config")
def gis_config(_: AppUser = Depends(get_current_user)):
    return {
        "tile_url": settings.gis_tile_url if settings.gis_online_maps else None,
        "online_maps": settings.gis_online_maps,
        "geocoding_enabled": settings.gis_geocoding_enabled,
        "provider": "OpenStreetMap / Nominatim",
        "attribution": "© OpenStreetMap contributors",
        "attribution_url": "https://www.openstreetmap.org/copyright",
        "issue_url": "https://www.openstreetmap.org/fixthemap",
    }


@app.get("/api/admin/gis/search")
def gis_search(q: str, limit: int = 6, _: AppUser = Depends(require_perm("geofences.view")), db: Session = Depends(get_db)):
    try:
        return search_places(db, q, limit)
    except GeocodingError as exc:
        message = str(exc)
        code = 503 if "deshabilitada" in message or "no respondió" in message else 422
        raise HTTPException(code, message)


@app.get("/api/admin/gis/reverse")
def gis_reverse(lat: float, lon: float, _: AppUser = Depends(require_perm("geofences.view")), db: Session = Depends(get_db)):
    try:
        return reverse_place(db, lat, lon)
    except GeocodingError as exc:
        message = str(exc)
        code = 503 if "deshabilitada" in message or "no respondió" in message else 422
        raise HTTPException(code, message)


@app.get("/api/admin/gis/activity")
def gis_activity(geofence_id: int | None = None, employee_id: int | None = None, days: int = 7, limit: int = 250,
                staff: AppUser = Depends(require_perm("punches.view")), db: Session = Depends(get_db)):
    days = max(1, min(days, 31))
    limit = max(1, min(limit, 500))
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    query = db.query(Punch).filter(Punch.recorded_at >= cutoff).order_by(Punch.recorded_at.desc())
    if geofence_id is not None:
        query = query.filter(Punch.geofence_id == geofence_id)
    if employee_id is not None:
        query = query.filter(Punch.employee_id == employee_id)
    allowed = allowed_biostar_ids(db, staff)  # 0.9.1: a supervisor sees only the assigned staff on the map
    if allowed is not None:
        query = query.join(AppUser, AppUser.id == Punch.employee_id).filter(AppUser.biostar_user_id.in_(allowed or {"__none__"}))
    rows = query.limit(limit).all()
    return [{
        "id": row.id,
        "employee_id": row.employee_id,
        "employee_name": row.employee.full_name if row.employee else "Empleado",
        "punch_type": row.punch_type.value,
        "recorded_at": (row.recorded_at.replace(tzinfo=timezone.utc) if row.recorded_at.tzinfo is None else row.recorded_at).astimezone(timezone.utc).isoformat().replace("+00:00", "Z"),
        "latitude": row.latitude,
        "longitude": row.longitude,
        "geofence_id": row.geofence_id,
        "geofence_name": row.geofence.name if row.geofence else str(row.geofence_id),
        "accuracy_m": row.accuracy_m,
        "distance_m": row.distance_m,
    } for row in rows]


@app.get("/caneit-ca.crt", include_in_schema=False)
def local_ca_certificate(request: Request):
    """0.9.1: on the company network, staff computers download the panel's root certificate from here."""
    if _public_client(request):
        raise HTTPException(404, "No disponible.")
    from app import tls
    tls.ensure_local_ca()
    return FileResponse(tls.ca_paths()[0], filename="CANE-IT-certificado-raiz.crt", media_type="application/x-x509-ca-cert")


@app.get("/api/health")
def health(request: Request):
    if _public_client(request):
        return {"status": "ok"}  # 0.9.1: no version or configuration details for the internet
    return {"status": "ok", "version": licensing.APP_VERSION, "biostar_sync_enabled": settings.biostar_sync_enabled, "biostar_user_sync_enabled": settings.biostar_user_sync_enabled}


def _rate_limit(request: Request, bucket: str, limit: int, window: int = 900, record: bool = True) -> str:
    """Per-IP limit for the public sign-in and recovery endpoints."""
    key = f"{bucket}:{client_ip(request) or 'unknown'}"
    now = datetime.now(timezone.utc).timestamp()
    attempts = FAILED_LOGINS[key]
    while attempts and now - attempts[0] > window:
        attempts.popleft()
    if len(attempts) >= limit:
        raise HTTPException(status_code=429, detail="Demasiados intentos desde este equipo. Inténtalo de nuevo en 15 minutos.")
    if record:
        attempts.append(now)
    if len(FAILED_LOGINS) > 20000:  # forget idle addresses so many different IPs can't grow the table without limit
        for stale in [k for k, w in FAILED_LOGINS.items() if not w or now - w[-1] > window]:
            FAILED_LOGINS.pop(stale, None)
    return key


def _count_failures(request: Request, bucket: str, limit: int, action):
    """Only failed attempts count for sign-in (many people may share one office IP)."""
    key = _rate_limit(request, bucket, limit, record=False)
    try:
        return action()
    except HTTPException as exc:
        if exc.status_code in (401, 423):
            FAILED_LOGINS[key].append(datetime.now(timezone.utc).timestamp())
        raise


@app.post("/api/auth/login")
def login(payload: _account.LoginIn, request: Request, db: Session = Depends(get_db)):
    return _count_failures(request, "login", 20, lambda: _account.login(payload, db))


@app.post("/api/auth/login/mfa")
def login_mfa(payload: _account.MfaIn, request: Request, db: Session = Depends(get_db)):
    return _count_failures(request, "mfa", 20, lambda: _account.login_mfa(payload, db))


@app.post("/api/auth/reset/totp")
async def reset_with_totp(payload: _account.ResetTotpIn, request: Request, db: Session = Depends(get_db)):
    from app.setup_wizard import is_local_request
    _rate_limit(request, "reset-totp", 10)
    result = await run_in_threadpool(_account.reset_totp, payload, db, local=is_local_request(request))
    user = _account.find_user(db, payload.username)
    if user:
        await _account._notify_reset(user, "con el código de la app, en el servidor")
    return result


@app.post("/api/auth/reset/email")
async def reset_with_email(payload: _account.ResetEmailIn, request: Request, db: Session = Depends(get_db)):
    _rate_limit(request, "reset-email", 5)
    return await _account.reset_email(payload, db)


@app.post("/api/auth/reset/email/confirm")
async def reset_email_confirm(payload: _account.ResetEmailConfirmIn, request: Request, db: Session = Depends(get_db)):
    _rate_limit(request, "reset-confirm", 10)
    result = await run_in_threadpool(_account.reset_email_confirm, payload, db)
    from app.models import PasswordResetToken
    row = db.query(PasswordResetToken).filter(PasswordResetToken.token_hash == _account._token_hash(payload.token)).first()
    user = db.get(AppUser, row.app_user_id) if row else None
    if user:
        await _account._notify_reset(user, "con el enlace enviado por correo")
    return result


@app.post("/api/auth/reset/request")
async def reset_request_admin(payload: _account.ResetRequestIn, request: Request, db: Session = Depends(get_db)):
    _rate_limit(request, "reset-request", 5)
    return await _account.reset_request(payload, client_ip(request), db)


@app.get("/api/auth/reset/options")
def reset_options():
    from app.notify import smtp_configured
    return {"email": smtp_configured()}


@app.get("/api/dashboard")
def dashboard(user: AppUser = Depends(get_current_user), db: Session = Depends(get_db)):
    today = datetime.now(timezone.utc).astimezone(ZoneInfo(settings.app_timezone)).date()
    query = db.query(Punch)
    allowed = allowed_biostar_ids(db, user) if user.role == Role.SUPERVISOR else None
    if user.role != Role.EMPLOYEE and not has_perm(db, user, "dashboard.view"):
        raise HTTPException(403, "Tu rol no incluye el resumen.")
    if user.role == Role.EMPLOYEE:
        query = query.filter(Punch.employee_id == user.id)
    elif allowed is not None:
        query = query.join(AppUser, AppUser.id == Punch.employee_id).filter(AppUser.biostar_user_id.in_(allowed or {"__none__"}))
    punches = query.all()
    count_today = sum(1 for p in punches if (p.recorded_at.replace(tzinfo=timezone.utc) if p.recorded_at.tzinfo is None else p.recorded_at).astimezone(ZoneInfo(settings.app_timezone)).date() == today)
    pending = sum(1 for p in punches if p.sync_status in (SyncStatus.PENDING, SyncStatus.FAILED, SyncStatus.UNCERTAIN))
    if user.role == Role.EMPLOYEE:
        return {"today_punches": count_today, "total_punches": len(punches), "pending_sync": pending}
    return {
        "employees": (db.query(AppUser).filter(AppUser.role == Role.EMPLOYEE, AppUser.active.is_(True)).count() if allowed is None
                      else db.query(AppUser).filter(AppUser.role == Role.EMPLOYEE, AppUser.active.is_(True), AppUser.biostar_user_id.in_(allowed or {"__none__"})).count()),
        "active_geofences": db.query(Geofence).filter(Geofence.active.is_(True)).count(),
        "today_punches": count_today,
        "pending_sync": pending,
        "recent_punches": len(punches),
    }


@app.get("/api/admin/users", response_model=list[UserOut])
def list_users(_: AppUser = Depends(require_perm("geofences.view", "users.view", any_of=True)), db: Session = Depends(get_db)):
    return db.query(AppUser).order_by(AppUser.full_name).all()


def _iso(value):
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _effective_mobile_access_status(employee: BioStarEmployee, local_user: AppUser | None, policy: MobileAccessPolicy | None, active_fence_ids: set[int]) -> str:
    if not local_user:
        return "no_account"
    if not local_user.active:
        return "account_suspended"
    source_status = source_employee_status(employee)
    if source_status != "active":
        return f"source_{source_status}"
    if not policy or not policy.enabled:
        return "not_enabled"
    now = datetime.now(timezone.utc)
    valid_from = policy.valid_from
    valid_until = policy.valid_until
    if valid_from and valid_from.tzinfo is None:
        valid_from = valid_from.replace(tzinfo=timezone.utc)
    if valid_until and valid_until.tzinfo is None:
        valid_until = valid_until.replace(tzinfo=timezone.utc)
    if valid_from and now < valid_from:
        return "pending"
    if valid_until and now >= valid_until:
        return "policy_expired"
    if not policy.allowed_geofence_ids:
        return "no_geofences"
    if not any(fence_id in active_fence_ids for fence_id in policy.allowed_geofence_ids):
        return "no_active_geofences"
    return "authorized"


def _employee_directory_row(employee: BioStarEmployee, local_user: AppUser | None, policy: MobileAccessPolicy | None, active_fences: dict[int, Geofence],
                            app_info: dict | None = None):
    fence_names = []
    if policy and policy.allowed_geofence_ids:
        fence_names = [active_fences[fence_id].name for fence_id in policy.allowed_geofence_ids if fence_id in active_fences]
    status_value = source_employee_status(employee)
    access_status = _effective_mobile_access_status(employee, local_user, policy, set(active_fences))
    return {
        "biostar_user_id": employee.biostar_user_id,
        "source": employee.source,
        "group_id": employee.group_id,
        "schedule": employee.schedule,
        "name": employee.name,
        "email": employee.email,
        "department": employee.department,
        "title": employee.title,
        "user_group_id": employee.user_group_id,
        "user_group_name": employee.user_group_name,
        "operator_level": employee.operator_level,
        "biostar_disabled": employee.disabled,
        "biostar_expired": employee.expired,
        "source_status": status_value,
        "start_datetime": employee.start_datetime,
        "expiry_datetime": employee.expiry_datetime,
        "synced_at": _iso(employee.synced_at),
        "mobile_account": None if not local_user else {
            "id": local_user.id,
            "username": local_user.username,
            "active": local_user.active,
            # 0.9.0: invitation (QR) and the phone that is using the app
            "invitation": (app_info or {}).get("invitation"),
            "device": (app_info or {}).get("device"),
        },
        "mobile_access_status": access_status,
        "mobile_access": None if not policy else {
            "enabled": policy.enabled,
            "allowed_punch_types": list(policy.allowed_punch_types or []),
            "allowed_geofence_ids": list(policy.allowed_geofence_ids or []),
            "geofence_names": fence_names,
            "valid_from": _iso(policy.valid_from),
            "valid_until": _iso(policy.valid_until),
        },
    }


def _validate_policy_geofences(db: Session, geofence_ids: list[int], enabled: bool, app_user_id: int | None = None):
    if enabled and not geofence_ids:
        raise HTTPException(422, "Asigna al menos una geocerca para habilitar checadas móviles.")
    if geofence_ids:
        fences = db.query(Geofence).filter(Geofence.id.in_(geofence_ids), Geofence.active.is_(True)).all()
        found = {f.id for f in fences}
        missing = sorted(set(geofence_ids) - found)
        if missing:
            raise HTTPException(422, f"Estas geocercas no existen o están inactivas: {missing}.")
        if app_user_id is not None:
            restricted = [f.name for f in fences if f.allowed_user_ids and app_user_id not in f.allowed_user_ids]
            if restricted:
                raise HTTPException(422, f"El empleado no está incluido en las restricciones de estas geocercas: {', '.join(restricted)}.")


def _app_status_map(db: Session) -> dict[int, dict]:
    """Latest invitation and active phone per mobile account, in two queries."""
    from app.models import MobileEnrollment, MobileSession
    from app.mobile_enroll import enrollment_status
    info: dict[int, dict] = {}
    for row in db.query(MobileEnrollment).order_by(MobileEnrollment.created_at.desc(), MobileEnrollment.id.desc()).all():
        info.setdefault(row.app_user_id, {}).setdefault("invitation", enrollment_status(row))
    now = datetime.now(timezone.utc)
    for row in db.query(MobileSession).filter(MobileSession.revoked_at.is_(None)).order_by(MobileSession.last_used_at.desc()).all():
        expires = row.expires_at.replace(tzinfo=timezone.utc) if row.expires_at.tzinfo is None else row.expires_at
        if expires <= now:
            continue
        last = row.last_used_at.replace(tzinfo=timezone.utc) if row.last_used_at.tzinfo is None else row.last_used_at
        info.setdefault(row.app_user_id, {}).setdefault("device", {"name": row.device_name, "platform": row.platform,
                                                                   "app_version": row.app_version, "last_used_at": last.isoformat()})
    return info


@app.get("/api/admin/biostar/employees")
def list_biostar_employees(q: str = "", account_status: str = "all", staff: AppUser = Depends(require_perm("employees.view")), db: Session = Depends(get_db)):
    query = db.query(BioStarEmployee)
    allowed = allowed_biostar_ids(db, staff)
    if allowed is not None:
        query = query.filter(BioStarEmployee.biostar_user_id.in_(allowed or {"__none__"}))
    if q.strip():
        term = f"%{q.strip().lower()}%"
        query = query.filter(
            (func.lower(BioStarEmployee.name).like(term)) |
            (func.lower(BioStarEmployee.biostar_user_id).like(term)) |
            (func.lower(func.coalesce(BioStarEmployee.department, "")).like(term)) |
            (func.lower(func.coalesce(BioStarEmployee.email, "")).like(term))
        )
    employees = query.order_by(BioStarEmployee.name).limit(1000).all()
    local_users = {u.biostar_user_id: u for u in db.query(AppUser).filter(AppUser.biostar_user_id.is_not(None)).all()}
    policies = {p.app_user_id: p for p in db.query(MobileAccessPolicy).all()}
    active_fences = {f.id: f for f in db.query(Geofence).filter(Geofence.active.is_(True)).all()}
    app_info = _app_status_map(db)
    output = []
    for employee in employees:
        local_user = local_users.get(employee.biostar_user_id)
        policy = policies.get(local_user.id) if local_user else None
        row = _employee_directory_row(employee, local_user, policy, active_fences, app_info.get(local_user.id) if local_user else None)
        account = row["mobile_account"]
        access = row["mobile_access"]
        if account_status == "linked" and not account:
            continue
        if account_status == "unlinked" and account:
            continue
        if account_status == "enabled" and row["mobile_access_status"] != "authorized":
            continue
        if account_status == "disabled" and row["source_status"] == "active":
            continue
        output.append(row)
    return output


@app.post("/api/admin/biostar/sync")
async def sync_biostar_employees(admin: AppUser = Depends(require_perm("employees.sync")), db: Session = Depends(get_db)):
    if not (settings.biostar_base_url and settings.biostar_username and settings.biostar_password):
        raise HTTPException(400, "Configura primero la conexión con BioStar X (Integración BioStar X).")
    try:
        result = await synchronize_directory(db, actor_id=admin.id, trigger="manual")
        return result
    except BioStarError as exc:
        raise HTTPException(502, str(exc))


@app.get("/api/admin/biostar/pending-removals")
def get_pending_removals(_: AppUser = Depends(require_perm("employees.view")), db: Session = Depends(get_db)):
    from app.biostar_sync import pending_removals
    return {"pending": pending_removals(db)}


@app.post("/api/admin/biostar/pending-removals/confirm")
def confirm_removals(admin: AppUser = Depends(require_perm("employees.sync")), db: Session = Depends(get_db)):
    from app.biostar_sync import confirm_pending_removals
    return confirm_pending_removals(db, actor_id=admin.id)


@app.delete("/api/admin/biostar/pending-removals")
def discard_removals(admin: AppUser = Depends(require_perm("employees.sync")), db: Session = Depends(get_db)):
    from app.biostar_sync import discard_pending_removals
    discard_pending_removals(db, actor_id=admin.id)
    return {"pending": None}


@app.get("/api/admin/biostar/sync-runs")
def list_biostar_sync_runs(limit: int = 20, _: AppUser = Depends(require_perm("employees.view")), db: Session = Depends(get_db)):
    rows = db.query(BioStarSyncRun).order_by(BioStarSyncRun.started_at.desc()).limit(max(1, min(limit, 100))).all()
    return [{
        "id": row.id, "trigger": row.trigger, "status": row.status, "total": row.total,
        "created": row.created_count, "updated": row.updated_count, "unchanged": row.unchanged_count,
        "skipped": row.skipped_count, "error_message": row.error_message,
        "started_at": _iso(row.started_at), "finished_at": _iso(row.finished_at),
    } for row in rows]


@app.post("/api/admin/biostar/employees/{biostar_user_id}/mobile-account", status_code=201)
async def provision_mobile_account(biostar_user_id: str, payload: MobileAccountProvisionIn, admin: AppUser = Depends(require_perm("employees.create")), db: Session = Depends(get_db)):
    ensure_in_scope(db, admin, biostar_user_id, manage=True, permission="employees.create")
    source = directory_entry(db, biostar_user_id)
    if not source:
        raise HTTPException(404, "El empleado no está en el directorio local. Ejecuta primero la sincronización con BioStar X.")
    existing_link = db.query(AppUser).filter(AppUser.biostar_user_id == biostar_user_id).first()
    if existing_link:
        raise HTTPException(409, f"Este empleado ya tiene una cuenta móvil asociada: {existing_link.username}.")
    if db.query(AppUser).filter(func.lower(AppUser.username) == payload.username.lower()).first():
        raise HTTPException(409, "Ese nombre de usuario ya está ocupado.")
    ensure_username(payload.username)
    if payload.password:
        ensure_new_password(payload.password, payload.username, source.name)
    if payload.enabled and source_employee_status(source) != "active":
        raise HTTPException(409, "BioStar X indica que este empleado está deshabilitado, vencido o aún no vigente.")
    if payload.enabled:
        try:
            licensing.ensure_seat_available(db)
        except LicenseLimitError as exc:
            raise HTTPException(409, str(exc))
    import secrets as _secrets
    user = AppUser(
        username=payload.username, full_name=source.name,
        # 0.9.0: without a password the employee signs in only by activating the app with the QR code.
        password_hash=hash_password(payload.password or _secrets.token_urlsafe(32)), role=Role.EMPLOYEE,
        biostar_user_id=source.biostar_user_id, active=True,
    )
    db.add(user)
    db.flush()
    _validate_policy_geofences(db, payload.allowed_geofence_ids, payload.enabled, user.id)
    policy = MobileAccessPolicy(
        app_user_id=user.id, enabled=payload.enabled,
        allowed_punch_types=[item.value for item in payload.allowed_punch_types],
        allowed_geofence_ids=payload.allowed_geofence_ids,
        valid_from=payload.valid_from, valid_until=payload.valid_until,
    )
    db.add(policy)
    audit(db, admin.id, "mobile_account.provisioned", "app_user", str(user.id), f"biostar_user_id={biostar_user_id}; enabled={payload.enabled}; password={'sí' if payload.password else 'no (solo QR)'}")
    db.commit()
    result = {"id": user.id, "username": user.username, "full_name": user.full_name, "mobile_access_enabled": policy.enabled, "invitation": None}
    if payload.send_invitation:
        from app import mobile_enroll
        if mobile_enroll.public_url():
            result["invitation"] = await mobile_enroll.invite(db, user, admin, send_email=True)
        else:
            result["invitation_skipped"] = "Configura la dirección para la app en Sistema → Red y acceso remoto para enviar la invitación."
    return result


@app.put("/api/admin/biostar/employees/{biostar_user_id}/mobile-access")
def update_mobile_access(biostar_user_id: str, payload: MobileAccessUpdateIn, admin: AppUser = Depends(require_perm("employees.edit")), db: Session = Depends(get_db)):
    ensure_in_scope(db, admin, biostar_user_id, manage=True)
    source = directory_entry(db, biostar_user_id)
    if not source:
        raise HTTPException(404, "El empleado no está sincronizado desde BioStar X.")
    user = db.query(AppUser).filter(AppUser.biostar_user_id == biostar_user_id, AppUser.role == Role.EMPLOYEE).first()
    if not user:
        raise HTTPException(404, "El empleado todavía no tiene una cuenta móvil. Créala primero.")
    if payload.enabled and source_employee_status(source) != "active":
        raise HTTPException(409, "No se puede habilitar: la cuenta de origen en BioStar X no está vigente y activa.")
    _validate_policy_geofences(db, payload.allowed_geofence_ids, payload.enabled, user.id)
    policy = db.query(MobileAccessPolicy).filter(MobileAccessPolicy.app_user_id == user.id).first()
    was_enabled = bool(policy and policy.enabled)
    if payload.enabled and not (policy and policy.enabled and user.active):
        try:
            licensing.ensure_seat_available(db)
        except LicenseLimitError as exc:
            raise HTTPException(409, str(exc))
    if not policy:
        policy = MobileAccessPolicy(app_user_id=user.id)
        db.add(policy)
    policy.enabled = payload.enabled
    policy.allowed_punch_types = [item.value for item in payload.allowed_punch_types]
    policy.allowed_geofence_ids = payload.allowed_geofence_ids
    policy.valid_from = payload.valid_from
    policy.valid_until = payload.valid_until
    if payload.new_password:
        ensure_new_password(payload.new_password, user.username, user.full_name)
        user.password_hash = hash_password(payload.new_password)
    closed = 0
    if payload.new_password or (was_enabled and not payload.enabled):
        # 0.7.2: a new password or a suspension ends every phone session right away (same transaction).
        closed = close_sessions(user, "password_changed" if payload.new_password else "access_suspended")
    audit(db, admin.id, "mobile_access.updated", "app_user", str(user.id), f"biostar_user_id={biostar_user_id}; enabled={payload.enabled}; geofences={payload.allowed_geofence_ids}; punch_types={policy.allowed_punch_types}; password_reset={bool(payload.new_password)}; sessions_closed={closed}")
    db.commit()
    return {"app_user_id": user.id, "sessions_closed": closed, "username": user.username, "enabled": policy.enabled, "allowed_punch_types": policy.allowed_punch_types, "allowed_geofence_ids": policy.allowed_geofence_ids, "password_changed": bool(payload.new_password)}


@app.post("/api/admin/users", response_model=UserOut, status_code=201, dependencies=[Depends(require_confirmation)])
def create_user(payload: UserCreate, admin: AppUser = Depends(require_admin), db: Session = Depends(get_db)):
    """Create staff accounts only (administrators / supervisors).

    Employees are never created here: BioStar X is the single source of truth,
    so employee accounts are provisioned exclusively from the synchronized
    directory via /api/admin/biostar/employees/{id}/mobile-account.
    """
    if payload.role == Role.EMPLOYEE or payload.biostar_user_id:
        raise HTTPException(409, "Los empleados se dan de alta únicamente desde el directorio sincronizado de BioStar X (Directorio BioStar X → Crear cuenta móvil).")
    if db.query(AppUser).filter(func.lower(AppUser.username) == payload.username.lower()).first():
        raise HTTPException(409, "Ese nombre de usuario ya existe.")
    ensure_username(payload.username)
    ensure_new_password(payload.password, payload.username, payload.full_name)
    user = AppUser(username=payload.username, full_name=payload.full_name, password_hash=hash_password(payload.password), role=payload.role, biostar_user_id=None)
    db.add(user)
    db.flush()
    audit(db, admin.id, "user.created", "user", str(user.id), f"username={user.username}; role={user.role.value}")
    db.commit()
    db.refresh(user)
    return user


@app.patch("/api/admin/users/{user_id}/active")
def set_user_active(user_id: int, active: bool, admin: AppUser = Depends(require_staff), db: Session = Depends(get_db)):
    target = db.get(AppUser, user_id)
    if not target:
        raise HTTPException(404, "Empleado no encontrado.")
    if target.id == admin.id:
        raise HTTPException(400, "No puedes desactivar tu propia cuenta.")
    if target.role == Role.EMPLOYEE:
        ensure_in_scope(db, admin, target.biostar_user_id, manage=True)
    elif target.role == Role.ADMIN and admin.role != Role.ADMIN:
        raise HTTPException(403, "Solo un administrador puede modificar cuentas de administrador.")
    elif not has_perm(db, admin, "users.delete"):
        raise HTTPException(403, "Tu rol no puede activar o desactivar usuarios del panel.")
    elif target.role == Role.ADMIN and not active and db.query(AppUser).filter(AppUser.role == Role.ADMIN, AppUser.active.is_(True)).count() <= 1:
        raise HTTPException(409, "Debe quedar al menos un administrador activo.")
    if active and not target.active and target.role == Role.EMPLOYEE:
        policy = db.query(MobileAccessPolicy).filter(MobileAccessPolicy.app_user_id == target.id).first()
        if policy and policy.enabled:
            try:
                licensing.ensure_seat_available(db)
            except LicenseLimitError as exc:
                raise HTTPException(409, str(exc))
    if target.active and not active:
        close_sessions(target, "account_deactivated")
    target.active = active
    audit(db, admin.id, "user.active_changed", "user", str(user_id), f"active={active}")
    db.commit()
    return {"id": target.id, "active": target.active}


@app.get("/api/admin/geofences", response_model=list[GeofenceOut])
def list_geofences(user: AppUser = Depends(get_current_user), db: Session = Depends(get_db)):
    fences = db.query(Geofence).filter(Geofence.active.is_(True)).all()
    if user.role == Role.EMPLOYEE:
        fences = [f for f in fences if not f.allowed_user_ids or user.id in f.allowed_user_ids]
    elif not (has_perm(db, user, "geofences.view") or has_perm(db, user, "punches.view")):
        # 0.9.1 (second audit): a custom role without these permissions does not get the sites and coordinates.
        return []
    return fences


@app.post("/api/admin/geofences", response_model=GeofenceOut, status_code=201)
def create_geofence(payload: GeofenceIn, admin: AppUser = Depends(require_perm("geofences.create")), db: Session = Depends(get_db)):
    if any(day not in range(7) for day in payload.allowed_weekdays):
        raise HTTPException(422, "Los días permitidos deben estar entre 0 y 6.")
    for employee_id in payload.allowed_user_ids:
        target = db.get(AppUser, employee_id)
        if not target or target.role == Role.ADMIN:
            raise HTTPException(422, f"El ID interno {employee_id} no corresponde a un empleado válido.")
    fence = Geofence(**payload.model_dump())
    db.add(fence)
    db.flush()
    audit(db, admin.id, "geofence.created", "geofence", str(fence.id), fence.name)
    db.commit()
    db.refresh(fence)
    return fence


@app.put("/api/admin/geofences/{fence_id}", response_model=GeofenceOut)
def update_geofence(fence_id: int, payload: GeofenceIn, admin: AppUser = Depends(require_perm("geofences.edit")), db: Session = Depends(get_db)):
    fence = db.get(Geofence, fence_id)
    if not fence:
        raise HTTPException(404, "Geocerca no encontrada.")
    for employee_id in payload.allowed_user_ids:
        target = db.get(AppUser, employee_id)
        if not target or target.role == Role.ADMIN:
            raise HTTPException(422, f"El ID interno {employee_id} no corresponde a un empleado válido.")
    for key, value in payload.model_dump().items():
        setattr(fence, key, value)
    audit(db, admin.id, "geofence.updated", "geofence", str(fence_id), fence.name)
    db.commit()
    db.refresh(fence)
    return fence


@app.delete("/api/admin/geofences/{fence_id}")
def deactivate_geofence(fence_id: int, admin: AppUser = Depends(require_perm("geofences.delete")), db: Session = Depends(get_db)):
    fence = db.get(Geofence, fence_id)
    if not fence:
        raise HTTPException(404, "Geocerca no encontrada.")
    fence.active = False
    audit(db, admin.id, "geofence.deactivated", "geofence", str(fence_id), fence.name)
    db.commit()
    return {"id": fence_id, "active": False}


def punch_view(punch: Punch):
    return {
        "id": punch.id,
        "employee_name": punch.employee.full_name,
        "geofence_name": punch.geofence.name if punch.geofence else str(punch.geofence_id),
        "punch_type": punch.punch_type.value,
        "recorded_at": (punch.recorded_at.replace(tzinfo=timezone.utc) if punch.recorded_at.tzinfo is None else punch.recorded_at).astimezone(timezone.utc).isoformat().replace("+00:00", "Z"),
        "distance_m": round(punch.distance_m, 1),
        "accuracy_m": round(punch.accuracy_m, 1),
        "sync_status": punch.sync_status.value,
        "sync_message": punch.sync_message,
        "flags": [flag.kind for flag in punch_flags(punch)],
        "channel": punch.channel or "web",
        "photo": punch_photo(punch),
    }


def punch_photo(punch: Punch):
    """0.9.3: evidence selfie of the punch (status only, never the image)."""
    from app.evidence import photo_view
    from app.models import PunchPhoto as _PunchPhoto
    from sqlalchemy.orm import object_session
    session = object_session(punch)
    if session is None:
        return None
    return photo_view(session.query(_PunchPhoto).filter(_PunchPhoto.punch_id == punch.id).first())


def punch_flags(punch: Punch):
    from app.models import PunchFlag as _PunchFlag
    from sqlalchemy.orm import object_session
    session = object_session(punch)
    if session is None:
        return []
    return session.query(_PunchFlag).filter(_PunchFlag.punch_id == punch.id).all()


@app.post("/api/mobile/punch")
def mobile_punch(payload: PunchIn, request: Request, user: AppUser = Depends(get_current_user), db: Session = Depends(get_db)):
    if user.role == Role.ADMIN:
        raise HTTPException(403, "Las cuentas administrativas no registran asistencia de empleado.")

    def reject_policy(reason: str):
        db.add(AttendanceAttempt(
            employee_id=user.id, reason=reason, latitude=payload.latitude,
            longitude=payload.longitude, remote_addr=request.client.host if request.client else None,
            device_id=payload.device_id,
        ))
        db.commit()
        raise HTTPException(403, reason)

    now = datetime.now(timezone.utc)
    license_status = licensing.evaluate(db, now)
    if not license_status.punching_allowed:
        reject_policy(f"Checadas móviles detenidas por licencia: {license_status.message}")
    if not licensing.within_seats(db, user.id, license_status):
        reject_policy(f"La licencia cubre {license_status.seats_allowed} empleados con checada móvil y hay "
                      f"{license_status.seats_used} habilitados. Pide a tu administrador ampliar la licencia.")
    source = directory_entry(db, user.biostar_user_id)
    if source is None:
        reject_policy("El empleado no está en el directorio sincronizado de BioStar X.")
    source_status = source_employee_status(source, now)
    if source_status != "active":
        reject_policy("La cuenta de origen en BioStar X no está activa o vigente.")
    policy = db.query(MobileAccessPolicy).filter(MobileAccessPolicy.app_user_id == user.id).first()
    if not policy or not policy.enabled:
        reject_policy("Las checadas móviles no están habilitadas para esta cuenta.")
    valid_from = policy.valid_from
    valid_until = policy.valid_until
    if valid_from and valid_from.tzinfo is None:
        valid_from = valid_from.replace(tzinfo=timezone.utc)
    if valid_until and valid_until.tzinfo is None:
        valid_until = valid_until.replace(tzinfo=timezone.utc)
    if valid_from and now < valid_from:
        reject_policy("La autorización de checadas móviles todavía no entra en vigor.")
    if valid_until and now >= valid_until:
        reject_policy("La autorización de checadas móviles ha vencido.")
    if settings.privacy_acceptance_required and not _privacy.has_accepted(db, user):
        reject_policy("Antes de checar debes leer y aceptar el aviso de privacidad.")
    if payload.punch_type.value not in (policy.allowed_punch_types or []):
        reject_policy("Este tipo de checada no está autorizado para tu cuenta.")
    from app import evidence as _evidence
    if _evidence.mode() == "required" and getattr(request.state, "punch_channel", "web") != "app":
        # 0.9.3: the browser can't take the signed selfie, so with a mandatory photo only the app can punch.
        reject_policy(_evidence.PHOTO_WEB_BLOCKED)
    if not policy.allowed_geofence_ids:
        reject_policy("La cuenta no tiene geocercas autorizadas. Contacta al administrador.")

    punch, error = evaluate_punch(db, user, payload, request.client.host if request.client else None, policy.allowed_geofence_ids,
                                  channel=getattr(request.state, "punch_channel", "web"))
    if error:
        raise HTTPException(403, detail=error)
    # The punch and its durable outbox row were committed atomically by evaluate_punch.
    # Never block an employee's check-in on BioStar X availability.
    db.refresh(punch)
    return punch_view(punch)


@app.get("/api/admin/punches")
def list_punches(limit: int = 100, user: AppUser = Depends(get_current_user), db: Session = Depends(get_db)):
    limit = max(1, min(limit, 500))
    query = db.query(Punch).order_by(Punch.recorded_at.desc())
    if user.role == Role.EMPLOYEE:
        query = query.filter(Punch.employee_id == user.id)
    else:
        if not has_perm(db, user, "punches.view"):
            raise HTTPException(403, "Tu rol no tiene permiso para ver checadas.")
        allowed = allowed_biostar_ids(db, user)
        if allowed is not None:
            query = query.join(AppUser, AppUser.id == Punch.employee_id).filter(AppUser.biostar_user_id.in_(allowed or {"__none__"}))
    rows = query.limit(limit).all()
    output = []
    for row in rows:
        data = punch_view(row)
        data["employee_id"] = row.employee_id
        data["geofence_id"] = row.geofence_id
        data["latitude"] = row.latitude
        data["longitude"] = row.longitude
        output.append(data)
    return output


@app.get("/api/admin/attempts")
def list_attempts(limit: int = 100, staff: AppUser = Depends(require_perm("punches.view")), db: Session = Depends(get_db)):
    query = db.query(AttendanceAttempt).order_by(AttendanceAttempt.attempted_at.desc())
    allowed = allowed_biostar_ids(db, staff)
    if allowed is not None:
        query = query.join(AppUser, AppUser.id == AttendanceAttempt.employee_id).filter(AppUser.biostar_user_id.in_(allowed or {"__none__"}))
    rows = query.limit(max(1, min(limit, 500))).all()
    return [{"id": r.id, "employee_id": r.employee_id, "attempted_at": r.attempted_at, "reason": r.reason, "latitude": r.latitude, "longitude": r.longitude, "device_id": r.device_id} for r in rows]


@app.post("/api/admin/punches/{punch_id}/sync")
async def retry_sync(punch_id: int, payload: dict | None = None, admin: AppUser = Depends(require_perm("punches.edit")), db: Session = Depends(get_db)):
    punch = db.get(Punch, punch_id)
    if not punch:
        raise HTTPException(404, "Checada no encontrada.")
    ensure_in_scope(db, admin, punch.employee.biostar_user_id if punch.employee else None, manage=True, permission="punches.edit")
    item = db.query(EventOutbox).filter(EventOutbox.punch_id == punch_id).first()
    if not item:
        raise HTTPException(409, "La checada no tiene registro en la cola de transferencia. Revisa su estado local.")
    confirm_absent = bool((payload or {}).get("confirm_absent", False))
    try:
        requeue_item(db, item, confirm_absent=confirm_absent)
    except ValueError as exc:
        raise HTTPException(409, str(exc))
    audit(db, admin.id, "punch.sync_requeued", "punch", str(punch.id), f"outbox_id={item.id}; confirm_absent={confirm_absent}")
    db.commit()
    db.refresh(punch)
    return punch_view(punch)


@app.get("/api/admin/punches/{punch_id}/photo")
def punch_photo_image(punch_id: int, staff: AppUser = Depends(require_perm("punches.photo")), db: Session = Depends(get_db)):
    """0.9.3: the evidence selfie of one punch. Every view is recorded in the security log."""
    from fastapi.responses import Response
    from app import evidence as _evidence
    from app.models import PunchPhoto as _PunchPhoto
    punch = db.get(Punch, punch_id)
    if not punch:
        raise HTTPException(404, "Checada no encontrada.")
    ensure_in_scope(db, staff, punch.employee.biostar_user_id if punch.employee else None)
    row = db.query(_PunchPhoto).filter(_PunchPhoto.punch_id == punch_id).first()
    if row is None:
        raise HTTPException(404, "Esta checada no tiene foto de evidencia.")
    if row.deleted_at or not row.file_name:
        raise HTTPException(410, "La foto de evidencia se eliminó al cumplirse el tiempo de conservación.")
    try:
        data = _evidence.load(row.file_name, row.sha256)
    except _evidence.EvidenceError as exc:
        audit(db, staff.id, "punch.photo_unreadable", "punch", str(punch_id), str(exc))
        db.commit()
        raise HTTPException(409, str(exc))
    audit(db, staff.id, "punch.photo_viewed", "punch", str(punch_id),
          f"empleado={punch.employee.full_name if punch.employee else punch.employee_id}")
    db.commit()
    return Response(content=data, media_type="image/jpeg", headers={
        "Cache-Control": "no-store, private", "X-Content-Type-Options": "nosniff",
        "Content-Disposition": f'inline; filename="evidencia-checada-{punch_id}.jpg"',
        "X-Evidence-SHA256": row.sha256, "X-Evidence-Signed": "1" if row.signed else "0"})


@app.get("/api/admin/evidence/summary")
def evidence_summary(user: AppUser = Depends(require_perm("system.view", "punches.photo", any_of=True)), db: Session = Depends(get_db)):
    from app import evidence as _evidence
    summary = _evidence.summary(db)
    if user.tenant_id != DEFAULT_TENANT_ID:
        summary.pop("folder")  # the server's disk is the platform's business
    return summary


def _pinned_view() -> dict | None:
    if not settings.biostar_tls_cert_pem:
        return None
    from app import biostar_tls
    try:
        return {"sha256": biostar_tls.pem_fingerprint(settings.biostar_tls_cert_pem)}
    except ValueError:
        return None


@app.get("/api/admin/integrations/biostar/status")
def biostar_status(_: AppUser = Depends(require_perm("integration.view")), db: Session = Depends(get_db)):
    last_run = db.query(BioStarSyncRun).order_by(BioStarSyncRun.started_at.desc()).first()
    return {
        "configured": bool(settings.biostar_base_url and settings.biostar_username and settings.biostar_password),
        "base_url": settings.biostar_base_url,
        "username": settings.biostar_username,
        "password_configured": bool(settings.biostar_password),
        "timeout_seconds": settings.biostar_timeout_seconds,
        "tls_pinned": _pinned_view(),
        "tna_keys": {
            "entry": get_tna_key("entry") or "",
            "exit": get_tna_key("exit") or "",
            "break_start": get_tna_key("break_start") or "",
            "break_end": get_tna_key("break_end") or "",
        },
        "sync_enabled": settings.biostar_sync_enabled,
        "employee_sync_enabled": settings.biostar_user_sync_enabled,
        "employee_sync_interval_minutes": settings.biostar_user_sync_interval_minutes,
        "employee_user_group_id": settings.biostar_user_group_id,
        "employee_directory_count": db.query(BioStarEmployee).filter(BioStarEmployee.source == "biostar").count(),
        "duplicate_employee_links": [{"biostar_user_id": uid, "accounts": n} for uid, n in db.query(AppUser.biostar_user_id, func.count())
                                     .filter(AppUser.biostar_user_id.is_not(None)).group_by(AppUser.biostar_user_id).having(func.count() > 1)],
        "last_employee_sync": None if not last_run else {"status": last_run.status, "trigger": last_run.trigger, "started_at": _iso(last_run.started_at), "finished_at": _iso(last_run.finished_at), "total": last_run.total},
        "virtual_device_id": settings.biostar_virtual_device_id,
        "device_group_id": settings.biostar_device_group_id,
        "tls_verification": settings.biostar_verify_tls,
        "event_outbox_enabled": settings.biostar_sync_enabled,
        "outbox_interval_seconds": settings.biostar_outbox_interval_seconds,
        "outbox_summary": outbox_summary(db),
        "event_log_api_license_required": True,
        "tna_key_mapping_configured": {
            "entry": bool(get_tna_key("entry")),
            "exit": bool(get_tna_key("exit")),
            "break_start": bool(get_tna_key("break_start")),
            "break_end": bool(get_tna_key("break_end")),
        },
        "virtual_device_native_tna_note": "Los dispositivos virtuales permiten importar y consultar registros de eventos; la documentación de Suprema indica que no pueden seleccionarse como dispositivos para la configuración nativa de T&A.",
        "note": "La contraseña y el identificador de sesión nunca se muestran en la interfaz. La cuenta configurada es una cuenta de servicio de BioStar X.",
    }


@app.put("/api/admin/integrations/biostar/config", dependencies=[Depends(require_confirmation)])
def save_biostar_connection(payload: dict, admin: AppUser = Depends(require_perm("integration.edit")), db: Session = Depends(get_db)):
    try:
        config_input = BioStarConnectionInput(**payload)
        saved = save_connection_settings(config_input, db, actor_id=admin.id)
    except ValidationError as exc:
        detail = exc.errors()[0].get("msg", "La configuración de BioStar X no es válida.") if exc.errors() else "La configuración de BioStar X no es válida."
        raise HTTPException(422, detail.replace("Value error, ", ""))
    except (ValueError, RuntimeError, OSError) as exc:
        raise HTTPException(500, str(exc))
    audit(db, admin.id, "biostar.connection_configured", "integration", "biostar", f"base_url={saved['base_url']}; username={saved['username']}; tls={settings.biostar_verify_tls}; event_sync={settings.biostar_sync_enabled}")
    db.commit()
    return {
        "saved": True,
        "configured": True,
        "base_url": settings.biostar_base_url,
        "username": settings.biostar_username,
        "password_configured": bool(settings.biostar_password),
        "message": "Configuración de BioStar X guardada y aplicada. Los supervisores automáticos la utilizarán sin reiniciar CANE-IT.",
    }


class BioStarCertIn(BaseModel):
    base_url: str = Field(min_length=8, max_length=300)
    sha256: str | None = Field(default=None, max_length=120)


def _cert_base_url(value: str) -> str:
    try:
        return BioStarConnectionInput(base_url=value, username="revision", password="solo-para-validar-la-direccion").base_url
    except ValidationError as exc:
        detail = exc.errors()[0].get("msg", "La dirección no es válida.") if exc.errors() else "La dirección no es válida."
        raise HTTPException(422, detail.replace("Value error, ", ""))


@app.post("/api/admin/integrations/biostar/certificate")
async def biostar_certificate(payload: BioStarCertIn, _: AppUser = Depends(require_perm("integration.edit"))):
    """0.7.3: show the certificate BioStar X presents so a person can decide to trust it."""
    from app import biostar_tls
    base_url = _cert_base_url(payload.base_url)
    try:
        info = await run_in_threadpool(biostar_tls.fetch_certificate, base_url, max(3.0, float(settings.biostar_timeout_seconds)))
    except (ConnectionError, ValueError) as exc:
        raise HTTPException(502, str(exc))
    pinned = settings.biostar_tls_cert_pem
    info["trusted"] = bool(pinned) and biostar_tls.pem_fingerprint(pinned) == info["sha256"]
    info.pop("pem", None)
    return info


@app.post("/api/admin/integrations/biostar/certificate/trust", dependencies=[Depends(require_confirmation)])
async def biostar_certificate_trust(payload: BioStarCertIn, admin: AppUser = Depends(require_perm("integration.edit")), db: Session = Depends(get_db)):
    from app import biostar_tls, settings_store
    base_url = _cert_base_url(payload.base_url)
    wanted = (payload.sha256 or "").strip().upper()
    if not wanted:
        raise HTTPException(422, "Indica la huella del certificado que revisaste.")
    try:
        info = await run_in_threadpool(biostar_tls.fetch_certificate, base_url, max(3.0, float(settings.biostar_timeout_seconds)))
    except (ConnectionError, ValueError) as exc:
        raise HTTPException(502, str(exc))
    if info["sha256"] != wanted:
        # The certificate changed between the review and the approval: never trust something nobody saw.
        raise HTTPException(409, "El certificado que presenta BioStar X cambió desde que lo revisaste. Vuelve a revisarlo antes de confiar en él.")
    try:
        settings_store.save(db, {"biostar_tls_cert_pem": info["pem"], "biostar_verify_tls": True}, actor_id=admin.id, action="biostar.certificate.trusted", platform=True)
    except settings_store.SettingsError as exc:
        raise HTTPException(422, str(exc))
    audit(db, admin.id, "biostar.certificate.trusted", "integration", "biostar",
          f"host={info['host']}:{info['port']}; sha256={info['sha256']}; subject={info['subject']}; valid_until={info['valid_until']}")
    db.commit()
    return {"trusted": True, "sha256": info["sha256"], "subject": info["subject"], "valid_until": info["valid_until"]}


@app.delete("/api/admin/integrations/biostar/certificate")
def biostar_certificate_forget(admin: AppUser = Depends(require_perm("integration.edit")), db: Session = Depends(get_db)):
    from app import settings_store
    settings_store.save(db, {"biostar_tls_cert_pem": ""}, actor_id=admin.id, action="biostar.certificate.forgotten", platform=True)
    audit(db, admin.id, "biostar.certificate.forgotten", "integration", "biostar", "")
    db.commit()
    return {"trusted": False}


@app.post("/api/admin/integrations/biostar/test")
async def biostar_test(payload: dict | None = None, _: AppUser = Depends(require_perm("integration.edit"))):
    try:
        if payload:
            config_input = BioStarConnectionInput(**payload)
            result = runtime_configuration_payload(config_input)
            candidate = result["candidate"]
            client_config = {
                "base_url": candidate.biostar_base_url,
                "username": candidate.biostar_username,
                "password": candidate.biostar_password,
                "verify_tls": candidate.biostar_verify_tls,
                "timeout_seconds": candidate.biostar_timeout_seconds,
            }
            group_id = candidate.biostar_user_group_id
        else:
            client_config = None
            group_id = settings.biostar_user_group_id
        async with BioStarClient(config=client_config) as client:
            return await client.test_connection(user_group_id=group_id)
    except ValidationError as exc:
        detail = exc.errors()[0].get("msg", "La configuración de BioStar X no es válida.") if exc.errors() else "La configuración de BioStar X no es válida."
        raise HTTPException(422, detail.replace("Value error, ", ""))
    except BioStarError as exc:
        raise HTTPException(502, str(exc))


@app.post("/api/admin/integrations/biostar/virtual-device")
async def create_biostar_virtual_device(payload: dict, admin: AppUser = Depends(require_perm("integration.edit"))):
    device_id = payload.get("device_id")
    group_id = payload.get("device_group_id")
    name = str(payload.get("name", "CANE-IT Mobile Attendance"))[:80]
    if not isinstance(device_id, int) or not isinstance(group_id, int):
        raise HTTPException(422, "Se requieren device_id y device_group_id numéricos.")
    try:
        async with BioStarClient() as client:
            return await client.create_virtual_device(device_id, name, group_id)
    except BioStarError as exc:
        raise HTTPException(502, str(exc))


@app.get("/api/admin/integrations/biostar/outbox/summary")
def biostar_outbox_stats(_: AppUser = Depends(require_perm("integration.view")), db: Session = Depends(get_db)):
    return outbox_summary(db)


@app.get("/api/admin/integrations/biostar/outbox")
def biostar_outbox_list(status_filter: str = "all", limit: int = 100, _: AppUser = Depends(require_perm("integration.view")), db: Session = Depends(get_db)):
    limit = max(1, min(limit, 500))
    query = db.query(EventOutbox).order_by(EventOutbox.created_at.desc())
    if status_filter != "all":
        query = query.filter(EventOutbox.status == status_filter)
    rows = query.limit(limit).all()
    return [outbox_item_view(row) for row in rows]


@app.post("/api/admin/integrations/biostar/outbox/process")
async def biostar_outbox_process(admin: AppUser = Depends(require_perm("integration.edit")), db: Session = Depends(get_db)):
    if not (settings.biostar_base_url and settings.biostar_username and settings.biostar_password):
        raise HTTPException(409, "Configura las credenciales de BioStar X antes de procesar la cola.")
    if not settings.biostar_virtual_device_id:
        raise HTTPException(409, "Configura BIOSTAR_VIRTUAL_DEVICE_ID antes de procesar la cola.")
    # The cycle can reconcile already accepted/uncertain events even while new
    # event sending is disabled. The worker itself gates new queued transfers.
    result = await process_outbox_cycle(db, limit=settings.biostar_outbox_batch_size)
    audit(db, admin.id, "biostar.outbox.processed_manual", "event_outbox", None, str(result))
    db.commit()
    return {
        "processed": result,
        "summary": outbox_summary(db),
        "sending_enabled": settings.biostar_sync_enabled,
        "message": (
            "Los nuevos envíos están desactivados; se conciliaron únicamente eventos enviados con anterioridad."
            if not settings.biostar_sync_enabled
            else "La cola se procesó. Los eventos aceptados aún pueden requerir verificación de lectura."
        ),
    }


@app.post("/api/admin/integrations/biostar/outbox/{outbox_id}/reconcile")
async def biostar_outbox_reconcile(outbox_id: int, admin: AppUser = Depends(require_perm("integration.edit")), db: Session = Depends(get_db)):
    item = db.get(EventOutbox, outbox_id)
    if not item:
        raise HTTPException(404, "Registro de cola no encontrado.")
    if not settings.biostar_virtual_device_id:
        raise HTTPException(409, "Configura BIOSTAR_VIRTUAL_DEVICE_ID antes de conciliar.")
    try:
        result = await reconcile_item(db, item)
    except ValueError as exc:
        raise HTTPException(409, str(exc))
    except BioStarError as exc:
        raise HTTPException(502, str(exc))
    audit(db, admin.id, "biostar.outbox.reconciled", "event_outbox", str(item.id), f"status={result['status']}")
    db.commit()
    return result


@app.post("/api/admin/integrations/biostar/outbox/{outbox_id}/retry")
def biostar_outbox_retry(outbox_id: int, payload: dict, admin: AppUser = Depends(require_perm("integration.edit")), db: Session = Depends(get_db)):
    item = db.get(EventOutbox, outbox_id)
    if not item:
        raise HTTPException(404, "Registro de cola no encontrado.")
    try:
        requeue_item(db, item, confirm_absent=bool(payload.get("confirm_absent", False)))
    except ValueError as exc:
        raise HTTPException(409, str(exc))
    audit(db, admin.id, "biostar.outbox.requeued", "event_outbox", str(item.id), f"confirm_absent={bool(payload.get('confirm_absent', False))}")
    db.commit()
    return {"id": item.id, "status": item.status, "message": "Evento reencolado; se procesará en el siguiente ciclo."}


@app.get("/api/admin/export.csv")
def export_csv(staff: AppUser = Depends(require_perm("punches.export")), db: Session = Depends(get_db)):
    from app.reports import csv_safe
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(["ID", "Empleado", "ID BioStar", "Tipo", "Fecha UTC", "Geocerca ID", "Latitud", "Longitud", "Distancia m", "Precisión m", "Sincronización", "Foto de evidencia"])
    from app.models import PunchPhoto as _PunchPhoto
    photos = {row.punch_id: row for row in db.query(_PunchPhoto).all()}
    photo_label = lambda row: "" if row is None else ("eliminada" if row.deleted_at else ("firmada" if row.signed else "sin firma"))
    query = db.query(Punch).order_by(Punch.recorded_at.desc())
    allowed = allowed_biostar_ids(db, staff)  # 0.9.1: only the assigned staff
    if allowed is not None:
        query = query.join(AppUser, AppUser.id == Punch.employee_id).filter(AppUser.biostar_user_id.in_(allowed or {"__none__"}))
    for p in query.all():
        writer.writerow([p.id, csv_safe(p.employee.full_name), csv_safe(p.employee.biostar_user_id or ""), p.punch_type.value, p.recorded_at.isoformat(), p.geofence_id, p.latitude, p.longitude, p.distance_m, p.accuracy_m, p.sync_status.value, photo_label(photos.get(p.id))])
    buffer.seek(0)
    return StreamingResponse(iter([buffer.getvalue()]), media_type="text/csv; charset=utf-8", headers={"Content-Disposition": "attachment; filename=checadas.csv"})


@app.get("/api/admin/audit")
def audit_logs(limit: int = 100, _: AppUser = Depends(require_perm("audit.view")), db: Session = Depends(get_db)):
    rows = db.query(AuditLog).order_by(AuditLog.created_at.desc()).limit(max(1, min(limit, 500))).all()
    return [{"id": r.id, "actor_id": r.actor_id, "action": r.action, "entity": r.entity, "entity_id": r.entity_id, "details": r.details, "created_at": r.created_at} for r in rows]


# ---------------------------------------------------------------- Licencia
@app.get("/api/admin/license")
def license_status(_: AppUser = Depends(require_perm("license.view")), db: Session = Depends(get_db)):
    return licensing.evaluate(db).as_dict()


class LicenseInstallIn(BaseModel):
    license_text: str = Field(min_length=20, max_length=20000)


@app.put("/api/admin/license", dependencies=[Depends(require_confirmation)])
def license_install(payload: LicenseInstallIn, admin: AppUser = Depends(require_perm("license.edit")), db: Session = Depends(get_db)):
    try:
        return licensing.install_license(db, payload.license_text.strip(), actor_id=admin.id).as_dict()
    except LicenseFormatError as exc:
        raise HTTPException(422, str(exc))


class LicenseRequestIn(BaseModel):
    reason: str = Field(default="alta", pattern=r"^(alta|bloques|recuperar|traslado)$")
    previous_license_text: str | None = Field(default=None, max_length=20000)
    previous_license_id: str | None = Field(default=None, max_length=64)
    release_code: str | None = Field(default=None, max_length=20000)


@app.post("/api/admin/license/request")
def license_request(payload: LicenseRequestIn, admin: AppUser = Depends(require_perm("license.edit")), db: Session = Depends(get_db)):
    """0.8.0: the code the customer sends to CANE-IT (new license, more blocks, recover/transfer)."""
    try:
        result = licensing.request_code(db, payload.reason, previous_license_text=payload.previous_license_text,
                                        previous_license_id=payload.previous_license_id, release_code=payload.release_code)
    except LicenseFormatError as exc:
        raise HTTPException(422, str(exc))
    audit(db, admin.id, "license.request_created", "license", result.get("license_id"),
          f"motivo={result['reason']}; equipo={result['installation_id']}; con_baja={result['with_release']}")
    db.commit()
    return result


@app.post("/api/admin/license/release", dependencies=[Depends(require_confirmation)])
def license_release(admin: AppUser = Depends(require_perm("license.edit")), db: Session = Depends(get_db)):
    """«Liberar licencia»: removes it from this machine (back to demo) and returns the release code."""
    try:
        return licensing.release_license(db, actor_id=admin.id)
    except LicenseFormatError as exc:
        raise HTTPException(422, str(exc))


# ---------------------------------------------------------------- Reportes
from datetime import date as _date
from app import reports as _reports
from app.biostar_events import synchronize_events as _synchronize_events
from app.models import BioStarEventCursor
from app.mobile_api import router as mobile_v1_router
from app.mobile_enroll import router as mobile_enroll_router
from app.mobile_web import router as mobile_web_router

app.include_router(mobile_v1_router)
app.include_router(mobile_enroll_router)
app.include_router(mobile_web_router)


def _report_dates(date_from: str | None, date_to: str | None) -> tuple[_date, _date]:
    today = datetime.now(ZoneInfo(settings.app_timezone)).date()
    try:
        start = _date.fromisoformat(date_from) if date_from else today.replace(day=1)
        end = _date.fromisoformat(date_to) if date_to else today
    except ValueError:
        raise HTTPException(422, "Usa fechas con formato AAAA-MM-DD.")
    return start, end


@app.get("/api/admin/reports/attendance")
def report_attendance(date_from: str | None = None, date_to: str | None = None, biostar_user_id: str | None = None,
                      department: str | None = None, q: str | None = None,
                      staff: AppUser = Depends(require_perm("reports.view")), db: Session = Depends(get_db)):
    start, end = _report_dates(date_from, date_to)
    try:
        return _reports.attendance_report(db, start, end, biostar_user_id=biostar_user_id, department=department, q=q,
                                          allowed_ids=allowed_biostar_ids(db, staff))
    except ValueError as exc:
        raise HTTPException(422, str(exc))


@app.get("/api/admin/reports/attendance.csv")
def report_attendance_csv(date_from: str | None = None, date_to: str | None = None, biostar_user_id: str | None = None,
                          department: str | None = None, q: str | None = None,
                          staff: AppUser = Depends(require_perm("reports.export")), db: Session = Depends(get_db)):
    start, end = _report_dates(date_from, date_to)
    try:
        report = _reports.attendance_report(db, start, end, biostar_user_id=biostar_user_id, department=department, q=q,
                                            allowed_ids=allowed_biostar_ids(db, staff))
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    filename = f"asistencia_{start.isoformat()}_{end.isoformat()}.csv"
    return StreamingResponse(iter([_reports.report_csv(report)]), media_type="text/csv; charset=utf-8",
                             headers={"Content-Disposition": f'attachment; filename="{filename}"'})


@app.get("/api/admin/reports/attendance.xlsx")
def report_attendance_xlsx(date_from: str | None = None, date_to: str | None = None, biostar_user_id: str | None = None,
                           department: str | None = None, q: str | None = None,
                           staff: AppUser = Depends(require_perm("reports.export")), db: Session = Depends(get_db)):
    start, end = _report_dates(date_from, date_to)
    try:
        report = _reports.attendance_report(db, start, end, biostar_user_id=biostar_user_id, department=department, q=q,
                                            allowed_ids=allowed_biostar_ids(db, staff))
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    company = db.get(Tenant, tenant_of(db))
    return Response(_report_mail.report_xlsx(report, company.name if company else ""), media_type=_report_mail.XLSX,
                    headers={"Content-Disposition": f'attachment; filename="asistencia_{start.isoformat()}_{end.isoformat()}.xlsx"'})


@app.get("/api/admin/reports/events")
def report_events(date_from: str | None = None, date_to: str | None = None, biostar_user_id: str | None = None,
                  staff: AppUser = Depends(require_perm("reports.view")), db: Session = Depends(get_db)):
    start, end = _report_dates(date_from, date_to)
    if end < start or (end - start).days > 31:
        raise HTTPException(422, "El detalle de eventos admite hasta 32 días.")
    return _reports.event_detail(db, start, end, biostar_user_id=biostar_user_id, allowed_ids=allowed_biostar_ids(db, staff))


@app.get("/api/admin/reports/events/status")
def report_events_status(_: AppUser = Depends(require_perm("reports.view")), db: Session = Depends(get_db)):
    cursor = db.query(BioStarEventCursor).first()
    return {
        "enabled": settings.biostar_event_sync_enabled,
        "interval_minutes": settings.biostar_event_sync_interval_minutes,
        "attendance_event_codes": settings.biostar_attendance_event_codes,
        "last_occurred_at": _iso(cursor.last_occurred_at) if cursor else None,
        "last_run_at": _iso(cursor.last_run_at) if cursor else None,
        "last_status": cursor.last_status if cursor else None,
        "last_error": cursor.last_error if cursor else None,
        "last_stored": cursor.last_stored if cursor else 0,
    }


@app.post("/api/admin/reports/events/sync")
async def report_events_sync(payload: dict | None = None, admin: AppUser = Depends(require_perm("reports.sync")), db: Session = Depends(get_db)):
    """Read events from BioStar X now; with dates, re-reads that range (e.g. readers that uploaded late)."""
    payload = payload or {}
    start = end = None
    if payload.get("date_from") or payload.get("date_to"):
        d_from, d_to = _report_dates(payload.get("date_from"), payload.get("date_to"))
        if d_to < d_from or (d_to - d_from).days > 92:
            raise HTTPException(422, "Rango no válido (máximo 93 días).")
        start, end, _tz = _reports.local_range(d_from, d_to)
    try:
        result = await _synchronize_events(db, start=start, end=end)
    except BioStarError as exc:
        raise HTTPException(502, str(exc))
    audit(db, admin.id, "biostar.events_read", "biostar_events", None, str(result)[:900])
    db.commit()
    return result


# ---------------------------------------------------------------- Supervisores
from pydantic import BaseModel as _BaseModel, Field as _Field
from app.models import SupervisorScope


class SupervisorIn(_BaseModel):
    username: str = _Field(min_length=3, max_length=80, pattern=r"^[A-Za-z0-9_.-]+$")
    full_name: str = _Field(min_length=2, max_length=160)
    password: str = _Field(min_length=12, max_length=128)
    departments: list[str] = _Field(default_factory=list, max_length=100)
    user_group_ids: list[str] = _Field(default_factory=list, max_length=100)
    can_manage_access: bool = True


class SupervisorScopeIn(_BaseModel):
    departments: list[str] = _Field(default_factory=list, max_length=100)
    user_group_ids: list[str] = _Field(default_factory=list, max_length=100)
    can_manage_access: bool = True
    active: bool | None = None
    new_password: str | None = _Field(default=None, min_length=12, max_length=128)


def _supervisor_view(db: Session, user: AppUser, scope: SupervisorScope | None) -> dict:
    return {"id": user.id, "username": user.username, "full_name": user.full_name, "active": user.active,
            "departments": (scope.departments or []) if scope else [], "user_group_ids": (scope.user_group_ids or []) if scope else [],
            "can_manage_access": bool(scope.can_manage_access) if scope else False,
            "employees_in_scope": len(allowed_biostar_ids(db, user) or set())}


@app.get("/api/admin/supervisors")
def list_supervisors(_: AppUser = Depends(require_admin), db: Session = Depends(get_db)):
    users = db.query(AppUser).filter(AppUser.role == Role.SUPERVISOR).order_by(AppUser.full_name).all()
    scopes = {s.app_user_id: s for s in db.query(SupervisorScope).all()}
    return [_supervisor_view(db, u, scopes.get(u.id)) for u in users]


@app.get("/api/admin/supervisors/options")
def supervisor_scope_options(_: AppUser = Depends(require_admin), db: Session = Depends(get_db)):
    departments = sorted({e.department for e in db.query(BioStarEmployee).all() if e.department})
    groups = {}
    for e in db.query(BioStarEmployee).all():
        if e.user_group_id:
            groups[e.user_group_id] = e.user_group_name or e.user_group_id
    return {"departments": departments, "user_groups": [{"id": k, "name": v} for k, v in sorted(groups.items(), key=lambda kv: kv[1])]}


@app.post("/api/admin/supervisors", status_code=201, dependencies=[Depends(require_confirmation)])
def create_supervisor(payload: SupervisorIn, admin: AppUser = Depends(require_admin), db: Session = Depends(get_db)):
    ensure_username(payload.username)
    ensure_new_password(payload.password, payload.username, payload.full_name)
    if db.query(AppUser).filter(func.lower(AppUser.username) == payload.username.lower()).first():
        raise HTTPException(409, "Ese nombre de usuario ya existe.")
    user = AppUser(username=payload.username, full_name=payload.full_name, password_hash=hash_password(payload.password),
                   role=Role.SUPERVISOR, active=True)
    db.add(user)
    db.flush()
    scope = SupervisorScope(app_user_id=user.id, departments=payload.departments, user_group_ids=payload.user_group_ids,
                            can_manage_access=payload.can_manage_access)
    db.add(scope)
    audit(db, admin.id, "supervisor.created", "user", str(user.id), f"departments={payload.departments}; groups={payload.user_group_ids}")
    db.commit()
    return _supervisor_view(db, user, scope)


@app.put("/api/admin/supervisors/{user_id}", dependencies=[Depends(require_confirmation)])
def update_supervisor(user_id: int, payload: SupervisorScopeIn, admin: AppUser = Depends(require_admin), db: Session = Depends(get_db)):
    user = db.get(AppUser, user_id)
    if not user or user.role != Role.SUPERVISOR:
        raise HTTPException(404, "Supervisor no encontrado.")
    scope = db.query(SupervisorScope).filter(SupervisorScope.app_user_id == user.id).first() or SupervisorScope(app_user_id=user.id)
    db.add(scope)
    scope.departments, scope.user_group_ids, scope.can_manage_access = payload.departments, payload.user_group_ids, payload.can_manage_access
    if payload.active is not None:
        if user.active and not payload.active:
            close_sessions(user, "account_deactivated")
        user.active = payload.active
    if payload.new_password:
        ensure_new_password(payload.new_password, user.username, user.full_name)
        user.password_hash = hash_password(payload.new_password)
        close_sessions(user, "password_changed")
    audit(db, admin.id, "supervisor.updated", "user", str(user.id), f"departments={payload.departments}; groups={payload.user_group_ids}; active={user.active}; password_reset={bool(payload.new_password)}")
    db.commit()
    return _supervisor_view(db, user, scope)


# ---------------------------------------------------------------- Anomalías
from app.models import PunchFlag

ANOMALY_LABELS = {"impossible_travel": "Desplazamiento imposible", "device_changed": "Cambio de dispositivo",
                  "location_unverified": "Ubicación sin verificar", "accuracy_suspicious": "Precisión GPS sospechosa",
                  "same_coordinates": "Coordenadas idénticas"}


@app.get("/api/admin/anomalies")
def list_anomalies(status_filter: str = "open", limit: int = 200, staff: AppUser = Depends(require_perm("anomalies.view")), db: Session = Depends(get_db)):
    q = (db.query(PunchFlag, Punch, AppUser)
         .join(Punch, Punch.id == PunchFlag.punch_id).join(AppUser, AppUser.id == Punch.employee_id))
    if status_filter == "open":
        q = q.filter(PunchFlag.reviewed_at.is_(None))
    allowed = allowed_biostar_ids(db, staff)
    if allowed is not None:
        q = q.filter(AppUser.biostar_user_id.in_(allowed or {"__none__"}))
    rows = q.order_by(PunchFlag.created_at.desc()).limit(max(1, min(limit, 500))).all()
    return [{"id": f.id, "kind": f.kind, "label": ANOMALY_LABELS.get(f.kind, f.kind), "detail": f.detail,
             "created_at": _iso(f.created_at), "reviewed_at": _iso(f.reviewed_at), "review_note": f.review_note,
             "punch": {**punch_view(p), "latitude": p.latitude, "longitude": p.longitude},
             "employee": {"id": u.id, "full_name": u.full_name, "biostar_user_id": u.biostar_user_id}} for f, p, u in rows]


@app.post("/api/admin/anomalies/{flag_id}/review")
def review_anomaly(flag_id: int, payload: dict | None = None, staff: AppUser = Depends(require_perm("anomalies.approve")), db: Session = Depends(get_db)):
    flag = db.get(PunchFlag, flag_id)
    if not flag:
        raise HTTPException(404, "Alerta no encontrada.")
    punch = db.get(Punch, flag.punch_id)
    ensure_in_scope(db, staff, punch.employee.biostar_user_id if punch else None, manage=True)
    flag.reviewed_by = staff.id
    flag.reviewed_at = datetime.now(timezone.utc)
    flag.review_note = str((payload or {}).get("note", ""))[:400] or None
    audit(db, staff.id, "anomaly.reviewed", "punch_flag", str(flag.id), flag.review_note)
    db.commit()
    return {"id": flag.id, "reviewed_at": _iso(flag.reviewed_at)}



# ---------------------------------------------------------------- Sistema: salud y respaldos
@app.get("/api/admin/system/health")
async def system_health(_: AppUser = Depends(require_perm("system.view")), db: Session = Depends(get_db)):
    from app.observability import health_report
    return await health_report(db)


@app.get("/api/admin/system/backups")
def system_backups(_: AppUser = Depends(require_perm("system.view"))):
    from app.backups import list_backups, backup_dir
    return {"directory": str(backup_dir()), "retention_days": settings.backup_retention_days,
            "daily_hour": settings.backup_hour, "enabled": settings.backup_enabled, "backups": list_backups()[:60],
            "full_backup_password": bool(settings.backup_password), "copy_dir": settings.backup_copy_dir or None,
            "full_status": FULL_BACKUP_STATUS}


class FullBackupIn(BaseModel):
    password: str | None = Field(default=None, max_length=200)


@app.post("/api/admin/system/backups/full", dependencies=[Depends(require_confirmation)])
async def system_full_backup(payload: FullBackupIn, admin: AppUser = Depends(require_perm("system.edit")), db: Session = Depends(get_db)):
    """Complete encrypted package (database, keys, certificate, configuration) that restores on another server."""
    from app.full_backup import FullBackupError, copy_to_external, create_full_backup
    password = payload.password or settings.backup_password
    if not password:
        raise HTTPException(422, "Escribe una contraseña para cifrar el respaldo o configura la contraseña de respaldos.")
    try:
        info = await asyncio.to_thread(create_full_backup, password, "manual")
    except FullBackupError as exc:
        raise HTTPException(422, str(exc))
    try:
        info["external_copy"] = await asyncio.to_thread(copy_to_external, Path(info["path"]))
    except Exception as exc:  # noqa: BLE001
        info["external_copy_error"] = str(exc)[:300]
    info.pop("path", None)
    audit(db, admin.id, "backup.full_created", "backup", info["file"],
          "Respaldo completo cifrado" + (" · con contraseña propia" if payload.password else " · con la contraseña de respaldos"))
    db.commit()
    return info


@app.get("/api/admin/system/backups/{name}/download", dependencies=[Depends(require_confirmation)])
def system_backup_download(name: str, admin: AppUser = Depends(require_perm("system.edit")), db: Session = Depends(get_db)):
    """Only complete backups can be downloaded: they are encrypted. Plain database copies stay on the server."""
    from app.backups import backup_dir
    path = backup_dir() / Path(name).name
    if not path.exists() or path.suffix != ".caneitbk" or not path.name.startswith("caneit-"):
        raise HTTPException(404, "Solo se pueden descargar respaldos completos (cifrados).")
    audit(db, admin.id, "backup.downloaded", "backup", path.name)
    db.commit()
    return FileResponse(path, media_type="application/octet-stream", filename=path.name)


@app.post("/api/admin/system/backups")
async def system_backup_now(admin: AppUser = Depends(require_perm("system.edit")), db: Session = Depends(get_db)):
    """«Respaldar ahora». 0.9.2: always the encrypted full backup with the configured password (no plain copies)."""
    from app.full_backup import FullBackupError, copy_to_external, create_full_backup
    if not settings.backup_password:
        raise HTTPException(409, "Primero define la contraseña de respaldos en Servicios y configuración → Respaldos y alertas.")
    try:
        info = await asyncio.to_thread(create_full_backup, settings.backup_password, "manual")
    except FullBackupError as exc:
        raise HTTPException(500, str(exc))
    try:
        info["external_copy"] = await asyncio.to_thread(copy_to_external, Path(info["path"]))
    except Exception as exc:  # noqa: BLE001
        info["external_copy_error"] = str(exc)[:300]
    info.pop("path", None)
    audit(db, admin.id, "backup.full_created", "backup", info["file"], "Respaldar ahora · con la contraseña de respaldos")
    db.commit()
    return info


@app.get("/api/admin/system/migrations")
def system_migrations(_: AppUser = Depends(require_perm("system.view")), db: Session = Depends(get_db)):
    from app.models import SchemaMigration
    from app.migrations import MIGRATIONS
    applied = {m.version: m for m in db.query(SchemaMigration).all()}
    return [{"version": v, "description": d, "applied": v in applied,
             "applied_at": _iso(applied[v].applied_at) if v in applied else None} for v, d, _fn in MIGRATIONS]


# ---------------------------------------------------------------- Privacidad
@app.get("/api/privacy/notice")
def privacy_notice(user: AppUser = Depends(get_current_user), db: Session = Depends(get_db)):
    notice = _privacy.current_notice(db)
    if user.role == Role.EMPLOYEE:
        notice.pop("photo_warning", None)
    return {**notice, "accepted": _privacy.has_accepted(db, user), "required": settings.privacy_acceptance_required and user.role == Role.EMPLOYEE}


class PrivacyAcceptIn(BaseModel):
    terms: bool = False
    privacy: bool = False


@app.post("/api/privacy/accept")
def privacy_accept(payload: PrivacyAcceptIn, request: Request, user: AppUser = Depends(get_current_user), db: Session = Depends(get_db)):
    return _privacy.accept(db, user, "web", terms=payload.terms, notice_ok=payload.privacy, request=request)


@app.put("/api/admin/privacy/notice")
def privacy_update(payload: dict, admin: AppUser = Depends(require_perm("privacy.edit")), db: Session = Depends(get_db)):
    text = str((payload or {}).get("text", "")).strip()
    if len(text) < 200:
        raise HTTPException(422, "El aviso de privacidad parece incompleto (mínimo 200 caracteres).")
    try:
        return _privacy.update_notice(db, text[:20000], actor_id=admin.id)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@app.get("/api/admin/privacy/settings")
def privacy_settings(_: AppUser = Depends(require_perm("privacy.view")), db: Session = Depends(get_db)):
    from app.models import PrivacyAcceptance
    notice = _privacy.current_notice(db)
    accepted = db.query(PrivacyAcceptance).filter(PrivacyAcceptance.document == "aviso",
                                                  PrivacyAcceptance.notice_version == notice["version"]).count()
    return {**notice, "accepted_count": accepted, "location_retention_days": settings.location_retention_days,
            "rejected_attempt_retention_days": settings.rejected_attempt_retention_days,
            "acceptance_required": settings.privacy_acceptance_required,
            "photo_evidence_mode": settings.photo_evidence_mode,
            "photo_evidence_retention_days": settings.photo_evidence_retention_days}


@app.get("/api/admin/privacy/employees/{biostar_user_id}/export")
def privacy_export(biostar_user_id: str, admin: AppUser = Depends(require_perm("privacy.export")), db: Session = Depends(get_db)):
    ensure_in_scope(db, admin, biostar_user_id)  # 0.9.1
    user = db.query(AppUser).filter(AppUser.biostar_user_id == biostar_user_id).first()
    if not user:
        raise HTTPException(404, "Ese empleado no tiene cuenta en CANE-IT.")
    audit(db, admin.id, "privacy.exported", "app_user", str(user.id))
    db.commit()
    return _privacy.export_employee(db, user)

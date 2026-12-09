"""Structured rotating logs, request correlation IDs, layered health checks and alerts."""
from __future__ import annotations

import asyncio
import contextvars
import json
import logging
import re
import shutil
import os
import time
import uuid
from datetime import datetime, timedelta, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.config import DATA_DIR, data_path, settings

REQUEST_ID: contextvars.ContextVar[str] = contextvars.ContextVar("request_id", default="-")
CLIENT_IP: contextvars.ContextVar[str | None] = contextvars.ContextVar("client_ip", default=None)
REDACT = re.compile(r"(?i)(password|contraseña|token|secret|authorization|bs-session-id|cookie)([\"']?\s*[:=]\s*[\"']?)([^\"',;\s}]+)")
LOGGER = logging.getLogger("caneit.attendance.health")


def redact(message: str) -> str:
    return REDACT.sub(lambda m: f"{m.group(1)}{m.group(2)}***", message)


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "request_id": REQUEST_ID.get(),
            "message": redact(record.getMessage()),
        }
        if record.exc_info:
            payload["exception"] = redact(self.formatException(record.exc_info))[-4000:]
        return json.dumps(payload, ensure_ascii=False)


def log_dir() -> Path:
    path = data_path(settings.log_dir)
    path.mkdir(parents=True, exist_ok=True)
    return path


_configured = False


def configure_logging() -> None:
    global _configured
    if _configured:
        return
    handler = RotatingFileHandler(log_dir() / "caneit-app.jsonl", maxBytes=settings.log_max_mb * 1024 * 1024,
                                  backupCount=settings.log_backup_count, encoding="utf-8")
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger("caneit")
    root.setLevel(logging.INFO)
    root.addHandler(handler)
    _configured = True


def new_request_id(incoming: str | None) -> str:
    if incoming and re.fullmatch(r"[A-Za-z0-9._-]{8,64}", incoming):
        return incoming
    return uuid.uuid4().hex[:16]


# ------------------------------------------------------------------ health
_biostar_cache: dict[str, Any] = {"at": 0.0, "result": None}


def _check(name: str, ok: bool | None, detail: str, **extra) -> dict[str, Any]:
    status = "ok" if ok else ("unknown" if ok is None else "fail")
    return {"layer": name, "status": status, "detail": detail, **extra}


async def _biostar_check() -> dict[str, Any]:
    if not (settings.biostar_base_url and settings.biostar_username and settings.biostar_password):
        return _check("BioStar X", None, "Integración sin configurar.")
    if time.monotonic() - _biostar_cache["at"] < 60 and _biostar_cache["result"]:
        return _biostar_cache["result"]
    from app.biostar import BioStarClient
    started = time.monotonic()
    try:
        async with BioStarClient() as client:
            await client.login(force=True)
        result = _check("BioStar X", True, "Inicio de sesión correcto.", latency_ms=int((time.monotonic() - started) * 1000))
    except Exception as exc:
        result = _check("BioStar X", False, f"{type(exc).__name__}: {redact(str(exc))[:200]}")
    _biostar_cache.update(at=time.monotonic(), result=result)
    return result


async def _local_https_check() -> dict[str, Any]:
    """The integrated HTTPS listener (0.6.0) answers /api/health on the configured port."""
    port = settings.https_port
    try:
        async with httpx.AsyncClient(verify=False, timeout=3, trust_env=False) as client:  # loopback liveness only, no data sent
            response = await client.get(f"https://127.0.0.1:{port}/api/health")
        return _check("HTTPS local", response.status_code < 500, f"HTTP {response.status_code} en el puerto {port}.")
    except Exception as exc:
        return _check("HTTPS local", None if not _running_as_service() else False,
                      f"Sin respuesta en 127.0.0.1:{port} ({type(exc).__name__}).")


FULL_COPY_STATUS: dict[str, Any] = {}
_DISK_CHECK: dict[str, Any] = {}


def disk_encryption_check() -> dict[str, Any]:
    """0.9.1: BitLocker on the system drive (where the database and keys live). Cached for 12 hours."""
    from app import winsvc
    if not winsvc.IS_WINDOWS:
        return _check("Cifrado del disco", None, "Solo se revisa en Windows.")
    now = time.monotonic()
    if _DISK_CHECK and now - _DISK_CHECK["at"] < 12 * 3600:
        return _DISK_CHECK["result"]
    try:
        drive = os.environ.get("SystemDrive", "C:")
        result = winsvc.run_hidden(["manage-bde.exe", "-status", drive], timeout=30)
        text = result.stdout.decode("utf-8", "replace") + result.stdout.decode("cp850", "replace")
        on = any(w in text for w in ("Protection On", "Protección activada", "Protecci\u00f3n activada"))
        check = _check("Cifrado del disco", on, f"BitLocker {'activo' if on else 'inactivo'} en {drive}. "
                       + ("" if on else "Actívalo: protege la base de datos, las llaves y los respaldos si roban el equipo o el disco."))
    except Exception as exc:  # noqa: BLE001
        check = _check("Cifrado del disco", None, f"No se pudo revisar BitLocker ({type(exc).__name__}).")
    _DISK_CHECK.update(at=now, result=check)
    return check


def _running_as_service() -> bool:
    return (DATA_DIR / "runtime" / "service.json").exists()


def _tunnel_check() -> dict[str, Any]:
    from app import winsvc
    if not winsvc.IS_WINDOWS:
        return _check("Cloudflare Tunnel", None, "Solo se administra en Windows.")
    info = winsvc.query(winsvc.TUNNEL_SERVICE)
    if info["state"] == "missing":
        return _check("Cloudflare Tunnel", None, "No configurado (opcional). Se configura en Sistema → Acceso remoto.")
    return _check("Cloudflare Tunnel", info["state"] == "running", f"Servicio Cloudflared: {info['label']}.")


async def health_report(db: Session) -> dict[str, Any]:
    from app import licensing
    from app.backups import latest_backup_age_hours
    from app.biostar_outbox import outbox_summary
    from app.models import BioStarEventCursor, BioStarSyncRun, EventOutbox

    checks: list[dict[str, Any]] = []
    started = time.monotonic()
    try:
        db.execute(text("SELECT 1"))
        checks.append(_check("Base de datos", True, f"{db.get_bind().dialect.name} responde.",
                             latency_ms=int((time.monotonic() - started) * 1000)))
    except Exception as exc:
        checks.append(_check("Base de datos", False, f"{type(exc).__name__}: {str(exc)[:200]}"))

    usage = shutil.disk_usage(DATA_DIR)
    free_pct = usage.free / usage.total * 100
    checks.append(_check("Disco", free_pct >= 10, f"{usage.free / 1e9:.1f} GB libres ({free_pct:.0f}%)."))
    checks.append(_check("API FastAPI", True, f"Versión {licensing.APP_VERSION} en ejecución."))
    checks.append(await _local_https_check())
    checks.append(await asyncio.to_thread(_tunnel_check))
    checks.append(await _biostar_check())

    summary = outbox_summary(db)
    backlog = sum(int(summary.get(k, 0) or 0) for k in ("queued", "retry", "processing"))
    oldest = (db.query(EventOutbox).filter(EventOutbox.status.in_(["queued", "retry", "processing"]))
              .order_by(EventOutbox.created_at).first())
    oldest_min = None
    if oldest and oldest.created_at:
        created = oldest.created_at if oldest.created_at.tzinfo else oldest.created_at.replace(tzinfo=timezone.utc)
        oldest_min = int((datetime.now(timezone.utc) - created).total_seconds() // 60)
    needs_review = int(summary.get("uncertain", 0) or 0) + int(summary.get("failed", 0) or 0) + int(summary.get("duplicate_review", 0) or 0)
    checks.append(_check("Cola hacia BioStar X", backlog < settings.alert_outbox_backlog and needs_review == 0,
                         f"{backlog} pendientes; {needs_review} requieren revisión" + (f"; el más antiguo tiene {oldest_min} min." if oldest_min is not None else "."),
                         backlog=backlog, needs_review=needs_review))

    run = db.query(BioStarSyncRun).order_by(BioStarSyncRun.started_at.desc()).first()
    checks.append(_check("Sincronización de empleados", None if not run else run.status == "success",
                         "Nunca ejecutada." if not run else f"Última: {run.status} ({run.total} empleados)."))
    cursor = db.query(BioStarEventCursor).first()
    checks.append(_check("Lectura de eventos BioStar X", None if not cursor or not cursor.last_status else cursor.last_status == "success",
                         "Nunca ejecutada." if not cursor or not cursor.last_status else f"Última: {cursor.last_status}. {cursor.last_error or ''}".strip()))

    age = latest_backup_age_hours()
    if not settings.backup_enabled:
        checks.append(_check("Respaldos", False, "Los respaldos automáticos están desactivados (BACKUP_ENABLED=false)."))
    elif age is None:
        checks.append(_check("Respaldos", None, f"Aún no hay respaldos; el primero se crea a las {settings.backup_hour}:00 o con «Respaldar ahora»."))
    else:
        checks.append(_check("Respaldos", age <= settings.alert_backup_max_age_hours, f"Último respaldo hace {age:.1f} h."))
    # 0.9.1: a copy that a ransomware attack or a broken disk on this server can't take with it.
    if not settings.backup_password:
        checks.append(_check("Respaldo cifrado fuera del servidor", False,
                             "Falta la contraseña de respaldos completos (Sistema → Respaldos). Sin ella no hay respaldo cifrado con llaves y certificado."))
    elif not settings.backup_copy_dir:
        checks.append(_check("Respaldo cifrado fuera del servidor", False,
                             "Los respaldos completos se guardan solo en este disco. Configura una carpeta en otro disco o en la red."))
    else:
        checks.append(_check("Respaldo cifrado fuera del servidor", None if not FULL_COPY_STATUS.get("last") else True,
                             f"Copia en {settings.backup_copy_dir}."))
    checks.append(await asyncio.to_thread(disk_encryption_check))
    lic = licensing.evaluate(db)
    checks.append(_check("Licencia", lic.state in ("active", "demo"), lic.message))
    checks.append(suspicious_access_check(db))

    overall = "fail" if any(c["status"] == "fail" for c in checks) else "ok"
    return {"status": overall, "checked_at": datetime.now(timezone.utc).isoformat(), "checks": checks}


# Failed sign-ins, second-step codes and password checks of the last hour, of every company. A normal day has a few;
# a password-guessing attack has many, or locks several accounts. The alert goes out once, and again when it clears.
FAILED_ACTIONS = ("auth.login_failed", "auth.2fa_failed", "mobile.login_failed", "reset.2fa_failed",
                  "reset.email_2fa_failed", "reset.email_link_invalid", "account.password_check_failed",
                  "account.confirm_2fa_failed")
SUSPICIOUS_FAILURES_HOUR = 30
SUSPICIOUS_LOCKS_HOUR = 3


def suspicious_access_check(db: Session) -> dict[str, Any]:
    from app.models import AuditLog
    since = datetime.now(timezone.utc) - timedelta(hours=1)
    recent = db.query(AuditLog).execution_options(all_tenants=True).filter(AuditLog.created_at >= since)
    failed = recent.filter(AuditLog.action.in_(FAILED_ACTIONS)).count()
    locks = recent.filter(AuditLog.action.in_(("auth.locked", "auth.locked_ip"))).count()
    return _check("Accesos sospechosos", failed < SUSPICIOUS_FAILURES_HOUR and locks < SUSPICIOUS_LOCKS_HOUR,
                  f"En la última hora: {failed} intentos fallidos y {locks} cuentas bloqueadas."
                  + (" Revisa la Bitácora de seguridad." if failed >= SUSPICIOUS_FAILURES_HOUR or locks >= SUSPICIOUS_LOCKS_HOUR else ""),
                  failed=failed, locks=locks)


_last_alert_state: dict[str, str] = {}


async def send_alerts(report: dict[str, Any], *, transport: httpx.AsyncBaseTransport | None = None) -> list[str]:
    """POST to ALERT_WEBHOOK_URL when a layer starts failing or recovers (no repeats)."""
    changes = []
    for check in report["checks"]:
        previous = _last_alert_state.get(check["layer"])
        current = check["status"]
        if current == "unknown":
            continue
        if previous is not None and previous != current or (previous is None and current == "fail"):
            changes.append(f"{'🔴' if current == 'fail' else '🟢'} {check['layer']}: {check['detail']}")
        _last_alert_state[check["layer"]] = current
    if changes:
        from app.notify import notify
        await notify("CANE-IT Attendance Hub: cambio en la salud del sistema", "\n".join(changes), transport=transport)
    for change in changes:
        LOGGER.warning("Alerta de salud: %s", change)
    return changes

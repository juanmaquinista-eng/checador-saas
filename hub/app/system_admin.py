"""«Sistema» section of the panel: services, logs, settings, HTTPS, remote access and updates."""
from __future__ import annotations

import asyncio
import base64
import binascii
import json
import os
import shutil
import sys
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
from fastapi import APIRouter, BackgroundTasks, Depends, File, HTTPException, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app import licensing, service_control, settings_store, tls, winsvc
from app.config import DATA_DIR, INSTALL_DIR, INSTALLED, data_path, settings
from app.db import get_db
from app.models import AppUser, AuditLog
from app.permissions import require_perm

from app.security import require_confirmation
router = APIRouter(prefix="/api/admin/system")
CLOUDFLARED_URL = "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-windows-amd64.exe"
TUNNEL_TOKEN = "cloudflare_tunnel_token"
FIREWALL_RULE = "CANE-IT Attendance Hub (HTTPS)"
LOG_SOURCES = {
    "app": ("logs/caneit-app.jsonl", "Aplicación"),
    "service": ("logs/service.log", "Servicio de Windows"),
    "update": ("logs/update.log", "Actualizaciones"),
}


def _audit(db: Session, admin: AppUser, action: str, details: str = "") -> None:
    db.add(AuditLog(actor_id=admin.id, action=action, entity="system", entity_id=action.split(".")[0], details=details[:500]))
    db.commit()


def _runtime() -> dict[str, Any]:
    try:
        return json.loads(data_path("runtime/service.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


# ------------------------------------------------------------------ overview & services
@router.get("/overview")
async def overview(_: AppUser = Depends(require_perm("system.view")), db: Session = Depends(get_db)):
    from app.setup_wizard import server_addresses
    runtime = _runtime()
    services = await run_in_threadpool(service_control.list_services)
    for row in services:
        if row["key"] == "api":
            row["pid"] = os.getpid()
            if not winsvc.IS_WINDOWS:
                row.update(state="running", label="En ejecución")
        if row["key"] == "tunnel":
            row["token_configured"] = bool(settings_store.get_secret(db, TUNNEL_TOKEN))
    try:
        cert = tls.describe(tls.active_paths()[0])
    except Exception as exc:
        cert = {"error": str(exc)}
    usage = shutil.disk_usage(DATA_DIR)
    return {
        "version": licensing.APP_VERSION,
        "installed": INSTALLED,
        "platform": sys.platform,
        "install_dir": str(INSTALL_DIR),
        "data_dir": str(DATA_DIR),
        "started_at": runtime.get("started_at"),
        "addresses": server_addresses(),
        "https_port": settings.https_port,
        "local_http_port": settings.local_http_port,
        "certificate": cert,
        "disk": {"free_gb": round(usage.free / 1e9, 1), "total_gb": round(usage.total / 1e9, 1)},
        "services": services,
        "update": _update_status(),
    }


@router.post("/services/{service}/{action}")
async def service_action(service: str, action: str, background: BackgroundTasks,
                         admin: AppUser = Depends(require_perm("system.edit")), db: Session = Depends(get_db)):
    if action not in ("start", "stop", "restart", "install", "uninstall"):
        raise HTTPException(422, "Acción no válida.")
    if service == "api":
        if action != "restart":
            raise HTTPException(422, "El servicio principal no se puede detener ni desinstalar desde este panel, porque el "
                                     "panel corre dentro de él. Usa el «Administrador de servicios CANE-IT» en el servidor.")
        if not _runtime():
            raise HTTPException(409, "El reinicio desde el panel solo está disponible en la instalación de Windows.")
        _audit(db, admin, "service.api.restart")
        background.add_task(_restart_soon)
        return {"restarting": True, "message": "CANE-IT se reiniciará en unos segundos. La página se reconectará sola."}
    if action in ("install", "uninstall") and service != "tunnel":
        raise HTTPException(422, "Solo se instalan o desinstalan los servicios de CANE-IT.")
    try:
        if action == "install":
            state = await run_in_threadpool(lambda: service_control.install("tunnel", token=settings_store.get_secret(db, TUNNEL_TOKEN)))
        elif action == "uninstall":
            state = await run_in_threadpool(service_control.uninstall, "tunnel")
        else:
            state = await run_in_threadpool(service_control.control, service, action)
    except RuntimeError as exc:
        raise HTTPException(409, str(exc))
    _audit(db, admin, f"service.{service}.{action}")
    return state


class StartTypeIn(BaseModel):
    mode: str


@router.put("/services/{service}/start-type")
async def service_start_type(service: str, payload: StartTypeIn, admin: AppUser = Depends(require_perm("system.edit")), db: Session = Depends(get_db)):
    if service == "api" and payload.mode == "disabled":
        raise HTTPException(422, "Deshabilitar el servicio principal solo se permite desde el Administrador de servicios.")
    try:
        state = await run_in_threadpool(service_control.set_start_type, service, payload.mode)
    except RuntimeError as exc:
        raise HTTPException(409, str(exc))
    _audit(db, admin, f"service.{service}.start_type", payload.mode)
    return state


async def _restart_soon() -> None:
    from app.server import request_restart
    await asyncio.sleep(1.0)
    request_restart()


# ------------------------------------------------------------------ logs
@router.get("/logs")
def read_logs(source: str = "app", lines: int = 300, level: str = "", q: str = "", _: AppUser = Depends(require_perm("system.view"))):
    if source not in LOG_SOURCES:
        raise HTTPException(404, "Bitácora desconocida.")
    lines = max(20, min(lines, 2000))
    path = data_path(LOG_SOURCES[source][0])
    if not path.exists():
        return {"source": source, "title": LOG_SOURCES[source][1], "entries": [], "file": str(path)}
    tail: deque[str] = deque(maxlen=lines * 4 if (level or q) else lines)
    with path.open("r", encoding="utf-8", errors="replace") as stream:
        for raw in stream:
            tail.append(raw.rstrip("\n"))
    entries = []
    for raw in tail:
        entry: dict[str, Any]
        try:
            entry = json.loads(raw) if source == "app" else {"message": raw}
        except ValueError:
            entry = {"message": raw}
        if level and entry.get("level", "").upper() != level.upper():
            continue
        if q and q.lower() not in raw.lower():
            continue
        entries.append(entry)
    return {"source": source, "title": LOG_SOURCES[source][1], "entries": entries[-lines:], "file": str(path)}


@router.get("/logs/{source}/download")
def download_log(source: str, _: AppUser = Depends(require_perm("system.view"))):
    if source not in LOG_SOURCES:
        raise HTTPException(404, "Bitácora desconocida.")
    path = data_path(LOG_SOURCES[source][0])
    if not path.exists():
        raise HTTPException(404, "Todavía no hay registros.")
    return FileResponse(path, filename=path.name, media_type="text/plain")


# ------------------------------------------------------------------ settings
@router.get("/settings")
def get_settings(_: AppUser = Depends(require_perm("system.view"))):
    return {group: settings_store.public_view(group) for group in settings_store.GROUPS if group != "biostar"}


@router.put("/settings/{group}", dependencies=[Depends(require_confirmation)])
def put_settings(group: str, payload: dict, admin: AppUser = Depends(require_perm("system.edit")), db: Session = Depends(get_db)):
    if group not in settings_store.GROUPS or group == "biostar":
        raise HTTPException(404, "Grupo de configuración desconocido.")
    unknown = set(payload) - set(settings_store.GROUPS[group])
    if unknown:
        raise HTTPException(422, f"Campos no válidos para este grupo: {', '.join(sorted(unknown))}.")
    if group == "network" and "https_port" in payload:
        port = int(payload["https_port"])
        if not (1 <= port <= 65535) or port == settings.local_http_port:
            raise HTTPException(422, "Puerto HTTPS no válido.")
    try:
        changed = settings_store.save(db, payload, actor_id=admin.id, action=f"settings.{group}")
    except settings_store.SettingsError as exc:
        raise HTTPException(422, str(exc))
    if "https_port" in changed and winsvc.IS_WINDOWS:
        winsvc.run_hidden(["netsh", "advfirewall", "firewall", "set", "rule", f"name={FIREWALL_RULE}", "new",
                           f"localport={settings.https_port}"], timeout=30)
    return {"changed": changed, "restart_required": bool(set(changed) & settings_store.RESTART_FIELDS),
            "values": settings_store.public_view(group)}


@router.post("/alerts/test")
async def test_alerts(admin: AppUser = Depends(require_perm("system.edit")), db: Session = Depends(get_db)):
    from app.notify import notify
    results = await notify("CANE-IT Attendance Hub: prueba de alertas",
                           f"Mensaje de prueba enviado por {admin.full_name} el {datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC.")
    if not results:
        raise HTTPException(422, "Configura primero un webhook HTTPS o un servidor de correo.")
    _audit(db, admin, "alerts.test", json.dumps(results, ensure_ascii=False))
    return results


# ------------------------------------------------------------------ HTTPS certificate
@router.get("/tls")
def tls_info(_: AppUser = Depends(require_perm("system.view"))):
    cert, _key = tls.active_paths()
    return {"custom": bool(settings.tls_cert_file), **tls.describe(cert)}


@router.get("/tls/certificate.crt")
def tls_download(_: AppUser = Depends(require_perm("system.view"))):
    cert, _key = tls.active_paths()
    return FileResponse(cert, filename="caneit-attendance-hub.crt", media_type="application/x-x509-ca-cert")


@router.get("/tls/ca.crt")
def tls_ca_download(_: AppUser = Depends(require_perm("system.view"))):
    """0.9.1: the server's local certificate authority, to install on the staff computers (no browser warnings)."""
    cert, _key = tls.ensure_local_ca()
    path, _ = tls.ca_paths()
    return FileResponse(path, filename="CANE-IT-certificado-raiz.crt", media_type="application/x-x509-ca-cert")


@router.post("/tls", dependencies=[Depends(require_confirmation)])
async def tls_upload(certificate: UploadFile = File(...), private_key: UploadFile = File(...),
                     admin: AppUser = Depends(require_perm("system.edit")), db: Session = Depends(get_db)):
    try:
        cert_rel, key_rel = tls.install_custom(await certificate.read(200_000), await private_key.read(50_000))
    except tls.CertificateError as exc:
        raise HTTPException(422, str(exc))
    settings_store.save(db, {"tls_cert_file": cert_rel, "tls_key_file": key_rel}, actor_id=admin.id, action="tls.custom")
    return {"restart_required": True, **tls.describe(data_path(cert_rel))}


@router.delete("/tls", dependencies=[Depends(require_confirmation)])
def tls_reset(admin: AppUser = Depends(require_perm("system.edit")), db: Session = Depends(get_db)):
    settings_store.save(db, {"tls_cert_file": "", "tls_key_file": ""}, actor_id=admin.id, action="tls.selfsigned")
    cert, _ = tls.ensure_self_signed()
    return {"restart_required": True, **tls.describe(cert)}


# ------------------------------------------------------------------ Cloudflare Tunnel (token mode)
class TunnelIn(BaseModel):
    token: str = Field(min_length=40, max_length=4000)


def validate_tunnel_token(token: str) -> dict[str, str]:
    token = "".join(token.split())
    if token.lower().startswith("cloudflared"):
        token = token.split()[-1]
    try:
        padded = token + "=" * (-len(token) % 4)
        data = json.loads(base64.b64decode(padded, validate=False))
    except (binascii.Error, ValueError, UnicodeDecodeError):
        raise ValueError("El token no tiene el formato de Cloudflare. Cópialo completo desde Zero Trust → Networks → Tunnels.")
    if not all(k in data for k in ("a", "t", "s")):
        raise ValueError("El token de Cloudflare está incompleto.")
    return {"account": str(data["a"]), "tunnel_id": str(data["t"])}


find_cloudflared = service_control.find_cloudflared
verify_cloudflared_signature = service_control.verify_cloudflared_signature


async def download_cloudflared() -> Path:
    return await run_in_threadpool(service_control.download_cloudflared)


@router.get("/tunnel")
async def tunnel_status(_: AppUser = Depends(require_perm("system.view")), db: Session = Depends(get_db)):
    token = settings_store.get_secret(db, TUNNEL_TOKEN)
    info = validate_tunnel_token(token) if token else None
    binary = find_cloudflared()
    return {
        "token_configured": bool(token),
        "tunnel_id": info["tunnel_id"] if info else None,
        "binary": str(binary) if binary else None,
        "service": await run_in_threadpool(winsvc.query, winsvc.TUNNEL_SERVICE),
        "origin_url": f"http://localhost:{settings.local_http_port}",
    }


@router.put("/tunnel", dependencies=[Depends(require_confirmation)])
async def tunnel_configure(payload: TunnelIn, admin: AppUser = Depends(require_perm("system.edit")), db: Session = Depends(get_db)):
    try:
        info = validate_tunnel_token(payload.token)
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    token = "".join(payload.token.split())
    if token.lower().startswith("cloudflared"):
        token = token.split()[-1]
    settings_store.set_secret(db, TUNNEL_TOKEN, token)
    if not winsvc.IS_WINDOWS:
        _audit(db, admin, "tunnel.token_saved", info["tunnel_id"])
        return {"saved": True, "installed": False, "message": "Token guardado. El servicio solo se instala en Windows."}
    try:
        binary = find_cloudflared() or await download_cloudflared()
        await run_in_threadpool(_install_tunnel_service, binary, token)
    except (RuntimeError, httpx.HTTPError, OSError) as exc:
        raise HTTPException(502, f"Token guardado, pero no se pudo instalar el servicio: {exc}")
    _audit(db, admin, "tunnel.installed", info["tunnel_id"])
    return {"saved": True, "installed": True, "service": await run_in_threadpool(winsvc.query, winsvc.TUNNEL_SERVICE)}


_install_tunnel_service = service_control.install_tunnel_service


@router.post("/tunnel/binary", dependencies=[Depends(require_confirmation)])
async def tunnel_binary(file: UploadFile = File(...), admin: AppUser = Depends(require_perm("system.edit")), db: Session = Depends(get_db)):
    """For servers without direct internet to GitHub: upload cloudflared-windows-amd64.exe."""
    target = data_path("bin/cloudflared.exe")
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_suffix(".upload")
    content = await file.read(120 * 1024 * 1024)
    if not content.startswith(b"MZ"):
        raise HTTPException(415, "El archivo no es un ejecutable de Windows.")
    temp.write_bytes(content)
    try:
        await run_in_threadpool(verify_cloudflared_signature, temp)
    except RuntimeError as exc:
        temp.unlink(missing_ok=True)
        raise HTTPException(422, str(exc))
    os.replace(temp, target)
    _audit(db, admin, "tunnel.binary_uploaded", f"{len(content)} bytes")
    return {"binary": str(target)}


@router.delete("/tunnel", dependencies=[Depends(require_confirmation)])
async def tunnel_remove(admin: AppUser = Depends(require_perm("system.edit")), db: Session = Depends(get_db)):
    binary = find_cloudflared()
    if winsvc.IS_WINDOWS and binary and (await run_in_threadpool(winsvc.query, winsvc.TUNNEL_SERVICE))["state"] != "missing":
        await run_in_threadpool(lambda: winsvc.run_hidden([str(binary), "service", "uninstall"], timeout=90))
    settings_store.set_secret(db, TUNNEL_TOKEN, None)
    _audit(db, admin, "tunnel.removed")
    return {"removed": True}


# ------------------------------------------------------------------ restore a backup
@router.post("/backups/{name}/restore", dependencies=[Depends(require_confirmation)])
def restore_backup(name: str, admin: AppUser = Depends(require_perm("system.edit")), db: Session = Depends(get_db)):
    from app.backups import backup_dir, sqlite_path
    if not (winsvc.IS_WINDOWS and INSTALLED):
        raise HTTPException(409, "La restauración desde el panel solo está disponible en la instalación de Windows.")
    if sqlite_path() is None:
        raise HTTPException(409, "Con PostgreSQL restaura con pg_restore desde las herramientas de PostgreSQL.")
    path = backup_dir() / Path(name).name
    if not path.exists() or path.suffix != ".db" or not path.name.startswith("caneit-"):
        raise HTTPException(404, "No existe ese respaldo.")
    _audit(db, admin, "backup.restore_requested", path.name)
    script = INSTALL_DIR / "app" / "scripts" / "restore_backup.py"
    winsvc.spawn_detached([sys.executable, "-E", "-s", str(script), str(path)], cwd=str(INSTALL_DIR / "app"))
    return {"started": True, "message": "Restaurando. CANE-IT volverá en menos de un minuto."}


# ------------------------------------------------------------------ updates
def _update_status() -> dict[str, Any]:
    try:
        return json.loads(data_path("updates/last.json").read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}


@router.get("/update")
def update_status(_: AppUser = Depends(require_perm("system.view"))):
    return {"version": licensing.APP_VERSION, "last": _update_status()}


@router.post("/update", dependencies=[Depends(require_confirmation)])
async def update_upload(request: Request, file: UploadFile = File(...), admin: AppUser = Depends(require_perm("system.edit")),
                        db: Session = Depends(get_db)):
    """Upload a newer CANE-IT-AttendanceHub-Setup-x.y.z.exe; it runs silently with backup and rollback.

    0.9.1: the installer runs with the service's rights, so it is accepted only from the server itself (whoever sits
    there is already a Windows administrator) and after confirming password + two-step code.
    """
    from app.setup_wizard import is_local_request
    if not is_local_request(request):
        raise HTTPException(403, "Por seguridad, las actualizaciones solo se instalan desde el propio servidor: abre "
                                 "https://localhost en ese equipo o usa el Administrador de servicios CANE-IT.")
    if not (winsvc.IS_WINDOWS and INSTALLED):
        raise HTTPException(409, "La actualización desde el panel solo está disponible en la instalación de Windows.")
    name = Path(file.filename or "").name
    if not name.lower().endswith(".exe") or "attendancehub" not in name.lower().replace("-", "").replace("_", ""):
        raise HTTPException(422, "Sube el instalador oficial: CANE-IT-AttendanceHub-Setup-<versión>.exe.")
    target_dir = data_path("updates")
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / f"setup-{datetime.now(timezone.utc):%Y%m%d-%H%M%S}.exe"
    size = 0
    with target.open("wb") as stream:
        while chunk := await file.read(1024 * 1024):
            size += len(chunk)
            if size > 400 * 1024 * 1024:
                stream.close()
                target.unlink(missing_ok=True)
                raise HTTPException(413, "El archivo es demasiado grande.")
            stream.write(chunk)
    with target.open("rb") as stream:
        if stream.read(2) != b"MZ":
            target.unlink(missing_ok=True)
            raise HTTPException(415, "El archivo no es un instalador de Windows.")
    from app.backups import create_backup
    try:
        backup = await run_in_threadpool(create_backup, "pre-actualizacion")
    except Exception as exc:
        raise HTTPException(500, f"No se pudo crear el respaldo previo; no se actualizó: {exc}")
    data_path("updates/last.json").write_text(json.dumps({
        "status": "running", "started_at": datetime.now(timezone.utc).isoformat(), "from_version": licensing.APP_VERSION,
        "installer": target.name, "backup": backup.get("file"),
    }, ensure_ascii=False), encoding="utf-8")
    _audit(db, admin, "update.started", f"{name} ({size} bytes)")
    winsvc.spawn_detached([str(target), "/S", "/UPDATE"], cwd=str(target_dir))
    return {"started": True, "message": "Actualización en curso. El servicio se detendrá y volverá en 1 a 3 minutos."}

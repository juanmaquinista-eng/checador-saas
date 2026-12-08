"""«Administrador de servicios CANE-IT»: desktop app for the server.

Runs as its own elevated process (started by caneit-manager.exe, which asks for
administrator rights), independent from the main service, so it can stop,
start, install and uninstall every CANE-IT service. The window is Microsoft
Edge in app mode (no address bar, own icon) showing a page served only on
127.0.0.1 and protected with a one-time key. Closing the window ends the app.
"""
from __future__ import annotations

import asyncio
import json
import os
import secrets
import shutil
import socket
import subprocess
import sys
import time
import webbrowser
from pathlib import Path

if os.name == "nt" and not os.environ.get("CANEIT_DATA_DIR"):
    os.environ["CANEIT_DATA_DIR"] = str(Path(os.environ.get("ProgramData", r"C:\ProgramData")) / "CANE-IT" / "AttendanceHub")

import uvicorn  # noqa: E402
from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile  # noqa: E402
from fastapi.concurrency import run_in_threadpool  # noqa: E402
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse  # noqa: E402
from pydantic import BaseModel  # noqa: E402

from app import service_control, winsvc  # noqa: E402
from app.config import DATA_DIR, INSTALL_DIR, data_path, settings  # noqa: E402

STATIC = Path(__file__).parent / "static"
KEY = secrets.token_urlsafe(32)
COOKIE = "caneit_manager"
IDLE_SECONDS = 45
_last_ping = time.monotonic()

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)


def guard(request: Request) -> None:
    if request.client is None or request.client.host not in ("127.0.0.1", "::1", "testclient"):
        raise HTTPException(403, "Solo disponible en este equipo.")
    if not secrets.compare_digest(request.cookies.get(COOKIE, ""), KEY):
        raise HTTPException(401, "Abre el Administrador de servicios desde su acceso directo.")


@app.middleware("http")
async def headers(request: Request, call_next):
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Content-Security-Policy"] = "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:"
    return response


@app.get("/", include_in_schema=False)
def index(request: Request, k: str = ""):
    if k and secrets.compare_digest(k, KEY):
        response = RedirectResponse("/", status_code=303)
        response.set_cookie(COOKIE, KEY, httponly=True, samesite="strict")
        return response
    guard(request)
    return FileResponse(STATIC / "manager.html")


@app.get("/static/{name}", include_in_schema=False)
def static(name: str):
    if name not in ("styles.css", "ui.css", "manager.js", "manager.css"):
        raise HTTPException(404)
    return FileResponse(STATIC / name)


@app.get("/icon.png", include_in_schema=False)
def icon():
    for path in (INSTALL_DIR / "caneit.png", Path(__file__).parents[1] / "windows" / "assets" / "caneit.png"):
        if path.exists():
            return FileResponse(path)
    raise HTTPException(404)


@app.post("/api/ping", dependencies=[Depends(guard)])
def ping():
    global _last_ping
    _last_ping = time.monotonic()
    return {"ok": True}


def _version() -> str:
    for path in (INSTALL_DIR / "app" / "VERSION.txt", Path(__file__).parents[1] / "VERSION.txt"):
        if path.exists():
            return path.read_text(encoding="utf-8").strip()
    return "?"


@app.get("/api/overview", dependencies=[Depends(guard)])
async def overview():
    services = await run_in_threadpool(service_control.list_services)
    token = await run_in_threadpool(_tunnel_token)
    for row in services:
        if row["key"] == "tunnel":
            row["token_configured"] = bool(token)
    usage = shutil.disk_usage(DATA_DIR) if DATA_DIR.exists() else None
    return {
        "computer": socket.gethostname(),
        "version": _version(),
        "windows": winsvc.IS_WINDOWS,
        "install_dir": str(INSTALL_DIR),
        "data_dir": str(DATA_DIR),
        "panel_url": f"https://localhost:{settings.https_port}/",
        "disk": {"free_gb": round(usage.free / 1e9, 1), "total_gb": round(usage.total / 1e9, 1)} if usage else None,
        "services": services,
    }


def _tunnel_token() -> str | None:
    try:
        from app import settings_store
        from app.db import SessionLocal
        db = SessionLocal()
        try:
            return settings_store.get_secret(db, service_control.TUNNEL_TOKEN)
        finally:
            db.close()
    except Exception:
        return None


def _save_tunnel_token(token: str) -> None:
    from app import settings_store
    from app.db import SessionLocal
    db = SessionLocal()
    try:
        settings_store.set_secret(db, service_control.TUNNEL_TOKEN, token)
    finally:
        db.close()


def _panel_accounts() -> list[dict]:
    from app.db import SessionLocal
    from app.models import AppUser, Role
    db = SessionLocal()
    try:
        users = (db.query(AppUser).filter(AppUser.role.in_([Role.ADMIN, Role.SUPERVISOR]))
                 .order_by(AppUser.role, AppUser.full_name).all())
        return [{"id": u.id, "username": u.username, "full_name": u.full_name, "is_admin": u.role == Role.ADMIN,
                 "active": u.active, "totp_enabled": bool(u.totp_enabled),
                 "locked": bool(u.locked_until) and u.failed_logins == 0} for u in users]
    finally:
        db.close()


def _local_reset(user_id: int, password: bool, two_factor: bool) -> dict:
    """Last-resort recovery on the server itself (the manager already runs as Windows administrator)."""
    from app.account import close_sessions, new_temporary_password, set_password
    from app.db import SessionLocal
    from app.models import AppUser, Role
    from app.services import audit
    db = SessionLocal()
    try:
        user = db.get(AppUser, user_id)
        if not user or user.role not in (Role.ADMIN, Role.SUPERVISOR):
            raise HTTPException(404, "Cuenta no encontrada.")
        result: dict = {"username": user.username}
        windows_user = os.environ.get("USERNAME", "desconocido")
        if password:
            temporary = new_temporary_password()
            set_password(user, temporary, temporary=True)
            result["temporary_password"] = temporary
            audit(db, None, "manager.reset_password", "user", str(user.id),
                  f"Restablecida en el servidor por el usuario de Windows «{windows_user}»; cambio obligatorio.")
        if two_factor:
            user.totp_enabled, user.totp_secret, user.recovery_codes = False, None, None
            close_sessions(user)
            audit(db, None, "manager.reset_2fa", "user", str(user.id),
                  f"Restablecida en el servidor por el usuario de Windows «{windows_user}».")
        user.active = True if user.role == Role.ADMIN else user.active
        user.locked_until, user.failed_logins = None, 0
        db.commit()
        _log(f"Restablecimiento local de la cuenta {user.username}: contraseña={password}, dos pasos={two_factor}")
        return result
    finally:
        db.close()


class ResetIn(BaseModel):
    password: bool = True
    two_factor: bool = False


@app.get("/api/accounts", dependencies=[Depends(guard)])
async def accounts():
    try:
        return await run_in_threadpool(_panel_accounts)
    except Exception as exc:  # noqa: BLE001 - e.g. the database is not reachable yet
        raise HTTPException(503, f"No se pudo leer la base de datos: {exc}")


@app.post("/api/accounts/{user_id}/reset", dependencies=[Depends(guard)])
async def reset_account(user_id: int, payload: ResetIn):
    if not payload.password and not payload.two_factor:
        raise HTTPException(422, "Elige qué quieres restablecer.")
    return await run_in_threadpool(_local_reset, user_id, payload.password, payload.two_factor)


# ------------------------------------------------------------------ restore a complete backup (0.7.2)
def _restore_full(upload: Path, password: str) -> dict:
    from app import full_backup
    manifest = full_backup.stage_restore(upload, password)
    _log(f"Respaldo completo del {manifest.get('created_at')} verificado; restaurando.")
    service_control.control("api", "stop")
    try:
        result = full_backup.apply_staged_restore()
    finally:
        try:
            service_control.control("api", "start")
        except Exception as exc:  # noqa: BLE001 - reported below, the files are already in place
            _log(f"No se pudo iniciar el servicio después de restaurar: {exc}")
    _log(f"Respaldo completo restaurado; lo anterior quedó en {result['previous']}.")
    return {**result, "files": len(manifest.get("files", [])), "host": manifest.get("host")}


@app.post("/api/restore-full", dependencies=[Depends(guard)])
async def restore_full(file: UploadFile = File(...), password: str = Form(..., max_length=200)):
    from app import full_backup
    target = full_backup.upload_target()
    try:
        with target.open("wb") as sink:
            while chunk := await file.read(1024 * 1024):
                sink.write(chunk)
        return await run_in_threadpool(_restore_full, target, password)
    except full_backup.FullBackupError as exc:
        raise HTTPException(422, str(exc))
    except service_control.ServiceError as exc:
        raise HTTPException(409, str(exc))
    finally:
        target.unlink(missing_ok=True)


def _log(action: str) -> None:
    path = data_path("logs/service.log")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as stream:
            stream.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} [Administrador de servicios] {action}\n")
    except OSError:
        pass


class ActionIn(BaseModel):
    token: str | None = None
    mode: str | None = None


@app.post("/api/services/{key}/{action}", dependencies=[Depends(guard)])
async def service_action(key: str, action: str, payload: ActionIn | None = None):
    payload = payload or ActionIn()
    try:
        if action in ("start", "stop", "restart"):
            result = await run_in_threadpool(service_control.control, key, action)
        elif action == "start-type":
            result = await run_in_threadpool(service_control.set_start_type, key, payload.mode or "")
        elif action == "install":
            token = None
            if key == "tunnel":
                token = payload.token.strip() if payload.token else await run_in_threadpool(_tunnel_token)
                if payload.token:
                    from app.system_admin import validate_tunnel_token
                    try:
                        validate_tunnel_token(token)
                    except ValueError as exc:
                        raise HTTPException(422, str(exc))
                    await run_in_threadpool(_save_tunnel_token, token)
            result = await run_in_threadpool(lambda: service_control.install(key, token=token))
        elif action == "uninstall":
            result = await run_in_threadpool(service_control.uninstall, key)
        else:
            raise HTTPException(422, "Acción no válida.")
    except service_control.ServiceError as exc:
        raise HTTPException(409, str(exc))
    except RuntimeError as exc:
        raise HTTPException(409, str(exc))
    _log(f"{action} {key} → {result.get('state')}")
    return result


@app.get("/api/logs/{source}", dependencies=[Depends(guard)])
def logs(source: str, lines: int = 300):
    try:
        return {"lines": service_control.tail(source, max(20, min(lines, 2000)))}
    except service_control.ServiceError as exc:
        raise HTTPException(404, str(exc))


@app.post("/api/open/{target}", dependencies=[Depends(guard)])
def open_target(target: str):
    paths = {"data": DATA_DIR, "logs": data_path("logs"), "backups": data_path("backups"), "program": INSTALL_DIR}
    if target == "panel":
        webbrowser.open(f"https://localhost:{settings.https_port}/")
        return {"ok": True}
    if target not in paths:
        raise HTTPException(404)
    if os.name == "nt":
        os.startfile(str(paths[target]))  # type: ignore[attr-defined]
    return {"ok": True}


# ------------------------------------------------------------------ window
def _edge() -> str | None:
    for base in (os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramFiles"), os.environ.get("LOCALAPPDATA")):
        if base:
            path = Path(base) / "Microsoft" / "Edge" / "Application" / "msedge.exe"
            if path.exists():
                return str(path)
    return None


def open_window(url: str) -> None:
    edge = _edge()
    if edge:
        # Edge may relaunch itself without administrator rights, so its profile
        # must live where the signed-in user can write (not in ProgramData).
        base = os.environ.get("LOCALAPPDATA") or str(Path.home())
        profile = Path(base) / "CANE-IT" / "manager-window"
        profile.mkdir(parents=True, exist_ok=True)
        subprocess.Popen([edge, f"--app={url}", f"--user-data-dir={profile}", "--no-first-run",
                          "--window-size=1240,840", "--disable-features=Translate"],
                         creationflags=winsvc.NO_WINDOW if winsvc.IS_WINDOWS else 0)
    else:
        webbrowser.open(url)


async def _idle_watch(server: uvicorn.Server) -> None:
    started = time.monotonic()
    while True:
        await asyncio.sleep(5)
        idle = time.monotonic() - _last_ping
        if (_last_ping > started and idle > IDLE_SECONDS) or (time.monotonic() - started > 120 and idle > 120):
            server.should_exit = True
            return


async def serve(open_ui: bool = True) -> None:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_config=None, access_log=False, lifespan="off")
    server = uvicorn.Server(config)
    task = asyncio.create_task(server.serve())
    while not server.started:
        await asyncio.sleep(0.1)
        if task.done():
            return
    if open_ui:
        open_window(f"http://127.0.0.1:{port}/?k={KEY}")
    else:
        print(f"http://127.0.0.1:{port}/?k={KEY}", flush=True)
    watcher = asyncio.create_task(_idle_watch(server))
    await task
    watcher.cancel()


def _report_crash() -> None:
    import traceback
    text = traceback.format_exc()
    target = data_path("logs/manager.log")
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("a", encoding="utf-8") as stream:
            stream.write(f"--- {time.strftime('%Y-%m-%d %H:%M:%S')}\n{text}\n")
    except OSError:
        target = Path(os.environ.get("TEMP", ".")) / "caneit-manager.log"
        target.write_text(text, encoding="utf-8")
    if os.name == "nt":
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, "El Administrador de servicios CANE-IT no pudo abrir.\n\n"
                                         f"{text.strip().splitlines()[-1][:300]}\n\nDetalle guardado en:\n{target}\n\n"
                                         "Usa «Diagnóstico de CANE-IT» en el menú Inicio para enviarlo a soporte.",
                                         "CANE-IT", 0x10)


def main() -> None:
    try:
        if os.name == "nt":
            import ctypes
            ctypes.windll.kernel32.CreateMutexW(None, False, "Global\\CANEIT-ServiceManager")
            if ctypes.windll.kernel32.GetLastError() == 183:
                ctypes.windll.user32.MessageBoxW(None, "El Administrador de servicios CANE-IT ya está abierto.",
                                                 "CANE-IT", 0x40)
                return
        asyncio.run(serve(open_ui="--print-url" not in sys.argv))
    except Exception:
        _report_crash()
        raise


if __name__ == "__main__":
    main()

"""Entry point of the Windows service (and of `python -m app.server` anywhere).

- HTTPS on 0.0.0.0:<https_port> for browsers and phones on the local network.
- HTTP on 127.0.0.1:<local_http_port> only, for cloudflared and the tray icon.
- Stops cleanly when the service host creates the stop file.
- Exit code 3 asks the service host for a quick restart (used after saving
  settings that need one, such as the HTTPS port or certificate).
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
import time
from datetime import datetime, timezone

PROCESS_START = time.monotonic()

import uvicorn  # noqa: E402

from app.config import data_path, settings  # noqa: E402

LOGGER = logging.getLogger("caneit.attendance.server")
RESTART_EXIT_CODE = 3
IMPORTS_DONE = PROCESS_START
_restart_requested = False
_servers: list[uvicorn.Server] = []


class LocalListener:
    """0.9.1: marks every request that arrived on the loopback HTTP listener (cloudflared and the tray).

    uvicorn replaces the client address with the one in X-Forwarded-For on this listener, so the client IP can't tell
    a Cloudflare request apart from a local one. The listener can.
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") in ("http", "websocket"):
            scope["caneit_listener"] = "local"
        await self.app(scope, receive, send)


def stop_file():
    return data_path("runtime/stop.request")


def request_restart() -> None:
    """Called by the panel: finish the current responses, then exit with code 3."""
    global _restart_requested
    _restart_requested = True
    for server in _servers:
        server.should_exit = True


def _load_settings_from_db() -> None:
    from app.db import SessionLocal
    from app import settings_store
    db = SessionLocal()
    try:
        settings_store.load_overrides(db)
    except Exception as exc:  # fresh install: tables are created by the app lifespan
        LOGGER.info("Configuración inicial (sin valores guardados todavía): %s", type(exc).__name__)
    finally:
        db.close()


async def _watch_stop_file() -> None:
    path = stop_file()
    while not all(s.should_exit for s in _servers):
        if path.exists():
            LOGGER.info("Solicitud de detención recibida del servicio de Windows.")
            for server in _servers:
                server.should_exit = True
            return
        await asyncio.sleep(1)


def _write_runtime(https_port: int, http_port: int, cert: str, ready_seconds: float | None = None) -> None:
    path = data_path("runtime/service.json")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "pid": os.getpid(), "started_at": datetime.now(timezone.utc).isoformat(),
        "https_port": https_port, "local_http_port": http_port, "certificate": cert, "ready_seconds": ready_seconds,
    }, indent=2), encoding="utf-8")


async def serve() -> int:
    global IMPORTS_DONE
    from app import tls
    from app.observability import configure_logging
    from app.main import app
    IMPORTS_DONE = time.monotonic()

    configure_logging()
    for directory in ("runtime", "logs", "backups", "security", "branding", "updates"):
        data_path(directory).mkdir(parents=True, exist_ok=True)
    try:
        stop_file().unlink()
    except FileNotFoundError:
        pass
    _load_settings_from_db()
    try:
        cert, key = tls.active_paths()
    except Exception as exc:
        LOGGER.error("Certificado configurado no válido (%s); se usa el autofirmado.", exc)
        cert, key = tls.ensure_self_signed()

    https = uvicorn.Config(app, host="0.0.0.0", port=settings.https_port, ssl_certfile=str(cert), ssl_keyfile=str(key),
                           proxy_headers=False, log_config=None, access_log=False, server_header=False, lifespan="on",
                           timeout_graceful_shutdown=3)
    local = uvicorn.Config(LocalListener(app), host="127.0.0.1", port=settings.local_http_port, proxy_headers=True,
                           forwarded_allow_ips="127.0.0.1", log_config=None, access_log=False, server_header=False,
                           lifespan="off", timeout_graceful_shutdown=3)
    _servers[:] = [uvicorn.Server(https), uvicorn.Server(local)]
    _write_runtime(settings.https_port, settings.local_http_port, str(cert))
    prepared = time.monotonic()
    LOGGER.info("CANE-IT escuchando en https://0.0.0.0:%s y http://127.0.0.1:%s", settings.https_port, settings.local_http_port)

    main_task = asyncio.create_task(_servers[0].serve())
    while not _servers[0].started and not main_task.done():
        await asyncio.sleep(0.05)  # lifespan (migrations) runs on the HTTPS server first
    local_task = asyncio.create_task(_servers[1].serve())
    ready = round(time.monotonic() - PROCESS_START, 1)
    LOGGER.info("CANE-IT listo en %.1f s (importaciones %.1f s, configuración y certificado %.1f s, base de datos %.1f s).",
                ready, IMPORTS_DONE - PROCESS_START, prepared - IMPORTS_DONE, time.monotonic() - prepared)
    _write_runtime(settings.https_port, settings.local_http_port, str(cert), ready_seconds=ready)
    watcher = asyncio.create_task(_watch_stop_file())
    await main_task
    _servers[1].should_exit = True
    await local_task
    watcher.cancel()
    if not _servers[0].started:
        LOGGER.error("El servidor HTTPS no pudo iniciar (¿puerto %s ocupado?).", settings.https_port)
        return 1
    return RESTART_EXIT_CODE if _restart_requested else 0


def main() -> int:
    return asyncio.run(serve())


if __name__ == "__main__":
    sys.exit(main())

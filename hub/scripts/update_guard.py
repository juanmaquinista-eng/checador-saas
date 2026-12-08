"""Helper the installer runs during an update (never shown to the user).

  update_guard.py backup                 -> backup of the database before files change
  update_guard.py wait --version 0.6.0   -> exit 0 when the new version answers healthy
  update_guard.py restore                -> put the pre-update database back (rollback)
  update_guard.py report <status> [msg]  -> write updates/last.json for the web panel
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config import data_path, settings  # noqa: E402


def _log(message: str) -> None:
    path = data_path("logs/update.log")
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as stream:
        stream.write(f"{datetime.now():%Y-%m-%d %H:%M:%S} {message}\n")


def _pending_path() -> Path:
    return data_path("updates/pending.json")


def backup() -> int:
    from app.backups import create_backup
    try:
        info = create_backup("pre-actualizacion")
    except Exception as exc:  # a database that does not exist yet is fine on a first install
        _log(f"Respaldo previo omitido: {exc}")
        return 0
    _pending_path().parent.mkdir(parents=True, exist_ok=True)
    _pending_path().write_text(json.dumps(info, ensure_ascii=False), encoding="utf-8")
    _log(f"Respaldo previo creado: {info.get('file')}")
    return 0


def wait(version: str, timeout: int) -> int:
    import httpx
    url = f"http://127.0.0.1:{settings.local_http_port}/api/health"
    deadline = time.monotonic() + timeout
    last = ""
    while time.monotonic() < deadline:
        try:
            response = httpx.get(url, timeout=4, trust_env=False)
            if response.status_code == 200 and response.json().get("version") == version:
                _log(f"Versión {version} en línea y saludable.")
                return 0
            last = f"HTTP {response.status_code} {response.text[:120]}"
        except Exception as exc:
            last = type(exc).__name__
        time.sleep(3)
    _log(f"La versión {version} no respondió en {timeout} s ({last}).")
    return 1


def restore() -> int:
    from app.backups import restore_sqlite, sqlite_path
    try:
        info = json.loads(_pending_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        _log("No hay respaldo previo que restaurar.")
        return 0
    if sqlite_path() is None:
        _log("Base PostgreSQL: se revierte solo el programa. Restaura el respaldo manualmente si la migración cambió datos.")
        return 0
    restore_sqlite(Path(info["path"]))
    _log(f"Base de datos restaurada desde {info.get('file')}.")
    return 0


def report(status: str, message: str) -> int:
    path = data_path("updates/last.json")
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        current = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        current = {}
    current.update({"status": status, "message": message, "finished_at": datetime.now(timezone.utc).isoformat()})
    path.write_text(json.dumps(current, ensure_ascii=False), encoding="utf-8")
    if status == "success":
        _pending_path().unlink(missing_ok=True)
    _log(f"Resultado: {status}. {message}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("backup")
    w = sub.add_parser("wait")
    w.add_argument("--version", required=True)
    w.add_argument("--timeout", type=int, default=150)
    sub.add_parser("restore")
    r = sub.add_parser("report")
    r.add_argument("status")
    r.add_argument("message", nargs="?", default="")
    args = parser.parse_args()
    if args.command == "backup":
        return backup()
    if args.command == "wait":
        return wait(args.version, args.timeout)
    if args.command == "restore":
        return restore()
    return report(args.status, args.message)


if __name__ == "__main__":
    sys.exit(main())

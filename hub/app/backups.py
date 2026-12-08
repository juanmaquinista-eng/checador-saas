"""Database backups: consistent SQLite snapshots or pg_dump for PostgreSQL.

Backups are written to BACKUP_DIR (default ./backups), pruned after
BACKUP_RETENTION_DAYS and taken automatically every day at BACKUP_HOUR and
before every schema migration. Restoring is done offline with
scripts/db_tool.py (service stopped), never from the web panel.
"""
from __future__ import annotations

import os
import shutil
import sqlite3
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from sqlalchemy.engine import make_url

from app.config import data_path, settings


class BackupError(RuntimeError):
    pass


def backup_dir() -> Path:
    path = data_path(settings.backup_dir)
    path.mkdir(parents=True, exist_ok=True)
    return path


def sqlite_path(database_url: str | None = None) -> Path | None:
    url = make_url(database_url or settings.database_url)
    if not url.drivername.startswith("sqlite") or not url.database or url.database == ":memory:":
        return None
    path = Path(url.database)
    return path if path.is_absolute() else (Path.cwd() / path)


def create_backup(reason: str = "manual", database_url: str | None = None) -> dict[str, Any]:
    database_url = database_url or settings.database_url
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    safe_reason = "".join(ch for ch in reason if ch.isalnum() or ch in "-_")[:30] or "manual"
    target_dir = backup_dir()
    src = sqlite_path(database_url)
    if src is not None:
        if not src.exists():
            raise BackupError(f"No existe la base SQLite {src}.")
        target = target_dir / f"caneit-{stamp}-{safe_reason}.db"
        source = sqlite3.connect(str(src))
        dest = sqlite3.connect(str(target))
        try:
            with dest:
                source.backup(dest)  # consistent online snapshot
        finally:
            dest.close()
            source.close()
    else:
        url = make_url(database_url)
        if not url.drivername.startswith("postgresql"):
            raise BackupError(f"Respaldo no soportado para {url.drivername}.")
        pg_dump = settings.pg_dump_path or shutil.which("pg_dump")
        if not pg_dump:
            raise BackupError("No se encontró pg_dump. Instala las herramientas cliente de PostgreSQL o configura PG_DUMP_PATH.")
        target = target_dir / f"caneit-{stamp}-{safe_reason}.dump"
        env = dict(os.environ, PGPASSWORD=url.password or "")
        args = [pg_dump, "-Fc", "-f", str(target), "-h", url.host or "127.0.0.1", "-p", str(url.port or 5432),
                "-U", url.username or "postgres", url.database or "postgres"]
        result = subprocess.run(args, env=env, capture_output=True, text=True, timeout=1800)
        if result.returncode != 0:
            target.unlink(missing_ok=True)
            raise BackupError(f"pg_dump falló: {result.stderr.strip()[:400]}")
    return {"file": target.name, "path": str(target), "size_bytes": target.stat().st_size,
            "created_at": datetime.now(timezone.utc).isoformat(), "reason": safe_reason}


def list_backups() -> list[dict[str, Any]]:
    rows = []
    for item in sorted(_backup_files(), key=lambda p: p.stat().st_mtime, reverse=True):
        stat = item.stat()
        rows.append({"file": item.name, "size_bytes": stat.st_size, "kind": "full" if item.suffix == ".caneitbk" else "database",
                     "created_at": datetime.fromtimestamp(stat.st_mtime, timezone.utc).isoformat()})
    return rows


def _backup_files() -> list[Path]:
    return [p for p in backup_dir().glob("caneit-*") if p.suffix in (".db", ".dump", ".caneitbk")]


def prune_backups(now: datetime | None = None) -> int:
    cutoff = (now or datetime.now(timezone.utc)) - timedelta(days=settings.backup_retention_days)
    removed = 0
    for suffixes in ((".db", ".dump"), (".caneitbk",)):  # database copies and full backups age separately
        backups = sorted((p for p in _backup_files() if p.suffix in suffixes), key=lambda p: p.stat().st_mtime, reverse=True)
        for item in backups[3:]:  # always keep the 3 most recent of each kind, whatever their age
            if datetime.fromtimestamp(item.stat().st_mtime, timezone.utc) < cutoff:
                item.unlink(missing_ok=True)
                removed += 1
    return removed + prune_plain_copies(now)


def prune_plain_copies(now: datetime | None = None) -> int:
    """Unencrypted database copies (made before a migration or an update, or by versions before 0.9.2) are kept
    2 days, and only the newest one survives."""
    # 0.9.2: always (also without encrypted backups): only safety copies made before a migration or an update remain.
    cutoff = (now or datetime.now(timezone.utc)) - timedelta(days=2)
    removed = 0
    plain = sorted((p for p in _backup_files() if p.suffix in (".db", ".dump")), key=lambda p: p.stat().st_mtime, reverse=True)
    for item in plain[1:]:
        if datetime.fromtimestamp(item.stat().st_mtime, timezone.utc) < cutoff:
            item.unlink(missing_ok=True)
            removed += 1
    return removed


def latest_backup_age_hours() -> float | None:
    rows = list_backups()
    if not rows:
        return None
    newest = datetime.fromisoformat(rows[0]["created_at"])
    return (datetime.now(timezone.utc) - newest).total_seconds() / 3600


def restore_sqlite(backup_file: Path, database_url: str | None = None) -> Path:
    """Offline restore (service must be stopped). Keeps a copy of the current DB."""
    target = sqlite_path(database_url)
    if target is None:
        raise BackupError("La restauración automática solo aplica a SQLite; para PostgreSQL usa pg_restore.")
    if target.exists():
        shutil.copy2(target, target.with_suffix(target.suffix + f".antes-de-restaurar-{datetime.now():%Y%m%d%H%M%S}"))
    for suffix in ("-wal", "-shm"):
        Path(str(target) + suffix).unlink(missing_ok=True)
    shutil.copy2(backup_file, target)
    return target

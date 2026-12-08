"""Complete, encrypted backups that can be restored on another server (0.7.2).

A database copy alone is not a usable backup: the secrets stored in it (BioStar X
password, SMTP password, two-step verification keys, tunnel token) are encrypted
with ``security/settings.key``, recovery codes and sessions depend on
``security/secret.key``, and HTTPS needs the certificate. A full backup packs all
of that with a manifest:

    manifest.json              app version, schema versions, database kind, SHA-256 of every file
    database/attendance.db     consistent SQLite snapshot   (or database/caneit.dump from pg_dump -Fc)
    data/security/...          settings.key, secret.key, tls/ (certificate and private key)
    data/config/caneit.env     service configuration
    data/branding/...          company logo

The package is encrypted with a password (scrypt + AES-256-GCM in authenticated
1 MiB chunks, so a wrong password, a modified byte, a reordered chunk or a cut
file are all detected). Without the password the file is useless, which matters
because it contains every secret of the installation.

Restoring is two steps so the slow / error-prone part happens while the service
is still running and can report back:

1. ``stage_restore``  decrypts and verifies everything into ``restore/staging``.
2. ``apply_staged_restore`` (service stopped) moves the current files to
   ``restore/anterior-<fecha>`` and puts the staged files in place.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import socket
import sqlite3
import struct
import subprocess
import tempfile
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, BinaryIO

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt
from sqlalchemy.engine import make_url

from app.config import DATA_DIR, data_path, settings

MAGIC = b"CANEITBK\x01"
SUFFIX = ".caneitbk"
CHUNK = 1024 * 1024
SCRYPT_N, SCRYPT_R, SCRYPT_P = 2 ** 17, 8, 1  # 0.9.1: was 2 ** 15 (still accepted to restore older backups)
# 0.8.3: a restore only accepts the KDF parameters this format writes, so a crafted header cannot make scrypt use
# gigabytes of memory or minutes of CPU. The archive inside is also bounded before anything is extracted.
ALLOWED_KDF = {("scrypt", SCRYPT_N, SCRYPT_R, SCRYPT_P), ("scrypt", 2 ** 15, 8, 1)}
MAX_ENTRIES = 5000
# What travels with the database. Logs, runtime files, downloaded binaries and older backups stay behind.
DATA_ITEMS = ("security", "config/caneit.env", "branding")
STAGING = "restore/staging"
MIN_PASSWORD = 12


class FullBackupError(RuntimeError):
    pass


# ------------------------------------------------------------------ encryption
def _key(password: str, salt: bytes, n: int = SCRYPT_N, r: int = SCRYPT_R, p: int = SCRYPT_P) -> bytes:
    return Scrypt(salt=salt, length=32, n=n, r=r, p=p).derive(password.encode("utf-8"))


def _aad(header_digest: bytes, index: int, final: bool) -> bytes:
    return header_digest + struct.pack(">QB", index, 1 if final else 0)


def encrypt_stream(source: BinaryIO, target: BinaryIO, password: str, public: dict[str, Any]) -> None:
    salt = os.urandom(16)
    header = json.dumps({"kdf": "scrypt", "n": SCRYPT_N, "r": SCRYPT_R, "p": SCRYPT_P, "salt": salt.hex(),
                         "cipher": "AES-256-GCM", "chunk": CHUNK, **public}, ensure_ascii=False).encode("utf-8")
    digest = hashlib.sha256(MAGIC + header).digest()
    aes = AESGCM(_key(password, salt))
    target.write(MAGIC + struct.pack(">I", len(header)) + header)
    index, block = 0, source.read(CHUNK)
    while True:
        following = source.read(CHUNK)
        final = not following
        nonce = os.urandom(12)
        sealed = aes.encrypt(nonce, block, _aad(digest, index, final))
        target.write(struct.pack(">I", len(sealed)) + nonce + sealed)
        if final:
            return
        index, block = index + 1, following


def read_header(path: Path) -> dict[str, Any]:
    with path.open("rb") as stream:
        return _header(stream)[0]


def _header(stream: BinaryIO) -> tuple[dict[str, Any], bytes]:
    if stream.read(len(MAGIC)) != MAGIC:
        raise FullBackupError("El archivo no es un respaldo completo de CANE-IT.")
    (size,) = struct.unpack(">I", stream.read(4) or b"\0\0\0\0")
    if not 0 < size < 65536:
        raise FullBackupError("El encabezado del respaldo está dañado.")
    raw = stream.read(size)
    try:
        header = json.loads(raw.decode("utf-8"))
    except ValueError as exc:
        raise FullBackupError("El encabezado del respaldo está dañado.") from exc
    return header, hashlib.sha256(MAGIC + raw).digest()


def decrypt_stream(source: BinaryIO, target: BinaryIO, password: str) -> dict[str, Any]:
    header, digest = _header(source)
    try:
        kdf = (header.get("kdf"), int(header["n"]), int(header["r"]), int(header["p"]))
        salt = bytes.fromhex(header["salt"])
    except (KeyError, ValueError, TypeError, AttributeError) as exc:
        raise FullBackupError("El encabezado del respaldo está dañado.") from exc
    if kdf not in ALLOWED_KDF or not 16 <= len(salt) <= 64:
        raise FullBackupError("El encabezado del respaldo no es válido para CANE-IT (parámetros de cifrado no permitidos).")
    aes = AESGCM(_key(password, salt, kdf[1], kdf[2], kdf[3]))
    index = 0
    while True:
        prefix = source.read(4)
        if len(prefix) < 4:
            raise FullBackupError("El respaldo está incompleto (el archivo se cortó).")
        (size,) = struct.unpack(">I", prefix)
        if size > CHUNK + 64:
            raise FullBackupError("El respaldo está dañado.")
        nonce, sealed = source.read(12), source.read(size)
        if len(nonce) < 12 or len(sealed) < size:
            raise FullBackupError("El respaldo está incompleto (el archivo se cortó).")
        for final in (False, True):
            try:
                target.write(aes.decrypt(nonce, sealed, _aad(digest, index, final)))
                break
            except InvalidTag:
                continue
        else:
            if index == 0:
                raise FullBackupError("Contraseña incorrecta o archivo dañado.")
            raise FullBackupError("El respaldo está dañado o fue modificado.")
        if final:
            if source.read(1):
                raise FullBackupError("El respaldo tiene datos de más después del final; fue modificado.")
            return header
        index += 1


# ------------------------------------------------------------------ create
def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(CHUNK), b""):
            h.update(block)
    return h.hexdigest()


def _sqlite_file(database_url: str) -> Path | None:
    url = make_url(database_url)
    if not url.drivername.startswith("sqlite") or not url.database or url.database == ":memory:":
        return None
    path = Path(url.database)
    return path if path.is_absolute() else (Path.cwd() / path)


def _dump_database(database_url: str, folder: Path) -> tuple[str, Path]:
    src = _sqlite_file(database_url)
    if src is not None:
        if not src.exists():
            raise FullBackupError(f"No existe la base SQLite {src}.")
        target = folder / "attendance.db"
        source, dest = sqlite3.connect(str(src)), sqlite3.connect(str(target))
        try:
            with dest:
                source.backup(dest)
        finally:
            dest.close()
            source.close()
        return "sqlite", target
    url = make_url(database_url)
    if not url.drivername.startswith("postgresql"):
        raise FullBackupError(f"Respaldo no soportado para {url.drivername}.")
    pg_dump = settings.pg_dump_path or shutil.which("pg_dump")
    if not pg_dump:
        raise FullBackupError("No se encontró pg_dump. Instala las herramientas cliente de PostgreSQL o configura su ruta.")
    target = folder / "caneit.dump"
    result = subprocess.run([pg_dump, "-Fc", "-f", str(target), "-h", url.host or "127.0.0.1", "-p", str(url.port or 5432),
                             "-U", url.username or "postgres", url.database or "postgres"],
                            env=dict(os.environ, PGPASSWORD=url.password or ""), capture_output=True, text=True, timeout=3600)
    if result.returncode != 0:
        raise FullBackupError(f"pg_dump falló: {result.stderr.strip()[:400]}")
    return "postgresql", target


def _schema_versions(database_url: str) -> list[str]:
    from sqlalchemy import create_engine, inspect, text
    engine = create_engine(database_url)
    try:
        if "schema_migrations" not in inspect(engine).get_table_names():
            return []
        with engine.connect() as conn:
            return sorted(row[0] for row in conn.execute(text("SELECT version FROM schema_migrations")))
    finally:
        engine.dispose()


def check_password(password: str) -> None:
    from app.security import validate_new_password
    problems = validate_new_password(password or "")
    if len(password or "") < MIN_PASSWORD:
        problems.insert(0, f"La contraseña del respaldo debe tener al menos {MIN_PASSWORD} caracteres.")
    if problems:
        raise FullBackupError(" ".join(dict.fromkeys(problems)))


def create_full_backup(password: str, reason: str = "manual", *, database_url: str | None = None,
                       data_dir: Path | None = None, out_dir: Path | None = None) -> dict[str, Any]:
    from app import licensing
    from app.backups import backup_dir
    check_password(password)
    database_url = database_url or settings.database_url
    data_dir = Path(data_dir or DATA_DIR)
    out_dir = Path(out_dir or backup_dir())
    out_dir.mkdir(parents=True, exist_ok=True)
    now = datetime.now(timezone.utc)
    safe_reason = "".join(ch for ch in reason if ch.isalnum() or ch in "-_")[:30] or "manual"
    target = out_dir / f"caneit-{now:%Y%m%d-%H%M%S}-{safe_reason}-completo{SUFFIX}"
    with tempfile.TemporaryDirectory(prefix="caneit-bk-") as tmp:
        tmp_path = Path(tmp)
        kind, db_file = _dump_database(database_url, tmp_path)
        entries: list[tuple[str, Path]] = [(f"database/{db_file.name}", db_file)]
        for item in DATA_ITEMS:
            source = data_dir / item
            if source.is_file():
                entries.append((f"data/{item}", source))
            elif source.is_dir():
                for path in sorted(p for p in source.rglob("*") if p.is_file()):
                    entries.append((f"data/{path.relative_to(data_dir).as_posix()}", path))
        manifest = {
            "format": 1, "product": "CANE-IT Attendance Hub", "app_version": licensing.APP_VERSION,
            "created_at": now.isoformat(), "reason": safe_reason, "host": socket.gethostname(),
            "database": {"kind": kind, "file": f"database/{db_file.name}"},
            "schema_versions": _schema_versions(database_url),
            "files": [{"path": name, "size": path.stat().st_size, "sha256": _sha256(path)} for name, path in entries],
        }
        archive = tmp_path / "payload.zip"
        with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
            for name, path in entries:
                zf.write(path, name)
        partial = target.with_suffix(".parcial")
        try:
            with archive.open("rb") as source, partial.open("wb") as sink:
                encrypt_stream(source, sink, password, {"app_version": licensing.APP_VERSION, "created_at": now.isoformat(),
                                                        "host": manifest["host"], "database": kind})
            os.replace(partial, target)
        finally:
            partial.unlink(missing_ok=True)
    return {"file": target.name, "path": str(target), "size_bytes": target.stat().st_size, "created_at": now.isoformat(),
            "reason": safe_reason, "kind": "full", "files": len(manifest["files"])}


def copy_to_external(path: Path) -> str | None:
    """Second copy outside the server's disk (network share, NAS or USB) when configured."""
    folder = (settings.backup_copy_dir or "").strip()
    if not folder:
        return None
    target_dir = Path(folder)
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / path.name
    partial = target.with_name(target.name + ".parcial")
    shutil.copy2(path, partial)
    if _sha256(partial) != _sha256(path):
        partial.unlink(missing_ok=True)
        raise FullBackupError("La copia externa no coincide con el original.")
    os.replace(partial, target)
    keep = sorted(target_dir.glob(f"caneit-*{SUFFIX}"), key=lambda p: p.stat().st_mtime, reverse=True)
    for old in keep[max(3, settings.backup_retention_days):]:
        old.unlink(missing_ok=True)
    return str(target)


# ------------------------------------------------------------------ restore
def _version_tuple(value: str) -> tuple[int, ...]:
    try:
        return tuple(int(part) for part in str(value).split(".")[:3])
    except ValueError:
        return (0,)


def _check_archive(zf: zipfile.ZipFile, staging: Path) -> None:
    """Reject archives with too many entries or more data than the disk can hold, before extracting anything."""
    members = zf.infolist()
    if len(members) > MAX_ENTRIES:
        raise FullBackupError("El respaldo contiene demasiados archivos; no parece un respaldo de CANE-IT.")
    total = 0
    for m in members:
        # Python's zip reader never yields more than the declared size, so the declared sizes bound what is written.
        total += m.file_size
    free = shutil.disk_usage(staging).free
    if total > free - 200 * CHUNK:
        raise FullBackupError(f"No hay espacio suficiente para restaurar: se necesitan {total // CHUNK + 200} MB libres "
                              f"y hay {free // CHUNK} MB.")


def stage_restore(path: Path, password: str, *, data_dir: Path | None = None) -> dict[str, Any]:
    """Decrypt and verify a full backup into restore/staging. Nothing in use is touched."""
    from app import licensing
    data_dir = Path(data_dir or DATA_DIR)
    staging = data_dir / STAGING
    if staging.exists():
        shutil.rmtree(staging)
    staging.mkdir(parents=True)
    try:
        with tempfile.TemporaryFile(dir=str(staging)) as plain:
            with Path(path).open("rb") as source:
                decrypt_stream(source, plain, password)
            plain.seek(0)
            try:
                zf = zipfile.ZipFile(plain)
            except zipfile.BadZipFile as exc:
                raise FullBackupError("El contenido del respaldo está dañado.") from exc
            with zf:
                _check_archive(zf, staging)
                manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
                if manifest.get("format") != 1 or manifest.get("product") != "CANE-IT Attendance Hub":
                    raise FullBackupError("El respaldo no es de CANE-IT Attendance Hub o es de un formato desconocido.")
                if _version_tuple(manifest.get("app_version", "0")) > _version_tuple(licensing.APP_VERSION):
                    raise FullBackupError(f"El respaldo es de la versión {manifest['app_version']}, más nueva que la instalada "
                                          f"({licensing.APP_VERSION}). Actualiza CANE-IT antes de restaurarlo.")
                expected = {f["path"]: f for f in manifest.get("files", [])}
                for name, info in expected.items():
                    clean = Path(name)
                    if clean.is_absolute() or ".." in clean.parts or clean.parts[0] not in ("database", "data"):
                        raise FullBackupError("El respaldo contiene rutas no permitidas.")
                    try:
                        member = zf.getinfo(name)
                    except KeyError as exc:
                        raise FullBackupError(f"Falta el archivo {name} en el respaldo.") from exc
                    if "size" in info and int(info["size"]) != member.file_size:
                        raise FullBackupError(f"El archivo {name} del respaldo no coincide con su tamaño; está dañado.")
                    target = staging / clean
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with zf.open(name) as src, target.open("wb") as dst:
                        shutil.copyfileobj(src, dst, CHUNK)
                    if _sha256(target) != info["sha256"]:
                        raise FullBackupError(f"El archivo {name} del respaldo no coincide con su huella; está dañado.")
                if manifest["database"]["file"] not in expected:
                    raise FullBackupError("El respaldo no contiene la base de datos.")
        if manifest["database"]["kind"] == "sqlite":
            con = sqlite3.connect(str(staging / manifest["database"]["file"]))
            try:
                if con.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                    raise FullBackupError("La base de datos del respaldo no pasó la revisión de integridad.")
            finally:
                con.close()
        (staging / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        return manifest
    except Exception:
        shutil.rmtree(staging, ignore_errors=True)
        raise


def staged_manifest(data_dir: Path | None = None) -> dict[str, Any] | None:
    try:
        return json.loads((Path(data_dir or DATA_DIR) / STAGING / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _env_database_url(env_file: Path) -> str | None:
    from dotenv import dotenv_values
    try:
        values = {k.upper(): v for k, v in dotenv_values(str(env_file)).items() if k}
    except OSError:
        return None
    return values.get("DATABASE_URL") or None


def apply_staged_restore(*, data_dir: Path | None = None, database_url: str | None = None) -> dict[str, Any]:
    """Service stopped: keep the current files aside, then put the staged ones in place."""
    data_dir = Path(data_dir or DATA_DIR)
    staging = data_dir / STAGING
    manifest = staged_manifest(data_dir)
    if not manifest:
        raise FullBackupError("No hay un respaldo verificado listo para restaurar.")
    previous = data_dir / "restore" / f"anterior-{datetime.now():%Y%m%d-%H%M%S}"
    previous.mkdir(parents=True)
    # 1. data files (keys, certificate, configuration, logo)
    for item in DATA_ITEMS:
        current = data_dir / item
        if current.exists():
            (previous / item).parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(current), str(previous / item))
        incoming = staging / "data" / item
        if incoming.exists():
            current.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(incoming), str(current))
    # 2. database
    db_kind, db_file = manifest["database"]["kind"], staging / manifest["database"]["file"]
    restored_url = _env_database_url(data_dir / "config/caneit.env") or database_url or settings.database_url
    if db_kind == "sqlite":
        target = _sqlite_file(restored_url) if restored_url.startswith("sqlite") else None
        if target is None or not target.parent.exists():
            target = data_dir / "attendance.db"
        if target.exists():
            shutil.move(str(target), str(previous / target.name))
        for suffix in ("-wal", "-shm"):
            Path(str(target) + suffix).unlink(missing_ok=True)
        shutil.move(str(db_file), str(target))
        where = str(target)
    else:
        sibling = Path(settings.pg_dump_path).with_name("pg_restore.exe") if settings.pg_dump_path else None
        pg_restore = str(sibling) if sibling and sibling.exists() else shutil.which("pg_restore")
        if not pg_restore:
            raise FullBackupError("Para restaurar PostgreSQL se necesita pg_restore (herramientas cliente de PostgreSQL).")
        url = make_url(restored_url)
        result = subprocess.run([pg_restore, "--clean", "--if-exists", "--no-owner", "-h", url.host or "127.0.0.1",
                                 "-p", str(url.port or 5432), "-U", url.username or "postgres", "-d", url.database or "postgres",
                                 str(db_file)], env=dict(os.environ, PGPASSWORD=url.password or ""),
                                capture_output=True, text=True, timeout=3600)
        if result.returncode not in (0, 1):  # 1 = warnings (e.g. objects that did not exist yet)
            raise FullBackupError(f"pg_restore falló: {result.stderr.strip()[:400]}")
        where = f"{url.host}/{url.database}"
    shutil.rmtree(staging, ignore_errors=True)
    (previous / "LEEME.txt").write_text(
        "Copia de lo que había antes de restaurar el respaldo completo "
        f"{manifest.get('created_at')} (versión {manifest.get('app_version')}).\n"
        "Si la restauración no fue correcta, detén CANE-IT y regresa estos archivos a su lugar.\n", encoding="utf-8")
    return {"restored_from": manifest.get("created_at"), "app_version": manifest.get("app_version"),
            "database": where, "previous": str(previous)}


def staging_path(data_dir: Path | None = None) -> Path:
    return Path(data_dir or DATA_DIR) / STAGING


def upload_target(data_dir: Path | None = None) -> Path:
    target = Path(data_dir or DATA_DIR) / "restore" / f"subido{SUFFIX}"
    target.parent.mkdir(parents=True, exist_ok=True)
    return target


def describe(path: Path) -> dict[str, Any]:
    """Public header (no password needed) for listings."""
    try:
        header = read_header(path)
    except (OSError, FullBackupError):
        return {}
    return {k: header.get(k) for k in ("app_version", "created_at", "host", "database")}


__all__ = ["FullBackupError", "create_full_backup", "stage_restore", "apply_staged_restore", "read_header",
           "check_password", "copy_to_external", "staged_manifest", "describe", "upload_target", "SUFFIX"]

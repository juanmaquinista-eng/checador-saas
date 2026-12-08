"""0.9.3 · Selfie de evidencia en las checadas de la app.

When the company turns it on (Servicios y configuración → Reglas de checada), app 1.2.0 takes one photo with the
FRONT camera right after the employee confirms the punch with huella, rostro or PIN. The photo is a small JPEG
(about 480 x 640, 40–80 KB) and its SHA-256 goes inside the text the phone's hardware key signs
(``caneit-punch-v2``). Whoever changes the photo afterwards breaks the signature.

BioStar X can't receive it: its event import (``POST /api/events/import``) only accepts dev_id, evt, datetime,
user_id and tna_key, and its image log only holds pictures taken by its own camera terminals. So the photo lives
in the Hub and the punch keeps going to BioStar X as before.

Storage:

* one file per photo under ``<data>/evidence/AAAA/MM/``, encrypted with AES-256-GCM. The key is
  ``security/evidence.key`` (created on first use, travels in the encrypted full backup with the other keys).
  The associated data binds the file to its SHA-256, so a file swapped for another one doesn't decrypt.
* the ``punch_photos`` row keeps hash, size, dimensions and whether the hash was signed by the phone.
* after ``photo_evidence_retention_days`` the file is erased and the row is kept with ``deleted_at``.

The photos are NOT inside the daily full backup (500 employees ≈ 100 MB a day). The evidence folder is already
encrypted, so it can be copied as is with the company's file backup.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import logging
import os
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.config import data_path, settings

LOGGER = logging.getLogger("caneit.attendance.evidence")

MODES = ("off", "optional", "required")
MODE_LABELS = {"off": "Desactivada", "optional": "Opcional", "required": "Obligatoria"}
MIN_APP_VERSION = "1.2.0"
MIN_BYTES = 1_000
MAX_BYTES = 300_000                    # the app sends 40–80 KB; anything far bigger is not our app
MAX_B64_CHARS = (MAX_BYTES * 4) // 3 + 8
MIN_SIDE, MAX_SIDE = 240, 1280
FILE_MAGIC = b"CIE1"
EVIDENCE_DIR = "evidence"
KEY_FILE = "security/evidence.key"

PHOTO_REQUIRED = "Esta empresa pide una foto de evidencia en cada checada. Permite el uso de la cámara e inténtalo de nuevo."
PHOTO_UPDATE_APP = ("Esta empresa pide una foto de evidencia en cada checada. Actualiza la app CANE-IT Asistencia a la "
                    f"versión {MIN_APP_VERSION} o posterior.")
PHOTO_WEB_BLOCKED = ("Esta empresa pide una foto de evidencia en cada checada: registra tu asistencia desde la app "
                     "CANE-IT Asistencia.")


class EvidenceError(ValueError):
    pass


@dataclass(frozen=True)
class Photo:
    data: bytes
    sha256: str
    width: int
    height: int


def mode() -> str:
    value = (settings.photo_evidence_mode or "off").lower()
    return value if value in MODES else "off"


def enabled() -> bool:
    return mode() != "off"


# ------------------------------------------------------------------ validation
_SOF = {0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF}


def jpeg_size(data: bytes) -> tuple[int, int]:
    """Width and height from the JPEG frame header. Raises EvidenceError when it is not a complete JPEG.

    Dependency-free on purpose (the service has no image library): it walks the marker segments up to the frame
    header, and checks the file starts with SOI and ends with EOI.
    """
    if len(data) < 4 or data[:2] != b"\xff\xd8" or data.rstrip(b"\x00")[-2:] != b"\xff\xd9":
        raise EvidenceError("La foto de evidencia no es una imagen JPEG completa.")
    i = 2
    while i + 4 <= len(data):
        if data[i] != 0xFF:
            raise EvidenceError("La foto de evidencia está dañada.")
        marker = data[i + 1]
        if marker == 0xFF:  # fill byte
            i += 1
            continue
        if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
            i += 2
            continue
        length = int.from_bytes(data[i + 2:i + 4], "big")
        if length < 2 or i + 2 + length > len(data):
            raise EvidenceError("La foto de evidencia está dañada.")
        if marker in _SOF:
            if length < 7:
                raise EvidenceError("La foto de evidencia está dañada.")
            height = int.from_bytes(data[i + 5:i + 7], "big")
            width = int.from_bytes(data[i + 7:i + 9], "big")
            return width, height
        if marker == 0xDA:  # start of scan before any frame header
            break
        i += 2 + length
    raise EvidenceError("La foto de evidencia está dañada.")


def decode(photo_b64: str | None) -> Photo | None:
    """Base64 JPEG from the app → validated Photo (or None when the app sent no photo)."""
    if photo_b64 in (None, ""):
        return None
    if len(photo_b64) > MAX_B64_CHARS:
        raise EvidenceError("La foto de evidencia es demasiado grande.")
    try:
        data = base64.b64decode(photo_b64.strip(), validate=True)
    except (binascii.Error, ValueError) as exc:
        raise EvidenceError("La foto de evidencia no se pudo leer.") from exc
    if not MIN_BYTES <= len(data) <= MAX_BYTES:
        raise EvidenceError("El tamaño de la foto de evidencia no es válido.")
    width, height = jpeg_size(data)
    if not (MIN_SIDE <= width <= MAX_SIDE and MIN_SIDE <= height <= MAX_SIDE):
        raise EvidenceError("Las medidas de la foto de evidencia no son válidas.")
    return Photo(data=data, sha256=hashlib.sha256(data).hexdigest(), width=width, height=height)


# ------------------------------------------------------------------ encrypted files
def _key() -> bytes:
    path = data_path(KEY_FILE)
    try:
        key = path.read_bytes()
        if len(key) == 32:
            return key
        raise EvidenceError("La llave de las fotos de evidencia está dañada.")
    except FileNotFoundError:
        path.parent.mkdir(parents=True, exist_ok=True)
        key = AESGCM.generate_key(bit_length=256)
        try:
            fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
        except FileExistsError:  # another worker created it first
            return path.read_bytes()
        with os.fdopen(fd, "wb") as stream:
            stream.write(key)
        return key


def _aad(sha256: str) -> bytes:
    return b"caneit-evidence-v1|" + sha256.encode("ascii")


def root() -> Path:
    return data_path(EVIDENCE_DIR)


def _resolve(file_name: str) -> Path:
    base = root().resolve()
    path = (base / file_name).resolve()
    if base not in path.parents:
        raise EvidenceError("Ruta de evidencia no válida.")
    return path


def store(photo: Photo, now: datetime | None = None) -> str:
    """Encrypt and write the photo. Returns the relative file name to keep in ``punch_photos``."""
    now = now or datetime.now(timezone.utc)
    rel = f"{now:%Y}/{now:%m}/{secrets.token_hex(16)}.cie"
    path = _resolve(rel)
    path.parent.mkdir(parents=True, exist_ok=True)
    nonce = os.urandom(12)
    sealed = AESGCM(_key()).encrypt(nonce, photo.data, _aad(photo.sha256))
    tmp = path.with_suffix(".tmp")
    with open(tmp, "wb") as stream:
        stream.write(FILE_MAGIC + nonce + sealed)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(tmp, path)
    return rel


def load(file_name: str, sha256: str) -> bytes:
    """Decrypt a stored photo and check it is exactly the one whose hash was recorded."""
    try:
        raw = _resolve(file_name).read_bytes()
    except FileNotFoundError as exc:
        raise EvidenceError("El archivo de la foto ya no está en el servidor.") from exc
    if raw[:4] != FILE_MAGIC or len(raw) < 4 + 12 + 16:
        raise EvidenceError("El archivo de la foto está dañado.")
    try:
        data = AESGCM(_key()).decrypt(raw[4:16], raw[16:], _aad(sha256))
    except InvalidTag as exc:
        raise EvidenceError("El archivo de la foto no corresponde a esta checada o fue modificado.") from exc
    if hashlib.sha256(data).hexdigest() != sha256:
        raise EvidenceError("El archivo de la foto no corresponde a esta checada.")
    return data


def erase(file_name: str | None) -> bool:
    if not file_name:
        return False
    try:
        _resolve(file_name).unlink()
        return True
    except FileNotFoundError:
        return False
    except (OSError, EvidenceError) as exc:
        LOGGER.warning("No se pudo borrar la foto de evidencia %s: %s", file_name, exc)
        return False


# ------------------------------------------------------------------ punch link
def attach(db: Session, punch_id: int, photo: Photo, file_name: str, *, signed: bool):
    """Create the punch_photos row (idempotent: a retried punch keeps its first photo). Returns (row, created)."""
    from app.models import PunchPhoto
    existing = db.query(PunchPhoto).filter(PunchPhoto.punch_id == punch_id).first()
    if existing is not None:
        return existing, False
    row = PunchPhoto(punch_id=punch_id, sha256=photo.sha256, size_bytes=len(photo.data), width=photo.width,
                     height=photo.height, file_name=file_name, signed=signed)
    db.add(row)
    db.commit()
    return row, True


def photo_view(row) -> dict | None:
    if row is None:
        return None
    return {"status": "deleted" if row.deleted_at else "ok", "signed": bool(row.signed),
            "deleted_reason": row.deleted_reason, "size_bytes": row.size_bytes}


def apply_retention(db: Session, now: datetime | None = None) -> int:
    """Erase photos older than the retention period. Returns how many were erased. 0 days = keep them."""
    from app.models import PunchPhoto
    days = settings.photo_evidence_retention_days
    if days <= 0:
        return 0
    cutoff = (now or datetime.now(timezone.utc)) - timedelta(days=days)
    erased = 0
    for row in db.query(PunchPhoto).filter(PunchPhoto.deleted_at.is_(None), PunchPhoto.created_at < cutoff).all():
        erase(row.file_name)
        row.deleted_at, row.deleted_reason, row.file_name = datetime.now(timezone.utc), "retention", None
        erased += 1
    if erased:
        db.commit()
    return erased


def summary(db: Session) -> dict:
    from app.models import PunchPhoto
    stored, size = db.query(func.count(PunchPhoto.id), func.coalesce(func.sum(PunchPhoto.size_bytes), 0)) \
        .filter(PunchPhoto.deleted_at.is_(None)).one()
    oldest = db.query(func.min(PunchPhoto.created_at)).filter(PunchPhoto.deleted_at.is_(None)).scalar()
    return {"mode": mode(), "mode_label": MODE_LABELS[mode()], "retention_days": settings.photo_evidence_retention_days,
            "stored": int(stored or 0), "stored_bytes": int(size or 0), "folder": str(root()),
            "oldest": oldest.isoformat() if oldest else None}

"""Validated, atomic persistence for the BioStar X connection settings."""
from __future__ import annotations

import json
import base64
import os
import re
import tempfile
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from pydantic import BaseModel, Field, field_validator, model_validator

from app.config import Settings, settings

PROJECT_ROOT = Path(__file__).resolve().parents[1]
ENV_FILE_PATH = PROJECT_ROOT / ".env"
ALLOWED_TNA_KEYS = {"entry", "exit", "break_start", "break_end"}


class BioStarConnectionInput(BaseModel):
    base_url: str = Field(min_length=8, max_length=300)
    username: str = Field(min_length=1, max_length=100)
    password: str | None = Field(default=None, max_length=300)
    verify_tls: bool = True
    timeout_seconds: float = Field(default=12.0, ge=3.0, le=60.0)
    user_group_id: str = Field(default="1", min_length=1, max_length=20)
    user_sync_enabled: bool = True
    user_sync_interval_minutes: int = Field(default=15, ge=5, le=1440)
    sync_enabled: bool = False
    virtual_device_id: int | None = Field(default=None, ge=100001, le=999999)
    device_group_id: int | None = Field(default=None, ge=1)
    tna_keys: dict[str, str | int | None] = Field(default_factory=dict)

    @field_validator("base_url")
    @classmethod
    def validate_base_url(cls, value: str) -> str:
        value = value.strip().rstrip("/")
        try:
            parsed = urlsplit(value)
            # Accessing .port also validates malformed port values.
            _ = parsed.port
        except ValueError as exc:
            raise ValueError("La dirección del servidor BioStar X o su puerto no son válidos.") from exc
        if parsed.scheme.lower() != "https" or not parsed.hostname:
            raise ValueError("La dirección debe utilizar HTTPS, por ejemplo https://192.168.1.50:4433.")
        if parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ValueError("No incluyas usuario, contraseña, parámetros ni fragmentos en la dirección del servidor.")
        if parsed.path not in ("", "/"):
            raise ValueError("Indica la dirección base del servidor, sin agregar /api ni rutas adicionales.")
        return value

    @field_validator("username")
    @classmethod
    def normalize_username(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Indica el usuario de servicio de BioStar X.")
        return value

    @field_validator("user_group_id")
    @classmethod
    def validate_group_id(cls, value: str) -> str:
        value = value.strip()
        if not value.isdigit() or int(value) < 1:
            raise ValueError("El ID del grupo de usuarios debe ser un número positivo.")
        return str(int(value))

    @field_validator("tna_keys")
    @classmethod
    def validate_tna_mapping(cls, value: dict[str, Any]) -> dict[str, str | None]:
        unknown = set(value) - ALLOWED_TNA_KEYS
        if unknown:
            raise ValueError(f"Claves T&A desconocidas: {', '.join(sorted(unknown))}.")
        normalized: dict[str, str | None] = {}
        for key, item in value.items():
            if item in (None, ""):
                normalized[key] = None
            else:
                text = str(item).strip()
                if not text or len(text) > 40:
                    raise ValueError(f"La clave T&A de {key} no es válida.")
                normalized[key] = text
        return normalized

    @model_validator(mode="after")
    def validate_event_forwarding(self):
        if self.sync_enabled and not self.virtual_device_id:
            raise ValueError("Para habilitar la transferencia de eventos debes configurar primero el ID del dispositivo virtual.")
        if self.sync_enabled and not self.device_group_id:
            raise ValueError("Para habilitar la transferencia configura también el ID del grupo de dispositivos.")
        if not self.password:
            # Password can be omitted only when the current connection already has one.
            if not settings.biostar_password:
                raise ValueError("Introduce la contraseña de la cuenta de servicio de BioStar X.")
        return self


def _dotenv_value(value: Any) -> str:
    """Serialize values as double-quoted dotenv strings to preserve special chars."""
    if value is None:
        raw = ""
    elif isinstance(value, bool):
        raw = "true" if value else "false"
    elif isinstance(value, (dict, list)):
        raw = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    else:
        raw = str(value)
    return json.dumps(raw, ensure_ascii=False)


def write_env_values(updates: dict[str, Any], env_path: Path | None = None) -> Path:
    """Atomically update selected .env keys, preserving unrelated settings/comments."""
    path = env_path or ENV_FILE_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        original = path.read_text(encoding="utf-8-sig") if path.exists() else ""
    except OSError as exc:
        raise RuntimeError(f"No se pudo leer el archivo de configuración: {exc}") from exc

    lines = original.splitlines()
    seen: set[str] = set()
    output: list[str] = []
    for line in lines:
        match = re.match(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=", line)
        if match and match.group(1) in updates:
            key = match.group(1)
            # Replace the first occurrence and discard duplicate definitions of
            # updated keys so a stale later line cannot override the GUI value.
            if key not in seen:
                output.append(f"{key}={_dotenv_value(updates[key])}")
                seen.add(key)
        else:
            output.append(line)
    for key, value in updates.items():
        if key not in seen:
            output.append(f"{key}={_dotenv_value(value)}")

    content = "\n".join(output).rstrip("\n") + "\n"
    fd, temporary_name = tempfile.mkstemp(prefix=".env-", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        # Restrict POSIX permissions; Windows inherits the installation folder ACL.
        try:
            os.chmod(temporary_name, 0o600)
        except OSError:
            pass
        os.replace(temporary_name, path)
    except Exception:
        try:
            os.unlink(temporary_name)
        except OSError:
            pass
        raise
    return path


def runtime_configuration_payload(payload: BioStarConnectionInput) -> dict[str, Any]:
    password = payload.password if payload.password not in (None, "") else settings.biostar_password
    candidate_values = settings.model_dump()
    candidate_values.update({
        "biostar_base_url": payload.base_url,
        "biostar_username": payload.username,
        "biostar_password": password,
        "biostar_password_b64": base64.b64encode(password.encode("utf-8")).decode("ascii"),
        "biostar_verify_tls": payload.verify_tls,
        "biostar_timeout_seconds": payload.timeout_seconds,
        "biostar_user_group_id": payload.user_group_id,
        "biostar_user_sync_enabled": payload.user_sync_enabled,
        "biostar_user_sync_interval_minutes": payload.user_sync_interval_minutes,
        "biostar_sync_enabled": payload.sync_enabled,
        "biostar_virtual_device_id": payload.virtual_device_id,
        "biostar_device_group_id": payload.device_group_id,
        "biostar_tna_keys_json": json.dumps(payload.tna_keys, ensure_ascii=False),
    })
    candidate = Settings(_env_file=None, **candidate_values)
    return {"candidate": candidate, "password": password}


def apply_runtime_configuration(candidate: Settings) -> None:
    """Update the shared Settings instance used across the running app/modules."""
    settings.__dict__.update(candidate.__dict__)


def save_connection_settings(payload: BioStarConnectionInput, *, actor_id: int | None = None) -> dict[str, Any]:
    """Persist the BioStar X connection in the database (encrypted password) and apply it live."""
    from app import settings_store
    from app.db import SessionLocal

    result = runtime_configuration_payload(payload)
    candidate: Settings = result["candidate"]
    values = {name: getattr(candidate, name) for name in (
        "biostar_base_url", "biostar_username", "biostar_password", "biostar_verify_tls", "biostar_timeout_seconds",
        "biostar_user_group_id", "biostar_user_sync_enabled", "biostar_user_sync_interval_minutes",
        "biostar_sync_enabled", "biostar_virtual_device_id", "biostar_device_group_id", "biostar_tna_keys_json",
    )}
    db = SessionLocal()
    try:
        settings_store.save(db, values, actor_id=actor_id, action="biostar.config.saved")
    except settings_store.SettingsError as exc:
        raise RuntimeError(f"No se pudo guardar la configuración de BioStar X: {exc}") from exc
    finally:
        db.close()
    apply_runtime_configuration(candidate)
    return {"configured": True, "base_url": candidate.biostar_base_url, "username": candidate.biostar_username}

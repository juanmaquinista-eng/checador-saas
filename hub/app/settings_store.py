"""Configuration edited from the web panel, stored in the database.

Since 0.6.0 the installer no longer writes .env files. Only the bootstrap values
(database URL and the generated JWT key) live in the data folder; everything an
administrator can change is kept in ``app_settings`` and applied to the shared
``settings`` object at startup and on every save. Secrets (BioStar X password,
SMTP password, Cloudflare token) are encrypted with a key that never leaves the
server's data folder.
"""
from __future__ import annotations

import json
import logging
import os
from typing import Any

from cryptography.fernet import Fernet, InvalidToken
from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.config import Settings, data_path, settings
from app.models import AppSetting, AuditLog

LOGGER = logging.getLogger("caneit.attendance.settings")
PREFIX = "cfg:"
SECRET_PREFIX = "secret:"

GROUPS: dict[str, list[str]] = {
    "general": ["app_timezone"],
    "biostar": [
        "biostar_base_url", "biostar_username", "biostar_password", "biostar_verify_tls", "biostar_tls_cert_pem", "biostar_timeout_seconds",
        "biostar_user_group_id", "biostar_user_sync_enabled", "biostar_user_sync_interval_minutes",
        "biostar_sync_enabled", "biostar_virtual_device_id", "biostar_device_group_id", "biostar_tna_keys_json",
        "biostar_event_sync_enabled", "biostar_event_sync_interval_minutes", "biostar_attendance_event_codes",
    ],
    "backups": ["backup_enabled", "backup_hour", "backup_retention_days", "pg_dump_path", "backup_password", "backup_copy_dir"],
    "alerts": [
        "alert_webhook_url", "alert_outbox_backlog", "alert_backup_max_age_hours", "smtp_host", "smtp_port",
        "smtp_username", "smtp_password", "smtp_starttls", "smtp_from", "alert_email_to",
    ],
    "rules": [
        "max_gps_accuracy_m", "duplicate_window_seconds", "punch_sequence_enforced", "shift_max_hours",
        "anomaly_max_speed_kmh", "anomaly_min_distance_m", "mobile_single_device", "mobile_refresh_token_days",
        "photo_evidence_mode", "photo_evidence_retention_days",
    ],
    "privacy": ["location_retention_days", "rejected_attempt_retention_days", "privacy_acceptance_required",
                "gis_online_maps", "gis_geocoding_enabled"],
    "network": ["https_port", "tls_cert_file", "tls_key_file"],
    "mobile": ["mobile_public_url", "mobile_connection_mode", "mobile_invite_hours", "mobile_tunnel_app_only",
               "panel_allow_internet", "mobile_password_login",
               "mobile_require_device_auth", "mobile_android_url", "mobile_ios_url"],
    "security": ["panel_public_url", "login_max_attempts", "login_lock_minutes", "password_reset_minutes"],
}
SECRET_FIELDS = {"biostar_password", "smtp_password", "backup_password"}
RESTART_FIELDS = {"https_port", "tls_cert_file", "tls_key_file"}
EDITABLE = {name for fields in GROUPS.values() for name in fields}


class SettingsError(ValueError):
    pass


# ------------------------------------------------------------------ encryption
def _fernet() -> Fernet:
    path = data_path("security/settings.key")
    try:
        key = path.read_bytes().strip()
    except OSError:
        path.parent.mkdir(parents=True, exist_ok=True)
        key = Fernet.generate_key()
        fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as stream:
            stream.write(key)
    return Fernet(key)


def encrypt(value: str) -> str:
    return "enc:" + _fernet().encrypt(value.encode("utf-8")).decode("ascii")


def decrypt(value: str) -> str:
    if not value.startswith("enc:"):
        return value
    try:
        return _fernet().decrypt(value[4:].encode("ascii")).decode("utf-8")
    except InvalidToken as exc:
        raise SettingsError("No se pudo descifrar un valor guardado; la llave de configuración cambió.") from exc


# ------------------------------------------------------------------ load / apply
def _validated(values: dict[str, Any]) -> Settings:
    candidate_values = settings.model_dump()
    candidate_values.update(values)
    if values.get("biostar_password"):
        candidate_values["biostar_password_b64"] = ""
    try:
        return Settings(_env_file=None, **candidate_values)
    except ValidationError as exc:
        messages = "; ".join(str(err.get("msg", "")).removeprefix("Value error, ") for err in exc.errors())
        raise SettingsError(messages or "Configuración no válida.") from exc


def _apply(candidate: Settings) -> None:
    settings.__dict__.update(candidate.__dict__)


def stored_values(db: Session) -> dict[str, Any]:
    values: dict[str, Any] = {}
    for row in db.query(AppSetting).filter(AppSetting.key.like(PREFIX + "%")).all():
        name = row.key[len(PREFIX):]
        if name not in EDITABLE:
            continue
        try:
            raw = decrypt(row.value) if name in SECRET_FIELDS else row.value
            values[name] = raw if name in SECRET_FIELDS else json.loads(raw)
        except (SettingsError, ValueError) as exc:
            LOGGER.error("Valor de configuración ignorado (%s): %s", name, exc)
    return values


def load_overrides(db: Session) -> int:
    """Apply stored values to the running settings. Invalid values are skipped one by one."""
    values = stored_values(db)
    try:
        _apply(_validated(values))
        return len(values)
    except SettingsError:
        applied = 0
        for name, value in values.items():
            try:
                _apply(_validated({name: value}))
                applied += 1
            except SettingsError as exc:
                LOGGER.error("Configuración guardada no válida para %s: %s", name, exc)
        return applied


def save(db: Session, values: dict[str, Any], *, actor_id: int | None, action: str = "settings.updated") -> list[str]:
    """Validate and persist values. Blank secrets keep the current secret. Returns changed fields."""
    unknown = set(values) - EDITABLE
    if unknown:
        raise SettingsError(f"Campos no editables: {', '.join(sorted(unknown))}.")
    clean = {k: v for k, v in values.items() if not (k in SECRET_FIELDS and v in (None, ""))}
    candidate = _validated(clean)
    changed: list[str] = []
    for name in clean:
        value = getattr(candidate, name)
        if getattr(settings, name) == value and db.get(AppSetting, PREFIX + name) is not None:
            continue
        stored = encrypt(str(value)) if name in SECRET_FIELDS else json.dumps(value, ensure_ascii=False)
        row = db.get(AppSetting, PREFIX + name)
        if row is None:
            db.add(AppSetting(key=PREFIX + name, value=stored))
        else:
            row.value = stored
        changed.append(name)
    if changed:
        db.add(AuditLog(actor_id=actor_id, action=action, entity="settings", entity_id=",".join(changed)[:80],
                        details="Campos: " + ", ".join(changed)))
    db.commit()
    _apply(candidate)
    return changed


def public_view(group: str) -> dict[str, Any]:
    if group not in GROUPS:
        raise SettingsError("Grupo de configuración desconocido.")
    view: dict[str, Any] = {}
    for name in GROUPS[group]:
        value = getattr(settings, name)
        view[name] = {"configured": bool(value)} if name in SECRET_FIELDS else value
    return view


# ------------------------------------------------------------------ standalone secrets
def set_secret(db: Session, name: str, value: str | None) -> None:
    key = SECRET_PREFIX + name
    row = db.get(AppSetting, key)
    if not value:
        if row is not None:
            db.delete(row)
    elif row is None:
        db.add(AppSetting(key=key, value=encrypt(value)))
    else:
        row.value = encrypt(value)
    db.commit()


def get_secret(db: Session, name: str) -> str | None:
    row = db.get(AppSetting, SECRET_PREFIX + name)
    return decrypt(row.value) if row else None


def get_value(db: Session, key: str, default: Any = None) -> Any:
    row = db.get(AppSetting, key)
    if row is None:
        return default
    try:
        return json.loads(row.value)
    except ValueError:
        return row.value


def set_value(db: Session, key: str, value: Any) -> None:
    row = db.get(AppSetting, key)
    raw = json.dumps(value, ensure_ascii=False)
    if row is None:
        db.add(AppSetting(key=key, value=raw))
    else:
        row.value = raw
    db.commit()

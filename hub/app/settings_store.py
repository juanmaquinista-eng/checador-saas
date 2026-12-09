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
import uuid
from typing import Any

from cryptography.fernet import Fernet, InvalidToken
from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.config import TENANT_OVERRIDES, Settings, current_tenant, data_path, settings
from app.models import AppSetting, AuditLog
from app.tenancy import DEFAULT_TENANT_ID, tenant_of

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
        "max_gps_accuracy_m", "duplicate_window_seconds", "punch_sequence_enforced", "shift_max_hours", "overtime_double_hours_week",
        "anomaly_max_speed_kmh", "anomaly_min_distance_m", "mobile_single_device", "mobile_refresh_token_days",
        "photo_evidence_mode", "photo_evidence_retention_days",
    ],
    "privacy": ["location_retention_days", "rejected_attempt_retention_days", "privacy_acceptance_required",
                "gis_online_maps", "gis_geocoding_enabled", "company_legal_name", "company_address", "company_privacy_contact"],
    "legal": ["platform_legal_name", "platform_address", "platform_contact_email", "platform_hosting",
              "legal_acceptance_required"],
    "attendance": ["late_absence_enabled", "late_absence_minutes", "lates_to_absence_enabled", "lates_to_absence_count",
                   "lates_to_absence_period", "early_leave_enabled", "early_leave_tolerance", "lunch_enabled",
                   "lunch_minutes", "lunch_tolerance"],
    "report_mail": ["report_email_to", "report_email_frequency", "report_email_last"],
    "network": ["https_port", "tls_cert_file", "tls_key_file"],
    "mobile": ["mobile_public_url", "mobile_connection_mode", "mobile_invite_hours", "mobile_tunnel_app_only",
               "panel_allow_internet", "mobile_password_login",
               "mobile_require_device_auth", "mobile_android_url", "mobile_ios_url"],
    "security": ["panel_public_url", "login_max_attempts", "login_lock_minutes", "password_reset_minutes"],
}
SECRET_FIELDS = {"biostar_password", "smtp_password", "backup_password"}
RESTART_FIELDS = {"https_port", "tls_cert_file", "tls_key_file"}
EDITABLE = {name for fields in GROUPS.values() for name in fields}
# 1.0.0 (SaaS): what each company sets for itself. Everything else is the platform's, set by the principal company.
# privacy_acceptance_required stays the platform's: each employee must accept their company's notice.
# mobile_password_login too: phone password sign-in only serves the principal company (mobile_api.mobile_login).
TENANT_FIELDS = {"app_timezone", *GROUPS["rules"], *GROUPS["privacy"], *GROUPS["report_mail"], *GROUPS["attendance"],
                 "mobile_invite_hours", "mobile_require_device_auth"} - {"privacy_acceptance_required"}
# Stored per company too, but only the platform writes them (each company's own BioStar X connection).
PLATFORM_COMPANY_FIELDS = set(GROUPS["biostar"])
PLATFORM_ONLY = "Esta opción la administra el proveedor del servicio."


def _company(tenant_id: int | None) -> int | None:
    """The company whose own values apply, or None for the principal company (the shared values)."""
    return tenant_id if tenant_id not in (None, DEFAULT_TENANT_ID) else None


def _key(name: str, company: int | None) -> str:
    return f"t{company}:{PREFIX}{name}" if company else PREFIX + name


class SettingsError(ValueError):
    pass


# ------------------------------------------------------------------ encryption
def _fernet() -> Fernet:
    # Several servers must decrypt the same values: in the cloud the key comes from the secrets store, not a local file.
    if os.environ.get("CANEIT_SETTINGS_KEY"):
        return Fernet(os.environ["CANEIT_SETTINGS_KEY"].encode("ascii"))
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


def _load_company_values(db: Session) -> None:
    TENANT_OVERRIDES.clear()
    for row in db.query(AppSetting).filter(AppSetting.key.like("t%:" + PREFIX + "%")).all():
        company, _, name = row.key.partition(":" + PREFIX)
        if name not in TENANT_FIELDS | PLATFORM_COMPANY_FIELDS or not company[1:].isdigit():
            continue
        try:
            value = decrypt(row.value) if name in SECRET_FIELDS else json.loads(row.value)
            TENANT_OVERRIDES.setdefault(int(company[1:]), {})[name] = getattr(_validated({name: value}), name)
        except (SettingsError, ValueError) as exc:
            LOGGER.error("Valor de configuración de la empresa %s ignorado (%s): %s", company, name, exc)


# Every save stamps a new version; the other servers see it change and reload (main.periodic_settings_refresh).
VERSION_KEY = "cfg-version"
_loaded = {"version": None}


def _stored_version(db: Session) -> str | None:
    row = db.get(AppSetting, VERSION_KEY)
    return row.value if row else None


def refresh_if_changed() -> bool:
    from app.db import SessionLocal
    with SessionLocal() as db:
        if _stored_version(db) == _loaded["version"]:
            return False
        load_overrides(db)
        return True


def load_overrides(db: Session) -> int:
    """Apply stored values to the running settings. Invalid values are skipped one by one."""
    _loaded["version"] = _stored_version(db)
    _load_company_values(db)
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


def save(db: Session, values: dict[str, Any], *, actor_id: int | None, action: str = "settings.updated",
         platform: bool = False) -> list[str]:
    """Validate and persist values. Blank secrets keep the current secret. Returns changed fields.
    ``platform``: the caller is the platform administrator setting a company's BioStar X connection."""
    unknown = set(values) - EDITABLE
    if unknown:
        raise SettingsError(f"Campos no editables: {', '.join(sorted(unknown))}.")
    company = _company(tenant_of(db))
    if company and set(values) - TENANT_FIELDS - (PLATFORM_COMPANY_FIELDS if platform else set()):
        raise SettingsError(PLATFORM_ONLY)
    clean = {k: v for k, v in values.items() if not (k in SECRET_FIELDS and v in (None, ""))}
    own = TENANT_OVERRIDES.get(company, {}) if company else {}
    candidate = _validated({**own, **clean})
    changed: list[str] = []
    for name in clean:
        value = getattr(candidate, name)
        key = _key(name, company)
        current = own.get(name, getattr(settings, name)) if company else getattr(settings, name)
        if current == value and db.get(AppSetting, key) is not None:
            continue
        stored = encrypt(str(value)) if name in SECRET_FIELDS else json.dumps(value, ensure_ascii=False)
        row = db.get(AppSetting, key)
        if row is None:
            db.add(AppSetting(key=key, value=stored))
        else:
            row.value = stored
        changed.append(name)
    if changed:
        db.add(AuditLog(actor_id=actor_id, action=action, entity="settings", entity_id=",".join(changed)[:80],
                        details="Campos: " + ", ".join(changed)))
        version = uuid.uuid4().hex
        row = db.get(AppSetting, VERSION_KEY)
        if row is None:
            db.add(AppSetting(key=VERSION_KEY, value=version))
        else:
            row.value = version
    db.commit()
    if changed:
        _loaded["version"] = version  # this server already applies them below
    if company:
        TENANT_OVERRIDES.setdefault(company, {}).update({name: getattr(candidate, name) for name in clean})
    else:
        _apply(candidate)
    return changed


def public_view(group: str) -> dict[str, Any]:
    if group not in GROUPS:
        raise SettingsError("Grupo de configuración desconocido.")
    view: dict[str, Any] = {}
    company = _company(current_tenant.get())
    for name in GROUPS[group]:
        if company and name not in TENANT_FIELDS:
            continue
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

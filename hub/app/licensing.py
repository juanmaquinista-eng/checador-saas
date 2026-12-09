"""Perpetual, fully offline licenses tied to the machine's hardware ID (0.8.0).

Nothing is validated online and nothing leaves the customer's server.

1. CANE-IT computes this machine's installation ID from its hardware (``app.hardware_id``).
2. The customer sends a *request code* (``CANEIT-REQ-1…``) that carries that ID, the hashed hardware
   components, the company name and how many employees are enabled. It contains no serial numbers.
3. The vendor (CANE-IT) issues a license file signed with Ed25519 for exactly that machine:
   number of blocks of 20 employees, no expiry date.
4. More blocks, or moving to another machine, = a new request code and a new license file
   (same license number, higher sequence). Transfers always go through the vendor.

States:
- demo:          no license installed: DEMO_SEATS employees.
- active:        signed license for this machine.
- other_machine: the license belongs to another machine (backup restored elsewhere, motherboard
                 replaced…): mobile punches stop until the vendor issues the transfer.
- invalid:       the license text does not verify (or uses the old online format) -> demo.
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import uuid
from dataclasses import dataclass, asdict, field
from datetime import datetime, timezone
from typing import Any

from sqlalchemy.orm import Session

from app import hardware_id, license_key
from app.license_codec import LICENSE_PREFIX, SEATS_PER_BLOCK, LicenseFormatError, load_public_key, verify_token
from app.models import AppUser, AuditLog, LicenseState, MobileAccessPolicy, Role
from app.tenancy import ALL_TENANTS

LOGGER = logging.getLogger("caneit.attendance.license")
APP_VERSION = "0.9.3"
DEMO_SEATS = 2
REQUEST_PREFIX = "CANEIT-REQ-1"
BLOCKING_STATES = {"other_machine"}
RELEASE_PREFIX = "CANEIT-BAJA-1"
REQUEST_REASONS = {"alta": "Licencia nueva", "bloques": "Más bloques de empleados",
                   "recuperar": "Recuperar o trasladar una licencia a este equipo"}


@dataclass
class LicenseStatus:
    state: str
    message: str
    seats_allowed: int
    seats_used: int
    punching_allowed: bool
    installation_id: str
    license_id: str | None = None
    customer: str | None = None
    blocks: int = 0
    sequence: int = 0
    issued_at: str | None = None
    licensed_installation_id: str | None = None
    hardware_stable: bool = True
    warnings: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["seats_per_block"] = SEATS_PER_BLOCK
        data["seats_available"] = max(0, self.seats_allowed - self.seats_used)
        data["perpetual"] = True
        return data


def _public_key():
    key = (license_key.VENDOR_PUBLIC_KEY_B64 or "").strip()
    return load_public_key(key) if key else None


def get_state(db: Session) -> LicenseState:
    row = db.query(LicenseState).order_by(LicenseState.id).first()
    if row is None:
        row = LicenseState(installation_id=str(uuid.uuid4()))  # legacy column; the real ID is computed (hardware_id)
        db.add(row)
        db.commit()
        db.refresh(row)
    return row


def installation_id() -> str:
    return hardware_id.current().installation_id


def seats_used(db: Session) -> int:
    return (
        db.query(MobileAccessPolicy)
        .join(AppUser, AppUser.id == MobileAccessPolicy.app_user_id)
        .filter(MobileAccessPolicy.enabled.is_(True), AppUser.active.is_(True), AppUser.role == Role.EMPLOYEE)
        .execution_options(**ALL_TENANTS)  # one license for the whole service, never one per company
        .count()
    )


def within_seats(db: Session, user_id: int, status: "LicenseStatus") -> bool:
    """0.9.1: with more enabled employees than the license covers (an edited database, an old over-limit state), only
    the first ``seats_allowed`` employees, in the order they were enabled, can punch."""
    if status.seats_used <= status.seats_allowed:
        return True
    ids = [row[0] for row in (
        db.query(MobileAccessPolicy.app_user_id)
        .join(AppUser, AppUser.id == MobileAccessPolicy.app_user_id)
        .filter(MobileAccessPolicy.enabled.is_(True), AppUser.active.is_(True), AppUser.role == Role.EMPLOYEE)
        .order_by(MobileAccessPolicy.id).limit(max(0, status.seats_allowed)).execution_options(**ALL_TENANTS).all())]
    return user_id in ids


def parse_license(text: str) -> dict[str, Any]:
    key = _public_key()
    if key is None:
        raise LicenseFormatError("Esta instalación no tiene la clave pública del proveedor; no puede verificar licencias.")
    compact = "".join((text or "").split())
    if compact.startswith("CANEIT-LIC-1."):
        raise LicenseFormatError("Esta licencia es del formato anterior (con validación en línea). Pide a CANE-IT el archivo de licencia vitalicia para este equipo.")
    payload = verify_token(LICENSE_PREFIX, compact, key)
    if not payload.get("license_id") or int(payload.get("blocks", 0)) < 1 or not payload.get("installation_id") or not isinstance(payload.get("hw"), dict):
        raise LicenseFormatError("La licencia no indica número de licencia, bloques o equipo válidos.")
    return payload


def _belongs_here(lic: dict) -> bool:
    return hardware_id.matches(hardware_id.Fingerprint.from_dict(lic.get("hw")), hardware_id.current())


def evaluate(db: Session, now: datetime | None = None) -> LicenseStatus:
    row = get_state(db)
    used = seats_used(db)
    fp = hardware_id.current()
    base = dict(installation_id=fp.installation_id, seats_used=used, hardware_stable=bool(fp.anchor) or fp.known_support() >= 3)

    def demo(state: str, message: str) -> LicenseStatus:
        return LicenseStatus(state=state, message=message, seats_allowed=DEMO_SEATS, punching_allowed=True, **base)

    if not row.license_text:
        return demo("demo", f"Modo demostración: hasta {DEMO_SEATS} empleados con checada móvil. Envía el código de solicitud a CANE-IT para recibir tu licencia.")
    try:
        lic = parse_license(row.license_text)
    except LicenseFormatError as exc:
        return demo("invalid", f"La licencia instalada no es válida ({exc}). Funcionando en modo demostración.")
    blocks = int(lic.get("blocks", 0))
    seats = blocks * SEATS_PER_BLOCK
    common = dict(license_id=str(lic["license_id"]), customer=lic.get("customer"), blocks=blocks, sequence=int(lic.get("sequence", 1)),
                  issued_at=lic.get("issued_at"), licensed_installation_id=lic.get("installation_id"), **base)
    if not _belongs_here(lic):
        return LicenseStatus(state="other_machine", seats_allowed=0, punching_allowed=False,
                             message=(f"La licencia {lic['license_id']} pertenece al equipo {lic.get('installation_id')} y este equipo es "
                                      f"{fp.installation_id}. Las checadas móviles están detenidas: envía a CANE-IT el código de solicitud "
                                      "de traslado para recibir la licencia de este equipo."), **common)
    warnings = []
    if used > seats:
        warnings.append(f"Hay {used} empleados habilitados y la licencia cubre {seats}. No se podrán habilitar más.")
    elif seats - used <= max(2, seats // 10):
        warnings.append(f"Quedan {seats - used} lugares de {seats}. Para crecer, solicita otro bloque de {SEATS_PER_BLOCK}.")
    return LicenseStatus(state="active", message=f"Licencia vitalicia: {blocks} bloque(s) de {SEATS_PER_BLOCK} = {seats} empleados.",
                         seats_allowed=seats, punching_allowed=True, warnings=warnings, **common)


def install_license(db: Session, text: str, *, actor_id: int | None) -> LicenseStatus:
    payload = parse_license(text)
    fp = hardware_id.current()
    if not _belongs_here(payload):
        raise LicenseFormatError(f"Esta licencia es para el equipo {payload.get('installation_id')} y este equipo es {fp.installation_id}. "
                                 "Pide a CANE-IT la licencia con el código de solicitud de este equipo.")
    row = get_state(db)
    if row.license_text:
        try:
            current = parse_license(row.license_text)
        except LicenseFormatError:
            current = None
        if current and current.get("license_id") == payload.get("license_id") and int(payload.get("sequence", 1)) < int(current.get("sequence", 1)):
            raise LicenseFormatError("Este archivo es una versión anterior de tu licencia. Ya está instalada una más reciente.")
    row.license_text = "".join(text.split())
    row.license_installed_at = datetime.now(timezone.utc)
    row.validation_text = None
    row.last_error = None
    db.add(AuditLog(actor_id=actor_id, action="license.installed", entity="license", entity_id=str(payload["license_id"]),
                    details=f"blocks={payload.get('blocks')}; sequence={payload.get('sequence', 1)}; equipo={fp.installation_id}"))
    db.commit()
    return evaluate(db)


def _company(db: Session) -> str:
    try:
        from app import settings_store
        value = settings_store.get_value(db, "branding", {}) or {}
        return str(value.get("company_name", "")) if isinstance(value, dict) else ""
    except Exception:  # noqa: BLE001
        return ""


def _encode(prefix: str, payload: dict) -> str:
    body = base64.urlsafe_b64encode(json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode()).decode().rstrip("=")
    check = hashlib.sha256(f"{prefix}.{body}".encode()).hexdigest()[:8].upper()
    return f"{prefix}.{body}.{check}"


def decode_code(prefix: str, code: str) -> dict:
    """Read a request or release code (checksum only: these codes are information, not authorizations)."""
    compact = "".join((code or "").split())
    parts = compact.split(".")
    if len(parts) != 3 or parts[0] != prefix:
        raise LicenseFormatError("El código no tiene el formato esperado. Cópialo completo.")
    if hashlib.sha256(f"{parts[0]}.{parts[1]}".encode()).hexdigest()[:8].upper() != parts[2].upper():
        raise LicenseFormatError("El código está incompleto o tiene un error de copiado.")
    try:
        data = json.loads(base64.urlsafe_b64decode(parts[1] + "=" * (-len(parts[1]) % 4)).decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise LicenseFormatError("El código está dañado.") from exc
    if not isinstance(data, dict):
        raise LicenseFormatError("El código está dañado.")
    return data


def _previous_license(text: str) -> dict:
    """A license file from another machine (kept by the customer): proves which license is being recovered."""
    key = _public_key()
    if key is None:
        raise LicenseFormatError("Esta instalación no tiene la clave pública del proveedor.")
    lic = verify_token(LICENSE_PREFIX, "".join(text.split()), key)
    return {"license_id": lic.get("license_id"), "blocks": lic.get("blocks"), "sequence": lic.get("sequence", 1),
            "installation_id": lic.get("installation_id"), "customer": lic.get("customer")}


def request_code(db: Session, reason: str = "alta", *, previous_license_text: str | None = None,
                 previous_license_id: str | None = None, release_code: str | None = None) -> dict[str, Any]:
    """What the customer sends to CANE-IT. Only hashes: no serial numbers, names or locations."""
    if reason == "traslado":
        reason = "recuperar"
    if reason not in REQUEST_REASONS:
        reason = "alta"
    fp = hardware_id.current()
    status = evaluate(db)
    payload: dict[str, Any] = {
        "v": 1, "reason": reason, "installation_id": fp.installation_id, "hw": fp.as_dict(),
        "company": _company(db)[:120], "seats_used": status.seats_used, "app_version": APP_VERSION,
        "created_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        "license_id": status.license_id, "blocks": status.blocks, "sequence": status.sequence,
        "from_installation_id": status.licensed_installation_id if status.state == "other_machine" else None,
    }
    if reason == "recuperar":
        previous = None
        if previous_license_text and previous_license_text.strip():
            previous = _previous_license(previous_license_text)
        elif status.license_id:
            previous = {"license_id": status.license_id, "blocks": status.blocks, "sequence": status.sequence,
                        "installation_id": status.licensed_installation_id, "customer": status.customer}
        elif previous_license_id and previous_license_id.strip():
            previous = {"license_id": previous_license_id.strip()[:64]}
        if not previous:
            raise LicenseFormatError("Para recuperar una licencia indica su número o sube el archivo de licencia anterior.")
        payload.update(license_id=previous.get("license_id"), blocks=previous.get("blocks") or 0,
                       sequence=previous.get("sequence") or 0, from_installation_id=previous.get("installation_id"),
                       previous_customer=previous.get("customer"))
        if release_code and release_code.strip():
            release = decode_code(RELEASE_PREFIX, release_code)
            if previous.get("license_id") and release.get("license_id") != previous.get("license_id"):
                raise LicenseFormatError("El código de baja corresponde a otra licencia.")
            payload["release"] = release
    code = _encode(REQUEST_PREFIX, payload)
    return {"code": code, "reason": reason, "reason_label": REQUEST_REASONS[reason], "installation_id": fp.installation_id,
            "license_id": payload.get("license_id"), "with_release": bool(payload.get("release")),
            "filename": f"solicitud-licencia-{fp.installation_id}.txt"}


def release_license(db: Session, *, actor_id: int | None) -> dict[str, Any]:
    """«Liberar licencia»: removes the license from this machine and returns a release code for the vendor."""
    row = get_state(db)
    if not row.license_text:
        raise LicenseFormatError("Este equipo no tiene una licencia instalada.")
    lic = parse_license(row.license_text)
    fp = hardware_id.current()
    payload = {"v": 1, "license_id": lic["license_id"], "installation_id": fp.installation_id, "blocks": lic.get("blocks"),
               "sequence": lic.get("sequence", 1), "seats_used": seats_used(db), "company": _company(db)[:120],
               "released_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat()}
    code = _encode(RELEASE_PREFIX, payload)
    row.license_text = None
    row.license_installed_at = None
    db.add(AuditLog(actor_id=actor_id, action="license.released", entity="license", entity_id=str(lic["license_id"]),
                    details=f"equipo={fp.installation_id}; bloques={lic.get('blocks')}"))
    db.commit()
    return {"code": code, "license_id": lic["license_id"], "installation_id": fp.installation_id,
            "filename": f"baja-licencia-{lic['license_id']}-{fp.installation_id}.txt"}


def ensure_seat_available(db: Session) -> None:
    """Raise LicenseLimitError if enabling one more employee would exceed the license."""
    status = evaluate(db)
    if status.state in BLOCKING_STATES:
        raise LicenseLimitError(status.message)
    if status.seats_used + 1 > status.seats_allowed:
        raise LicenseLimitError(
            f"Límite de licencia alcanzado: {status.seats_used} de {status.seats_allowed} empleados con checada móvil. "
            f"Solicita otro bloque de {SEATS_PER_BLOCK} a CANE-IT o deshabilita a alguien."
        )


class LicenseLimitError(RuntimeError):
    pass

"""Privacy notice, employee acceptance, location retention and data export.

The default notice is a TEMPLATE: each customer must review it with their own
legal counsel (LFPDPPP in Mexico) and edit it from the panel before go-live.
"""
from __future__ import annotations

import hashlib
from datetime import datetime, timedelta, timezone
import re
from typing import Any

from sqlalchemy.orm import Session

from app.config import settings
from app.models import AppSetting, AppUser, AttendanceAttempt, AuditLog, Punch, PunchPhoto, PrivacyAcceptance

DEFAULT_NOTICE = """AVISO DE PRIVACIDAD PARA EMPLEADOS: CONTROL DE ASISTENCIA MÓVIL
BORRADOR PENDIENTE DE REVISIÓN POR UN ABOGADO.

Responsable: {company}, con domicilio en {address}, es responsable de tus datos personales.

Datos que se tratan: nombre, número de empleado, departamento y puesto, correo para enviarte el código de activación, usuario de la aplicación, identificador del teléfono, fecha y hora de cada checada, y la ubicación GPS del teléfono SOLO en el momento de registrar una checada. No se rastrea la ubicación de forma continua. No se tratan datos personales sensibles.{photo_data}

Finalidades: registrar tus entradas y salidas, verificar que se hagan desde un lugar de trabajo autorizado, calcular asistencia, retardos, horas extra, vacaciones y permisos, y cumplir obligaciones laborales. Todas son necesarias para la relación de trabajo; tus datos no se usan para otros fines ni para mercadotecnia.

Conservación: la ubicación exacta se conserva {days} días y después se elimina; el registro de asistencia (fecha, hora, sitio) se conserva el tiempo que exige la ley laboral.{photo_keep}

Quién trata tus datos: {storage} {transfers}No se venden ni se comparten con otros terceros salvo obligación legal.

Derechos ARCO y limitación del uso: puedes solicitar acceso, rectificación, cancelación u oposición, revocar tu consentimiento o pedir que se limite el uso de tus datos en {contact}. Se te responde en un máximo de 20 días y, si procede, se hace efectivo en los 15 días siguientes. El trámite es gratuito.

Cambios a este aviso: te avisaremos en la aplicación y te pediremos aceptarlo de nuevo antes de tu siguiente checada. Cada versión queda guardada.

Al aceptar, confirmas que leíste este aviso."""
COMPANY_FIELDS = {"company_legal_name": "razón social de la empresa", "company_address": "domicilio de la empresa",
                  "company_privacy_contact": "correo o área para derechos ARCO"}
PLACEHOLDER = re.compile(r"\[[^\]\n]{2,80}\]")  # «[Razón social]» and the like, left unfilled


def _key(db: Session, key: str) -> str:
    """Each company has its own notice; the principal company keeps the pre-SaaS key."""
    from app.tenancy import DEFAULT_TENANT_ID, tenant_of
    company = tenant_of(db)
    return f"t{company}:{key}" if company not in (None, DEFAULT_TENANT_ID) else key


def _get(db: Session, key: str) -> str | None:
    row = db.get(AppSetting, _key(db, key))
    return row.value if row else None


def _set(db: Session, key: str, value: str) -> None:
    key = _key(db, key)
    row = db.get(AppSetting, key)
    if row is None:
        db.add(AppSetting(key=key, value=value))
    else:
        row.value = value


def _transfers_text(db: Session) -> str:
    """0.7.2: say exactly which providers take part with the current configuration (storage ≠ transmission)."""
    from app import settings_store
    parts = []
    try:
        tunnel = bool(settings_store.get_secret(db, "cloudflare_tunnel_token"))
    except Exception:  # noqa: BLE001
        tunnel = False
    if tunnel and not settings.platform_legal_name.strip():  # on the platform, _storage_text already names Cloudflare
        parts.append("Las checadas desde fuera de la red de la empresa viajan cifradas a través de Cloudflare, Inc. "
                     "(servicio de conexión segura), que no las almacena")
    if settings.gis_online_maps:
        parts.append("Para mostrar mapas en el panel de administración, el navegador descarga imágenes de la zona desde OpenStreetMap "
                     "(no se envían nombres ni datos de empleados)")
    if settings.gis_geocoding_enabled:
        parts.append("Las búsquedas de direcciones que hace el administrador al dibujar sitios de trabajo se consultan en OpenStreetMap")
    return (". ".join(parts) + ". ") if parts else ""


PHOTO_DATA = (" Cuando la empresa lo activa, también una fotografía de tu rostro tomada con la cámara frontal del teléfono "
              "en el momento de cada checada, como evidencia de que la registraste tú. Esa fotografía no se usa para "
              "reconocimiento facial, no se envía a BioStar X y solo la ven las personas autorizadas por la empresa; cada "
              "consulta queda registrada.")


def _photo_keep() -> str:
    days = settings.photo_evidence_retention_days
    if days > 0:
        return f" Las fotografías de evidencia se conservan {days} días y después se eliminan."
    return " Las fotografías de evidencia se conservan mientras la empresa las necesite como evidencia de asistencia."


def mentions_photo(text: str) -> bool:
    import re
    return re.search(r"fotograf|\bfotos?\b|selfie", (text or "").lower()) is not None


def missing_company_fields() -> list[str]:
    return [label for name, label in COMPANY_FIELDS.items() if not getattr(settings, name).strip()]


def _storage_text(company: str) -> str:
    """1.0.0: on the SaaS the platform keeps the data on the company's behalf (encargada); on-prem, the company does."""
    platform, hosting = settings.platform_legal_name.strip(), settings.platform_hosting.strip()
    if not platform:
        return f"Los datos se guardan en el servidor de {company}."
    return (f"Los datos se guardan en la plataforma de {platform}, que los trata solo por cuenta de {company} como "
            f"encargada{', en servidores de ' + hosting if hosting else ''}. Las conexiones de la aplicación y del panel "
            "pasan cifradas por Cloudflare, Inc. (nombre de dominio, certificado y protección contra ataques), que puede "
            "procesar la dirección IP y los datos técnicos de la conexión fuera de México y no guarda tus checadas.")


def current_notice(db: Session) -> dict[str, Any]:
    from app import evidence
    photos = evidence.enabled()
    custom = _get(db, "privacy_notice_text")
    company = settings.company_legal_name.strip() or "[PENDIENTE: razón social de la empresa]"
    text = custom or DEFAULT_NOTICE.format(
        days=settings.location_retention_days, transfers=_transfers_text(db), company=company,
        address=settings.company_address.strip() or "[PENDIENTE: domicilio de la empresa]",
        contact=settings.company_privacy_contact.strip() or "[PENDIENTE: correo o área para derechos ARCO]",
        storage=_storage_text(company),
        photo_data=PHOTO_DATA if photos else "", photo_keep=_photo_keep() if photos else "")
    # Every change of the template's text (company data, providers, photo) is a new version employees accept again.
    version = _get(db, "privacy_notice_version") if custom else "p-" + hashlib.sha256(text.encode("utf-8")).hexdigest()[:10]
    missing = [] if custom else missing_company_fields()
    warning = None
    if photos and custom and not mentions_photo(custom):
        warning = ("La foto de evidencia está activa, pero tu aviso de privacidad personalizado no menciona la fotografía. "
                   "Agrégala (qué se toma, para qué, quién la ve y cuántos días se guarda) y guarda el aviso: los "
                   "empleados lo aceptarán de nuevo antes de su siguiente checada.")
    return {"text": text, "version": version, "is_template": custom is None, "photo_warning": warning,
            "complete": not missing and not PLACEHOLDER.search(text), "missing": missing}


def update_notice(db: Session, text: str, *, actor_id: int) -> dict[str, str]:
    from app import legal
    found = PLACEHOLDER.search(text)
    if found:
        raise ValueError(f"Completa «{found.group(0)}» antes de publicar el aviso.")
    version = datetime.now(timezone.utc).strftime("v%Y%m%d%H%M%S")
    _set(db, "privacy_notice_text", text.strip())
    _set(db, "privacy_notice_version", version)
    legal.keep_text(db, "aviso", text.strip())
    db.add(AuditLog(actor_id=actor_id, action="privacy.notice_updated", entity="privacy", entity_id=version))
    db.commit()
    return current_notice(db)


def has_accepted(db: Session, user: AppUser) -> bool:
    """The employee accepted both the current terms and the current notice of their company."""
    from app import legal
    return legal.has_accepted(db, user, "aviso", current_notice(db)["version"]) and legal.has_accepted(db, user, "terminos")


def accept(db: Session, user: AppUser, channel: str, *, terms: bool, notice_ok: bool, request=None) -> dict[str, Any]:
    """Two separate boxes: the platform's terms of use and the company's privacy notice."""
    from fastapi import HTTPException
    from app import legal
    if not (terms and notice_ok):
        raise HTTPException(422, "Marca las dos casillas: Términos y condiciones y Aviso de privacidad.")
    notice = current_notice(db)
    if not notice["complete"]:
        raise HTTPException(409, "Tu empresa todavía no completa su aviso de privacidad. Avísale a tu administrador.")
    if legal.missing_platform_fields():
        raise HTTPException(409, legal.NOT_READY)
    terms_doc = legal.document("terminos", db)
    legal.record(db, user, "terminos", terms_doc["text"], terms_doc["version"], channel, request)
    legal.record(db, user, "aviso", notice["text"], notice["version"], channel, request)
    db.commit()
    return {"accepted": True, "version": notice["version"]}


def apply_retention(db: Session, now: datetime | None = None) -> dict[str, int]:
    """Remove exact coordinates after LOCATION_RETENTION_DAYS; delete old rejected attempts; erase evidence photos
    after PHOTO_EVIDENCE_RETENTION_DAYS (0.9.3).

    The punch itself (who, when, which geofence, distance) stays: it is the
    attendance record. A value of 0 disables each rule.
    """
    now = now or datetime.now(timezone.utc)
    anonymized = deleted = 0
    if settings.location_retention_days > 0:
        cutoff = now - timedelta(days=settings.location_retention_days)
        for punch in db.query(Punch).filter(Punch.recorded_at < cutoff, (Punch.latitude != 0) | (Punch.longitude != 0)).all():
            punch.latitude = 0.0
            punch.longitude = 0.0
            anonymized += 1
    if settings.rejected_attempt_retention_days > 0:
        cutoff = now - timedelta(days=settings.rejected_attempt_retention_days)
        deleted = db.query(AttendanceAttempt).filter(AttendanceAttempt.attempted_at < cutoff).delete(synchronize_session=False)
    db.commit()
    from app import evidence
    photos = evidence.apply_retention(db, now)  # 0.9.3
    if anonymized or deleted or photos:
        db.add(AuditLog(action="privacy.retention_applied", entity="privacy",
                        details=f"coordenadas_eliminadas={anonymized}; intentos_eliminados={deleted}; fotos_eliminadas={photos}"))
    db.commit()
    return {"locations_removed": anonymized, "attempts_deleted": int(deleted or 0), "photos_deleted": photos}


def apply_retention_all_companies(now: datetime | None = None) -> dict[int, dict[str, int]]:
    """Each company's retention, with its own retention days."""
    from app.config import current_tenant
    from app.db import SessionLocal
    from app.models import Tenant
    from app.tenancy import set_tenant
    with SessionLocal() as db:
        company_ids = [row.id for row in db.query(Tenant.id).order_by(Tenant.id)]
    results = {}
    for company_id in company_ids:
        token = current_tenant.set(company_id)
        try:
            with SessionLocal() as db:
                set_tenant(db, company_id)
                results[company_id] = apply_retention(db, now)
        finally:
            current_tenant.reset(token)
    return results


def export_employee(db: Session, user: AppUser) -> dict[str, Any]:
    punches = db.query(Punch).filter(Punch.employee_id == user.id).order_by(Punch.recorded_at).all()
    attempts = db.query(AttendanceAttempt).filter(AttendanceAttempt.employee_id == user.id).order_by(AttendanceAttempt.attempted_at).all()
    acceptances = db.query(PrivacyAcceptance).filter(PrivacyAcceptance.app_user_id == user.id).all()
    iso = lambda v: v.isoformat() if v else None
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "account": {"username": user.username, "full_name": user.full_name, "biostar_user_id": user.biostar_user_id, "active": user.active},
        "punches": [{"recorded_at": iso(p.recorded_at), "type": p.punch_type.value, "latitude": p.latitude, "longitude": p.longitude,
                     "accuracy_m": p.accuracy_m, "geofence_id": p.geofence_id, "device_id": p.device_id} for p in punches],
        "rejected_attempts": [{"attempted_at": iso(a.attempted_at), "reason": a.reason, "latitude": a.latitude, "longitude": a.longitude} for a in attempts],
        "privacy_acceptances": [{"document": a.document, "version": a.notice_version, "accepted_at": iso(a.accepted_at),
                                 "channel": a.channel, "ip": a.ip, "text_sha256": a.text_sha256} for a in acceptances],
        # 0.9.3: which punches have an evidence photo. The images themselves are handed over from the panel.
        "evidence_photos": [{"punch_recorded_at": iso(p.recorded_at), "taken_at": iso(ph.created_at), "sha256": ph.sha256,
                             "signed_by_phone": ph.signed, "status": "eliminada" if ph.deleted_at else "guardada",
                             "deleted_at": iso(ph.deleted_at)}
                            for p, ph in db.query(Punch, PunchPhoto).join(PunchPhoto, PunchPhoto.punch_id == Punch.id)
                            .filter(Punch.employee_id == user.id).order_by(Punch.recorded_at).all()],
    }

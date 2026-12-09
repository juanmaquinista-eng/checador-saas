"""1.0.0 · the platform creates a company and sends its sign-up link; the client creates its administrator there.

The link is single-use, expires, and only the SHA-256 of its token is stored (like the phones' activation codes).
Sending it again cancels the previous one. The same page collects the data the employees' privacy notice needs
(legal name, address, ARCO contact), the company's logo and color, and its responsible person and billing data.

Billing data follows the SAT's CFDI 4.0 catalogs so a payment gateway and a PAC can use it later; nothing here
charges or stamps invoices.
"""
from __future__ import annotations

import hashlib
import logging
import re
import secrets
from datetime import date, datetime, timedelta, timezone

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field, ValidationError, field_validator, model_validator
from sqlalchemy import update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import legal, settings_store
from app.account import ensure_email_free, panel_url
from app.config import settings
from app.db import SessionLocal, get_db
from app.models import AppUser, CompanyInvite, Role, Tenant
from app.security import ensure_new_password, hash_password, require_admin, require_confirmation
from app.services import audit
from app.tenancy import set_tenant

LOGGER = logging.getLogger("caneit.signup")
router = APIRouter()
INVITE_DAYS = 7
EMAIL_RE = r"^[^@\s]+@[^@\s]+\.[^@\s]+$"
STATIC = __import__("pathlib").Path(__file__).parent / "static"

# SAT catalog c_RegimenFiscal: code -> (description, applies to persona física, applies to persona moral)
TAX_REGIMES = {
    "601": ("General de Ley Personas Morales", False, True),
    "603": ("Personas Morales con Fines no Lucrativos", False, True),
    "605": ("Sueldos y Salarios e Ingresos Asimilados a Salarios", True, False),
    "606": ("Arrendamiento", True, False),
    "607": ("Régimen de Enajenación o Adquisición de Bienes", True, False),
    "608": ("Demás ingresos", True, False),
    "610": ("Residentes en el Extranjero sin Establecimiento Permanente en México", True, True),
    "611": ("Ingresos por Dividendos (socios y accionistas)", True, False),
    "612": ("Personas Físicas con Actividades Empresariales y Profesionales", True, False),
    "614": ("Ingresos por intereses", True, False),
    "615": ("Régimen de los ingresos por obtención de premios", True, False),
    "616": ("Sin obligaciones fiscales", True, False),
    "620": ("Sociedades Cooperativas de Producción que optan por diferir sus ingresos", False, True),
    "621": ("Incorporación Fiscal", True, False),
    "622": ("Actividades Agrícolas, Ganaderas, Silvícolas y Pesqueras", False, True),
    "623": ("Opcional para Grupos de Sociedades", False, True),
    "624": ("Coordinados", False, True),
    "625": ("Actividades Empresariales con ingresos a través de Plataformas Tecnológicas", True, False),
    "626": ("Régimen Simplificado de Confianza", True, True),
}
# SAT catalog c_UsoCFDI, only the uses that fit paying for a service (personal deductions D01-D10 left out)
CFDI_USES = {
    "G01": "Adquisición de mercancías", "G02": "Devoluciones, descuentos o bonificaciones", "G03": "Gastos en general",
    "I01": "Construcciones", "I02": "Mobiliario y equipo de oficina por inversiones", "I03": "Equipo de transporte",
    "I04": "Equipo de cómputo y accesorios", "I05": "Dados, troqueles, moldes, matrices y herramental",
    "I06": "Comunicaciones telefónicas", "I07": "Comunicaciones satelitales", "I08": "Otra maquinaria y equipo",
    "S01": "Sin efectos fiscales",
}
RFC_RE = re.compile(r"^([A-ZÑ&]{3,4})(\d{6})([A-Z\d]{3})$")
GENERIC_RFCS = {"XAXX010101000", "XEXX010101000"}
REQUIRED_AT_SIGNUP = ("contact_name", "contact_email", "rfc", "tax_name", "tax_regime", "tax_zip", "cfdi_use")


# ------------------------------------------------------------------ company profile (responsible person, billing)
class ProfileIn(BaseModel):
    contact_name: str = Field(default="", max_length=160)
    contact_phone: str = Field(default="", max_length=30)
    contact_email: str = Field(default="", max_length=200)
    rfc: str = Field(default="", max_length=13)
    tax_name: str = Field(default="", max_length=254)
    tax_regime: str = Field(default="", max_length=3)
    tax_zip: str = Field(default="", max_length=5)
    cfdi_use: str = Field(default="G03", max_length=4)
    billing_email: str = Field(default="", max_length=200)

    @field_validator("*", mode="before")
    @classmethod
    def strip(cls, value):
        return value.strip() if isinstance(value, str) else value

    @field_validator("contact_email", "billing_email")
    @classmethod
    def check_email(cls, value: str) -> str:
        if value and not re.match(EMAIL_RE, value):
            raise ValueError("Escribe un correo válido.")
        return value.lower()

    @field_validator("contact_phone")
    @classmethod
    def check_phone(cls, value: str) -> str:
        if value and not re.fullmatch(r"\+?[\d\s().-]{10,20}", value):
            raise ValueError("Escribe el teléfono con lada, 10 dígitos.")
        return value

    @field_validator("rfc")
    @classmethod
    def check_rfc(cls, value: str) -> str:
        value = value.upper().replace(" ", "").replace("-", "")
        if not value or value in GENERIC_RFCS:
            return value
        match = RFC_RE.match(value)
        try:
            ok = bool(match) and date(2000 + int(match[2][:2]) % 100, int(match[2][2:4]), int(match[2][4:])) is not None
        except ValueError:
            ok = False
        if not ok:
            raise ValueError("El RFC no tiene el formato del SAT: 12 caracteres (persona moral) o 13 (persona física).")
        return value

    @field_validator("tax_name")
    @classmethod
    def check_tax_name(cls, value: str) -> str:
        return re.sub(r"\s+", " ", value).upper()  # as written in the Constancia de Situación Fiscal

    @field_validator("tax_zip")
    @classmethod
    def check_zip(cls, value: str) -> str:
        if value and not re.fullmatch(r"\d{5}", value):
            raise ValueError("El código postal fiscal tiene 5 dígitos.")
        return value

    @field_validator("tax_regime")
    @classmethod
    def check_regime(cls, value: str) -> str:
        if value and value not in TAX_REGIMES:
            raise ValueError("Elige un régimen fiscal del catálogo del SAT.")
        return value

    @field_validator("cfdi_use")
    @classmethod
    def check_use(cls, value: str) -> str:
        if value and value.upper() not in CFDI_USES:
            raise ValueError("Elige un uso de CFDI del catálogo del SAT.")
        return value.upper()

    @model_validator(mode="after")
    def regime_fits_rfc(self):
        if self.rfc and self.tax_regime and self.rfc not in GENERIC_RFCS:
            _, fisica, moral = TAX_REGIMES[self.tax_regime]
            if not (fisica if len(self.rfc) == 13 else moral):
                kind = "persona física" if len(self.rfc) == 13 else "persona moral"
                raise ValueError(f"El régimen {self.tax_regime} no aplica a una {kind} (según la longitud del RFC).")
        return self


def _profile_key(company: int) -> str:
    return f"t{company}:company_profile"


def get_profile(db: Session, company: int) -> dict:
    return ProfileIn.model_construct(**{**ProfileIn().model_dump(), **(settings_store.get_value(db, _profile_key(company), {}) or {})}).model_dump()


def catalogs() -> dict:
    return {"tax_regimes": [{"code": k, "name": v[0], "fisica": v[1], "moral": v[2]} for k, v in TAX_REGIMES.items()],
            "cfdi_uses": [{"code": k, "name": v} for k, v in CFDI_USES.items()]}


@router.get("/api/admin/platform/companies/{company_id}/profile")
def read_profile(company_id: int, _: AppUser = Depends(require_admin), db: Session = Depends(get_db)):
    if db.get(Tenant, company_id) is None:
        raise HTTPException(404, "Empresa no encontrada.")
    return {"profile": get_profile(db, company_id), **catalogs()}


@router.put("/api/admin/platform/companies/{company_id}/profile")
def write_profile(company_id: int, payload: ProfileIn, admin: AppUser = Depends(require_admin), db: Session = Depends(get_db)):
    if db.get(Tenant, company_id) is None:
        raise HTTPException(404, "Empresa no encontrada.")
    settings_store.set_value(db, _profile_key(company_id), payload.model_dump())
    audit(db, admin.id, "platform.company_profile", "tenant", str(company_id), f"RFC {payload.rfc or '-'}")
    db.commit()
    return {"profile": payload.model_dump()}


@router.get("/api/admin/company/profile")
def own_profile(admin: AppUser = Depends(require_admin), db: Session = Depends(get_db)):
    return {"profile": get_profile(db, admin.tenant_id), **catalogs()}


@router.put("/api/admin/company/profile")
def write_own_profile(payload: ProfileIn, admin: AppUser = Depends(require_admin), db: Session = Depends(get_db)):
    if any(not getattr(payload, k) for k in REQUIRED_AT_SIGNUP):
        raise HTTPException(422, "Completa el responsable y los datos de facturación.")
    settings_store.set_value(db, _profile_key(admin.tenant_id), payload.model_dump())
    audit(db, admin.id, "company.profile_updated", "tenant", str(admin.tenant_id), f"RFC {payload.rfc}")
    db.commit()
    return {"profile": payload.model_dump()}


# ------------------------------------------------------------------ invitation link
def token_hash(token: str) -> str:
    return hashlib.sha256(("caneit-signup:" + token).encode("ascii")).hexdigest()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value


def require_public_url() -> None:
    if not settings.panel_public_url.strip():  # account.panel_url would fall back to this computer's name
        raise HTTPException(409, "Configura primero la dirección pública del panel (Servicios y configuración → Seguridad): "
                                 "es la que lleva el enlace de registro.")


def signup_link(token: str) -> str:
    return f"{panel_url()}/registro#t={token}"  # in the fragment: never in server or proxy logs


def invite_status(db: Session, company_id: int) -> dict | None:
    row = db.query(CompanyInvite).filter(CompanyInvite.tenant_id == company_id).order_by(CompanyInvite.id.desc()).first()
    if row is None:
        return None
    status = ("used" if row.used_at else "revoked" if row.revoked_at else
              "expired" if _aware(row.expires_at) <= _now() else "pending")
    return {"status": status, "email": row.email, "expires_at": _aware(row.expires_at).isoformat(),
            "email_status": row.email_status, "email_error": row.email_error}


def _email_text(company: str, link: str, expires: datetime) -> tuple[str, str]:
    subject = f"Registra a {company} en el checador"
    body = (f"Hola:\n\nTu proveedor del servicio de checador dio de alta a {company}. Para empezar, abre este enlace, "
            f"crea tu cuenta de administrador con este correo y completa los datos de tu empresa:\n\n{link}\n\n"
            f"El enlace vence el {expires.strftime('%d/%m/%Y')} (UTC) y solo funciona una vez. "
            "Si no esperabas este correo, ignóralo.\n")
    return subject, body


def _send_sync(to: str, subject: str, body: str) -> None:
    from app.notify import _send_email_sync
    _send_email_sync(subject, body, to)


SEND = _send_sync  # replaced in tests


async def send_invite(db: Session, company: Tenant, email: str, actor: AppUser) -> dict:
    """Cancel any pending link of this company and send a new one. The caller commits."""
    import asyncio
    from app.notify import smtp_configured
    require_public_url()
    if db.query(AppUser.id).filter(AppUser.tenant_id == company.id, AppUser.role == Role.ADMIN).execution_options(all_tenants=True).first():
        raise HTTPException(409, "Esta empresa ya tiene administrador: ya no necesita enlace de registro.")
    now = _now()
    db.execute(update(CompanyInvite).where(CompanyInvite.tenant_id == company.id, CompanyInvite.used_at.is_(None),
                                           CompanyInvite.revoked_at.is_(None)).values(revoked_at=now))
    token = secrets.token_urlsafe(32)
    row = CompanyInvite(tenant_id=company.id, email=email, token_hash=token_hash(token), created_by=actor.id,
                        expires_at=now + timedelta(days=INVITE_DAYS))
    db.add(row)
    link = signup_link(token)
    if not smtp_configured():
        row.email_status, row.email_error = "smtp_not_configured", "El correo de la plataforma no está configurado: copia el enlace y envíalo tú."
    else:
        try:
            await asyncio.to_thread(SEND, email, *_email_text(company.name, link, row.expires_at))
            row.email_status = "sent"
        except Exception as exc:  # noqa: BLE001
            LOGGER.warning("No se pudo enviar el enlace de registro: %s", exc)
            row.email_status, row.email_error = "failed", f"{type(exc).__name__}: {str(exc)[:240]}"
    audit(db, actor.id, "platform.company_invited", "tenant", str(company.id), f"{email} · correo={row.email_status}")
    return {"link": link, "email": email, "email_status": row.email_status, "email_error": row.email_error,
            "expires_at": row.expires_at.isoformat()}


class InviteCompanyIn(BaseModel):
    name: str = Field(min_length=2, max_length=160)
    slug: str = Field(min_length=3, max_length=60, pattern=r"^[a-z0-9]+(-[a-z0-9]+)*$")
    admin_email: str = Field(max_length=200, pattern=EMAIL_RE)


class ResendIn(BaseModel):
    admin_email: str | None = Field(default=None, max_length=200, pattern=EMAIL_RE)


@router.post("/api/admin/platform/companies/invite", status_code=201, dependencies=[Depends(require_confirmation)])
async def invite_company(payload: InviteCompanyIn, admin: AppUser = Depends(require_admin), db: Session = Depends(get_db)):
    email = payload.admin_email.strip().lower()
    ensure_email_free(db, email)
    require_public_url()  # before the company exists: a refused link leaves nothing behind
    company = Tenant(slug=payload.slug, name=payload.name.strip())
    db.add(company)
    try:
        db.flush()
    except IntegrityError:
        raise HTTPException(409, "Ya existe una empresa con ese identificador.")
    sent = await send_invite(db, company, email, admin)
    db.commit()
    return {"id": company.id, "name": company.name, **sent}


@router.post("/api/admin/platform/companies/{company_id}/invite", dependencies=[Depends(require_confirmation)])
async def resend_invite(company_id: int, payload: ResendIn, admin: AppUser = Depends(require_admin), db: Session = Depends(get_db)):
    company = db.get(Tenant, company_id)
    if company is None:
        raise HTTPException(404, "Empresa no encontrada.")
    last = invite_status(db, company_id)
    email = (payload.admin_email or (last or {}).get("email") or "").strip().lower()
    if not email:
        raise HTTPException(422, "Escribe el correo del administrador.")
    ensure_email_free(db, email)
    sent = await send_invite(db, company, email, admin)
    db.commit()
    return {"id": company.id, "name": company.name, **sent}


# ------------------------------------------------------------------ public sign-up page
GENERIC_INVALID = "El enlace no es válido. Pide uno nuevo a tu proveedor del servicio."


class TokenIn(BaseModel):
    token: str = Field(min_length=20, max_length=100)


def _usable(db: Session, request: Request, token: str) -> CompanyInvite:
    from app.mobile_enroll import _check_throttle, _register_failure  # same per-address limit as the phones' codes
    _check_throttle(request)
    row = db.query(CompanyInvite).filter(CompanyInvite.token_hash == token_hash(token)).first()
    if row is None:
        _register_failure(request)
        raise HTTPException(404, GENERIC_INVALID)
    if row.used_at:
        raise HTTPException(410, "Este enlace ya se usó. Entra al panel con tu correo y contraseña.")
    if row.revoked_at:
        raise HTTPException(410, "Este enlace fue reemplazado por uno más reciente. Usa el último que recibiste.")
    if _aware(row.expires_at) <= _now():
        raise HTTPException(410, "Este enlace venció. Pide uno nuevo a tu proveedor del servicio.")
    company = db.get(Tenant, row.tenant_id)
    if company is None or not company.active:
        raise HTTPException(403, "El servicio de esta empresa está suspendido. Contacta a tu proveedor.")
    return row


@router.get("/registro", include_in_schema=False)
def signup_page():
    page = (STATIC / "registro.html").read_text(encoding="utf-8")
    return HTMLResponse(page, headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})


@router.post("/api/signup/preview")
def signup_preview(payload: TokenIn, request: Request, db: Session = Depends(get_db)):
    row = _usable(db, request, payload.token)
    company = db.get(Tenant, row.tenant_id)
    own = settings_store.TENANT_OVERRIDES.get(company.id, {})
    return {"company": company.name, "email": row.email, "profile": get_profile(db, company.id), **catalogs(),
            "legal": {k: own.get(k, "") for k in ("company_legal_name", "company_address", "company_privacy_contact")},
            "docs": [{"doc": d, "title": legal.DOCS[d]} for d in legal.PANEL_DOCS]}


def _form_profile(**values) -> ProfileIn:
    try:
        profile = ProfileIn(**values)
    except ValidationError as exc:
        raise HTTPException(422, " ".join(e["msg"].removeprefix("Value error, ") for e in exc.errors()))
    missing = [k for k in REQUIRED_AT_SIGNUP if not getattr(profile, k)]
    if missing:
        raise HTTPException(422, "Completa el responsable y los datos de facturación.")
    return profile


@router.post("/api/signup")
async def signup(request: Request, token: str = Form(..., min_length=20, max_length=100),
                 full_name: str = Form(..., min_length=2, max_length=160), password: str = Form(..., max_length=200),
                 terminos: bool = Form(False), privacidad: bool = Form(False),
                 company_legal_name: str = Form(..., min_length=2, max_length=200),
                 company_address: str = Form(..., min_length=10, max_length=400),
                 company_privacy_contact: str = Form(..., min_length=5, max_length=200),
                 primary_color: str = Form("#2e6be6", pattern=r"^#[0-9a-fA-F]{6}$"),
                 contact_name: str = Form(""), contact_phone: str = Form(""), contact_email: str = Form(""),
                 rfc: str = Form(""), tax_name: str = Form(""), tax_regime: str = Form(""), tax_zip: str = Form(""),
                 cfdi_use: str = Form("G03"), billing_email: str = Form(""),
                 logo: UploadFile | None = File(None), db: Session = Depends(get_db)):
    from app.setup_wizard import BrandingIn, _brand_key, logo_kind, save_logo
    row = _usable(db, request, token)
    if not (terminos and privacidad):
        raise HTTPException(422, "Marca las dos casillas: Términos y condiciones y Aviso de privacidad.")
    if settings.legal_acceptance_required and legal.missing_platform_fields():
        raise HTTPException(409, legal.NOT_READY)
    profile = _form_profile(contact_name=contact_name, contact_phone=contact_phone, contact_email=contact_email, rfc=rfc,
                            tax_name=tax_name, tax_regime=tax_regime, tax_zip=tax_zip, cfdi_use=cfdi_use,
                            billing_email=billing_email or row.email)
    content = await logo.read(1024 * 1024 + 1) if logo and logo.filename else b""
    if content:
        logo_kind(content)
    username = re.sub(r"[^a-z0-9_.-]", "", row.email.split("@")[0])[:80].ljust(3, "0")
    ensure_new_password(password, username, full_name)
    ensure_email_free(db, row.email)
    company = db.get(Tenant, row.tenant_id)
    with SessionLocal() as cdb:  # everything below belongs to the new company
        set_tenant(cdb, company.id)
        # claim the link first: of two submissions at once, only one gets past this line
        if not cdb.execute(update(CompanyInvite).where(CompanyInvite.id == row.id, CompanyInvite.used_at.is_(None))
                           .values(used_at=_now())).rowcount:
            raise HTTPException(410, "Este enlace ya se usó. Entra al panel con tu correo y contraseña.")
        user = AppUser(username=username, full_name=full_name.strip(), email=row.email, role=Role.ADMIN, active=True,
                       password_hash=hash_password(password), must_change_password=False)
        cdb.add(user)
        try:
            cdb.flush()
        except IntegrityError:
            raise HTTPException(409, "Ese correo ya lo usa otra cuenta del panel.")
        for doc in legal.PANEL_DOCS:
            d = legal.document(doc, cdb)
            legal.record(cdb, user, doc, d["text"], d["version"], "registro", request)
        audit(cdb, user.id, "company.signed_up", "tenant", str(company.id), row.email)
        try:  # commits all of the above together; a value the settings refuse leaves nothing saved
            settings_store.save(cdb, {"company_legal_name": company_legal_name.strip(), "company_address": company_address.strip(),
                                      "company_privacy_contact": company_privacy_contact.strip()}, actor_id=user.id)
        except settings_store.SettingsError as exc:
            raise HTTPException(422, str(exc))
        except IntegrityError:
            raise HTTPException(409, "Ese correo ya lo usa otra cuenta del panel.")
        settings_store.set_value(cdb, _profile_key(company.id), profile.model_dump())
        settings_store.set_value(cdb, _brand_key(company.id), BrandingIn(company_name=company.name, primary_color=primary_color).model_dump())
    if content:
        save_logo(company.id, content)
    return {"ok": True, "email": row.email, "panel": panel_url() + "/"}

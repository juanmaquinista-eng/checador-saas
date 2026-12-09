"""1.0.0 · Terms, the platform's privacy notice, cookie and refund policies, and the evidence of who accepted what.

The texts are drafts in app/data/legal for a lawyer to review. Each acceptance stores who (a snapshot of name and
e-mail), when, from which IP and browser, through which channel, and the SHA-256 of the exact text; the text itself
is kept once in ``legal_texts``. Nothing here is ever updated or deleted.
"""
from __future__ import annotations

import csv
import hashlib
import io
from html import escape
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.config import settings
from app.db import get_db
from app.models import AppSetting, AppUser, AuditLog, LegalText, PrivacyAcceptance, Role
from app.netpolicy import client_ip
from app.permissions import require_perm
from app.security import get_current_user, require_admin
from app.tenancy import ALL_TENANTS, DEFAULT_TENANT_ID

DIR = Path(__file__).parent / "data" / "legal"
DOCS = {"terminos": "Términos y condiciones", "privacidad": "Aviso de privacidad", "cookies": "Política de cookies",
        "reembolso": "Política de reembolso"}
PANEL_DOCS = ("terminos", "privacidad")
CUSTOM_KEY = "legal_text:"  # app_settings key of the platform's edited version of each document
PLATFORM_FIELDS = {"platform_legal_name": "razón social del proveedor", "platform_address": "domicilio del proveedor",
                   "platform_contact_email": "correo de contacto del proveedor", "platform_hosting": "proveedor de hospedaje"}
NOT_READY = ("El proveedor del servicio todavía no completa sus datos legales (razón social, domicilio, correo y "
             "hospedaje). Pídeselo antes de aceptar.")
router = APIRouter()


def sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def missing_platform_fields() -> list[str]:
    return [label for name, label in PLATFORM_FIELDS.items() if not getattr(settings, name).strip()]


def _template(db: Session, doc: str) -> tuple[str, bool]:
    """The platform's edited text, or the shipped draft. Returns (text with {placeholders}, edited)."""
    row = db.get(AppSetting, CUSTOM_KEY + doc)
    return (row.value, True) if row else ((DIR / f"{doc}.md").read_text(encoding="utf-8"), False)


def document(doc: str, db: Session) -> dict:
    if doc not in DOCS:
        raise HTTPException(404, "Documento no encontrado.")
    text = _template(db, doc)[0]
    for name, label in PLATFORM_FIELDS.items():  # replace, not str.format: an edited text may contain braces
        text = text.replace("{" + name + "}", getattr(settings, name).strip() or f"[PENDIENTE: {label}]")
    text = text.strip()
    return {"doc": doc, "title": DOCS[doc], "text": text, "version": sha256(text)[:12], "complete": not missing_platform_fields()}


def _accepted(db: Session, user: AppUser, doc: str, version: str) -> bool:
    return db.query(PrivacyAcceptance.id).filter(PrivacyAcceptance.app_user_id == user.id, PrivacyAcceptance.document == doc,
                                                 PrivacyAcceptance.notice_version == version).first() is not None


def has_accepted(db: Session, user: AppUser, doc: str, version: str | None = None) -> bool:
    return _accepted(db, user, doc, version or document(doc, db)["version"])


def keep_text(db: Session, doc: str, text: str) -> str:
    """Store this exact text once per company; returns its SHA-256."""
    digest = sha256(text)
    if db.query(LegalText.id).filter(LegalText.document == doc, LegalText.sha256 == digest).first() is None:
        db.add(LegalText(document=doc, sha256=digest, text=text))
    return digest


def record(db: Session, user: AppUser, doc: str, text: str, version: str, channel: str, request: Request | None) -> None:
    """Store one acceptance (and the exact text, once). The caller commits."""
    if _accepted(db, user, doc, version):
        return
    digest = keep_text(db, doc, text)
    ip = client_ip(request) if request else None
    agent = (request.headers.get("user-agent") or "")[:300] if request else None
    db.add(PrivacyAcceptance(app_user_id=user.id, document=doc, notice_version=version, text_sha256=digest, channel=channel[:20],
                             ip=ip, user_agent=agent, who=f"{user.full_name} <{user.email or user.username}>"[:400]))
    db.add(AuditLog(actor_id=user.id, action="legal.accepted", entity=doc, entity_id=version, ip=ip,
                    details=f"canal={channel}; sha256={digest}"))


def panel_pending(db: Session, user: AppUser) -> list[str]:
    """What a panel user of a client company still has to accept. The platform's own staff accept nothing."""
    if not settings.legal_acceptance_required or user.role == Role.EMPLOYEE or user.tenant_id == DEFAULT_TENANT_ID:
        return []
    return [doc for doc in PANEL_DOCS if not has_accepted(db, user, doc)]


def require_panel_acceptance(db: Session, user: AppUser) -> None:
    if panel_pending(db, user):
        raise HTTPException(403, "Antes de usar el panel acepta los Términos y condiciones y el Aviso de privacidad.")


# ------------------------------------------------------------------ public pages
PAGE = """<!doctype html><html lang="es"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="robots" content="noindex"><title>{title}</title><link rel="stylesheet" href="/static/legal.css?v=1.0.0"></head>
<body><main><nav>{nav}</nav><article><h1>{title}</h1><p class="meta">Versión {version}</p><div class="text">{text}</div></article></main></body></html>"""


@router.get("/legal/{doc}", include_in_schema=False)
def legal_page(doc: str, db: Session = Depends(get_db)):
    d = document(doc, db)
    nav = " · ".join(f'<a href="/legal/{k}"{" aria-current=page" if k == doc else ""}>{v}</a>' for k, v in DOCS.items())
    return HTMLResponse(PAGE.format(title=escape(d["title"]), version=d["version"], text=escape(d["text"]), nav=nav))


@router.get("/api/legal/{doc}")
def legal_json(doc: str, db: Session = Depends(get_db)):
    return document(doc, db)


# ------------------------------------------------------------------ panel acceptance
class AcceptIn(BaseModel):
    terminos: bool = False
    privacidad: bool = False


@router.get("/api/auth/legal")
def legal_status(user: AppUser = Depends(get_current_user), db: Session = Depends(get_db)):
    pending = panel_pending(db, user)
    return {"pending": [document(doc, db) for doc in pending], "ready": not missing_platform_fields()}


@router.post("/api/auth/legal/accept")
def legal_accept(payload: AcceptIn, request: Request, user: AppUser = Depends(get_current_user), db: Session = Depends(get_db)):
    if not (payload.terminos and payload.privacidad):
        raise HTTPException(422, "Marca las dos casillas: Términos y condiciones y Aviso de privacidad.")
    if missing_platform_fields():
        raise HTTPException(409, NOT_READY)
    for doc in PANEL_DOCS:
        d = document(doc, db)
        record(db, user, doc, d["text"], d["version"], "panel", request)
    db.commit()
    return {"pending": []}


# ------------------------------------------------------------------ evidence for the authority
CSV_COLUMNS = ["fecha_utc", "empresa_id", "usuario_id", "persona", "documento", "version", "sha256_del_texto", "canal", "ip", "navegador"]


@router.get("/api/admin/legal/acceptances.csv")
def acceptances_csv(admin: AppUser = Depends(require_perm("audit.view")), db: Session = Depends(get_db)):
    """Every acceptance of this company; the platform's staff get every company's."""
    query = db.query(PrivacyAcceptance).order_by(PrivacyAcceptance.accepted_at)
    if admin.tenant_id == DEFAULT_TENANT_ID:
        query = query.execution_options(**ALL_TENANTS)
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(CSV_COLUMNS)
    for a in query.all():
        writer.writerow([a.accepted_at.isoformat() if a.accepted_at else "", a.tenant_id, a.app_user_id, a.who or "", a.document,
                         a.notice_version, a.text_sha256 or "", a.channel or "", a.ip or "", a.user_agent or ""])
    db.add(AuditLog(actor_id=admin.id, action="legal.exported", entity="legal", ip=None))
    db.commit()
    return Response("\ufeff" + out.getvalue(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": 'attachment; filename="constancias-de-aceptacion.csv"'})


@router.get("/api/admin/legal/texts/{digest}")
def accepted_text(digest: str, admin: AppUser = Depends(require_perm("audit.view")), db: Session = Depends(get_db)):
    """The exact text behind a SHA-256 of the CSV."""
    query = db.query(LegalText).filter(LegalText.sha256 == digest)
    if admin.tenant_id == DEFAULT_TENANT_ID:
        query = query.execution_options(**ALL_TENANTS)
    row = query.first()
    if row is None:
        raise HTTPException(404, "No hay un texto con esa huella.")
    return Response(row.text, media_type="text/plain; charset=utf-8")


# ------------------------------------------------------------------ the platform edits the texts
class TextIn(BaseModel):
    text: str = Field(default="", max_length=60000)


def _admin_view(db: Session, doc: str) -> dict:
    template, edited = _template(db, doc)
    versions = (db.query(LegalText.sha256, LegalText.created_at).filter(LegalText.document == doc)
                .order_by(LegalText.created_at.desc()).all())
    return {**document(doc, db), "template": template, "edited": edited,
            "versions": [{"sha256": v.sha256, "created_at": v.created_at.isoformat()} for v in versions]}


@router.get("/api/admin/platform/legal")
def legal_texts(admin: AppUser = Depends(require_admin), db: Session = Depends(get_db)):
    """Only the platform reaches /api/admin/platform/ (main.PLATFORM_PATHS)."""
    return [_admin_view(db, doc) for doc in DOCS]


@router.put("/api/admin/platform/legal/{doc}")
def legal_text_update(doc: str, payload: TextIn, request: Request, admin: AppUser = Depends(require_admin),
                      db: Session = Depends(get_db)):
    """A new version: whoever accepted the previous one accepts again (its SHA-256 changes). Empty = the shipped draft."""
    if doc not in DOCS:
        raise HTTPException(404, "Documento no encontrado.")
    text = payload.text.strip()
    if text and len(text) < 200:
        raise HTTPException(422, "El texto parece incompleto (mínimo 200 caracteres).")
    row = db.get(AppSetting, CUSTOM_KEY + doc)
    if not text:
        if row is not None:
            db.delete(row)
    elif row is None:
        db.add(AppSetting(key=CUSTOM_KEY + doc, value=text))
    else:
        row.value = text
    db.flush()
    d = document(doc, db)
    keep_text(db, doc, d["text"])  # every published version stays, even before anyone accepts it
    db.add(AuditLog(actor_id=admin.id, action="legal.text_updated", entity=doc, entity_id=d["version"], ip=client_ip(request),
                    details="restaurado el borrador original" if not text else None))
    db.commit()
    return _admin_view(db, doc)

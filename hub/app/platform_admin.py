"""1.0.0 (SaaS): the platform administrator (an administrator of the principal company) manages customer companies.

Reached only by the principal company (main.PLATFORM_PATHS) and only by administrators (require_admin).
"""
from __future__ import annotations

import re

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.account import ensure_email_free, new_temporary_password
from app.db import SessionLocal, get_db
from app.models import AppUser, Role, Tenant
from app.security import hash_password, require_admin, require_confirmation
from app.services import audit
from app.tenancy import ALL_TENANTS, set_tenant

router = APIRouter(prefix="/api/admin/platform")


class CompanyIn(BaseModel):
    name: str = Field(min_length=2, max_length=160)
    slug: str = Field(min_length=3, max_length=60, pattern=r"^[a-z0-9]+(-[a-z0-9]+)*$")
    admin_name: str = Field(min_length=2, max_length=160)
    admin_email: str = Field(max_length=200, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class CompanyUpdateIn(BaseModel):
    active: bool | None = None
    biostar_enabled: bool | None = None


def _view(company: Tenant) -> dict:
    return {"id": company.id, "slug": company.slug, "name": company.name, "active": company.active,
            "biostar_enabled": company.biostar_enabled, "created_at": company.created_at.isoformat()}


@router.get("/companies")
def list_companies(_: AppUser = Depends(require_admin), db: Session = Depends(get_db)):
    from app.company_signup import invite_status
    with_admin = {t for (t,) in db.query(AppUser.tenant_id).filter(AppUser.role == Role.ADMIN).execution_options(**ALL_TENANTS)}
    return [{**_view(c), "has_admin": c.id in with_admin, "invite": invite_status(db, c.id)} for c in db.query(Tenant).order_by(Tenant.id)]


@router.post("/companies", status_code=201, dependencies=[Depends(require_confirmation)])
def create_company(payload: CompanyIn, admin: AppUser = Depends(require_admin), db: Session = Depends(get_db)):
    email = payload.admin_email.strip().lower()
    if db.query(Tenant).filter(Tenant.slug == payload.slug).first():
        raise HTTPException(409, "Ya existe una empresa con ese identificador.")
    ensure_email_free(db, email)
    temporary = new_temporary_password()
    # The company and its first administrator are saved together or not at all: never a company nobody can enter.
    with SessionLocal() as company_db:  # the administrator belongs to the new company, not to the platform's
        company = Tenant(slug=payload.slug, name=payload.name.strip())
        company_db.add(company)
        company_db.flush()
        set_tenant(company_db, company.id)
        company_db.add(AppUser(username=re.sub(r"[^a-z0-9_.-]", "", email.split("@")[0])[:80].ljust(3, "0"),
                               full_name=payload.admin_name.strip(), email=email, role=Role.ADMIN, active=True,
                               password_hash=hash_password(temporary), must_change_password=True))
        try:
            company_db.commit()
        except IntegrityError:  # the same identifier or e-mail was taken a moment ago by another request
            raise HTTPException(409, "Ya existe una empresa con ese identificador o una cuenta del panel con ese correo.")
    audit(db, admin.id, "platform.company_created", "tenant", str(company.id), f"{company.name} · admin {email}")
    db.commit()
    return {**_view(company), "admin_email": email, "temporary_password": temporary}


@router.patch("/companies/{company_id}", dependencies=[Depends(require_confirmation)])
def update_company(company_id: int, payload: CompanyUpdateIn, admin: AppUser = Depends(require_admin), db: Session = Depends(get_db)):
    company = db.get(Tenant, company_id)
    if company is None:
        raise HTTPException(404, "Empresa no encontrada.")
    if company_id == admin.tenant_id and payload.active is False:
        raise HTTPException(409, "La empresa de la plataforma no se puede suspender.")
    changes = payload.model_dump(exclude_none=True)
    for key, value in changes.items():
        setattr(company, key, value)
    audit(db, admin.id, "platform.company_updated", "tenant", str(company_id), str(changes))
    db.commit()
    return _view(company)

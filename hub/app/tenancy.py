"""Multi-company (tenant) isolation.

Every ``TenantScoped`` row belongs to one company. A session tagged with ``set_tenant`` only reads, updates and
deletes that company's rows, and every row it creates is stamped with that company. A session with no tag (login
before the user is known, background jobs, migrations) is unscoped: it sees every company, and new rows go to
``DEFAULT_TENANT_ID``.
"""
from __future__ import annotations

import jwt
from sqlalchemy import ForeignKey, event
from sqlalchemy.orm import Mapped, ORMExecuteState, Session, declared_attr, mapped_column, with_loader_criteria

from app.config import settings

DEFAULT_TENANT_ID = 1  # the company every pre-SaaS installation's data belongs to
_KEY = "tenant_id"


class TenantScoped:
    @declared_attr
    def tenant_id(cls) -> Mapped[int]:
        return mapped_column(ForeignKey("tenants.id"), index=True, nullable=False, default=DEFAULT_TENANT_ID)


class SharedOrTenant:
    """Rows with no company are shared by all (built-in roles); the rest belong to one company like TenantScoped.
    Only the principal company may change shared rows."""
    @declared_attr
    def tenant_id(cls) -> Mapped[int | None]:
        return mapped_column(ForeignKey("tenants.id"), index=True, nullable=True, default=None)


ALL_TENANTS = {"all_tenants": True}  # .execution_options(**ALL_TENANTS): a check that must see every company


def set_tenant(db: Session, tenant_id: int) -> None:
    current = db.info.get(_KEY)
    if current is not None and current != tenant_id:
        raise RuntimeError("La sesión de base de datos ya pertenece a otra empresa.")
    db.info[_KEY] = tenant_id


def act_as(db: Session, tenant_id: int) -> None:
    """For requests without a panel or phone token (activation, refresh, phone sign-in): the session sees that company
    and the rest of the request reads its rules (session length, device confirmation, photo, time zone)."""
    from app.config import current_tenant
    set_tenant(db, tenant_id)
    current_tenant.set(tenant_id)  # the request runs in its own copied context: nothing leaks to other requests


def ensure_company_active(db: Session, tenant_id: int) -> None:
    from fastapi import HTTPException
    from app.models import Tenant
    company = db.get(Tenant, tenant_id)
    if company is None or not company.active:
        raise HTTPException(403, "El servicio de esta empresa está suspendido. Contacta a tu proveedor.")


def tenant_of(db: Session) -> int | None:
    return db.info.get(_KEY)


def tenant_from_bearer(authorization: str | None) -> int | None:
    """Company of a signed panel or phone token, read before the endpoint runs so the whole request sees its
    settings. Only a valid signature counts; the endpoint's own authentication still decides access."""
    if not authorization or not authorization.lower().startswith("bearer "):
        return None
    try:
        tid = jwt.decode(authorization[7:], settings.secret_key, algorithms=["HS256"]).get("tid")
    except jwt.InvalidTokenError:
        return None
    return tid if isinstance(tid, int) else None


# The platform administrator configures and syncs a client company's BioStar X by naming it in this header.
ACTING_HEADER = "x-caneit-company"
ACTING_PATHS = ("/api/admin/integrations/biostar", "/api/admin/biostar/sync", "/api/admin/biostar/pending-removals")


def acting_company(path: str, header: str | None, token_tenant: int | None) -> int | None:
    """The company named in the header, when the platform's own user may act for it on this path; else None."""
    if header and header.isdigit() and token_tenant == DEFAULT_TENANT_ID and path.startswith(ACTING_PATHS):
        return int(header)
    return None


@event.listens_for(Session, "do_orm_execute")
def _only_this_tenant(state: ORMExecuteState) -> None:
    tenant_id = state.session.info.get(_KEY)
    if tenant_id is None or state.is_column_load or state.is_relationship_load or state.execution_options.get("all_tenants"):
        return
    if state.is_select or state.is_update or state.is_delete:
        state.statement = state.statement.options(
            with_loader_criteria(TenantScoped, lambda cls: cls.tenant_id == tenant_id, include_aliases=True),
            with_loader_criteria(SharedOrTenant, lambda cls: (cls.tenant_id == tenant_id) | cls.tenant_id.is_(None),
                                 include_aliases=True))


@event.listens_for(Session, "before_flush")
def _stamp_tenant(session: Session, _context, _instances) -> None:
    tenant_id = session.info.get(_KEY)
    if tenant_id is None:
        return
    for obj in session.new:
        if isinstance(obj, (TenantScoped, SharedOrTenant)):
            if obj.tenant_id is None:
                obj.tenant_id = tenant_id
            elif obj.tenant_id != tenant_id:
                raise RuntimeError("Intento de guardar un registro de otra empresa.")
    for obj in list(session.dirty) + list(session.deleted):
        owner = getattr(obj, "tenant_id", None) if isinstance(obj, (TenantScoped, SharedOrTenant)) else tenant_id
        if owner != tenant_id and not (owner is None and tenant_id == DEFAULT_TENANT_ID):
            raise RuntimeError("Intento de modificar un registro de otra empresa.")

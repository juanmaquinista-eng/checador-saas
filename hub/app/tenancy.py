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


def set_tenant(db: Session, tenant_id: int) -> None:
    current = db.info.get(_KEY)
    if current is not None and current != tenant_id:
        raise RuntimeError("La sesión de base de datos ya pertenece a otra empresa.")
    db.info[_KEY] = tenant_id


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


@event.listens_for(Session, "do_orm_execute")
def _only_this_tenant(state: ORMExecuteState) -> None:
    tenant_id = state.session.info.get(_KEY)
    if tenant_id is None or state.is_column_load or state.is_relationship_load:
        return
    if state.is_select or state.is_update or state.is_delete:
        state.statement = state.statement.options(with_loader_criteria(
            TenantScoped, lambda cls: cls.tenant_id == tenant_id, include_aliases=True))


@event.listens_for(Session, "before_flush")
def _stamp_tenant(session: Session, _context, _instances) -> None:
    tenant_id = session.info.get(_KEY)
    if tenant_id is None:
        return
    for obj in session.new:
        if isinstance(obj, TenantScoped):
            if obj.tenant_id is None:
                obj.tenant_id = tenant_id
            elif obj.tenant_id != tenant_id:
                raise RuntimeError("Intento de guardar un registro de otra empresa.")
    for obj in session.dirty:
        if isinstance(obj, TenantScoped) and obj.tenant_id != tenant_id:
            raise RuntimeError("Intento de modificar un registro de otra empresa.")

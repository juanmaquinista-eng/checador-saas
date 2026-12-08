"""Authorization scopes: which employees a panel user may see.

Administrators and roles with scope «all» see everyone. Roles with scope
«assigned» (e.g. Supervisor) only see the BioStar X employees whose department
or user group is listed in the user's SupervisorScope. Enforced in the backend
for every staff endpoint; the UI only mirrors it.
"""
from __future__ import annotations

from fastapi import Depends, HTTPException
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import AppUser, BioStarEmployee, Role, SupervisorScope
from app.security import get_current_user


def require_staff(user: AppUser = Depends(get_current_user)) -> AppUser:
    if user.role not in (Role.ADMIN, Role.SUPERVISOR):
        raise HTTPException(403, "Esta función es solo para el personal del panel.")
    return user


def supervisor_scope(db: Session, user: AppUser) -> SupervisorScope | None:
    return db.query(SupervisorScope).filter(SupervisorScope.app_user_id == user.id).first()


def allowed_biostar_ids(db: Session, user: AppUser) -> set[str] | None:
    """None means unrestricted (administrator)."""
    from app.permissions import scope_mode
    if user.role == Role.ADMIN:
        return None
    if user.role != Role.SUPERVISOR:
        return set()
    if scope_mode(db, user) == "all":
        return None
    scope = supervisor_scope(db, user)
    if not scope:
        return set()
    departments = {str(d).strip().lower() for d in (scope.departments or []) if str(d).strip()}
    groups = {str(g).strip() for g in (scope.user_group_ids or []) if str(g).strip()}
    if not departments and not groups:
        return set()
    allowed: set[str] = set()
    for emp in db.query(BioStarEmployee).all():
        if (emp.department or "").strip().lower() in departments or (emp.user_group_id or "") in groups:
            allowed.add(emp.biostar_user_id)
    return allowed


def ensure_in_scope(db: Session, user: AppUser, biostar_user_id: str | None, *, manage: bool = False,
                    permission: str = "employees.edit") -> None:
    from app.permissions import has_perm
    if manage and not has_perm(db, user, permission):
        raise HTTPException(403, "Tu rol es solo de consulta para esta función.")
    allowed = allowed_biostar_ids(db, user)
    if allowed is None:
        return
    if not biostar_user_id or biostar_user_id not in allowed:
        raise HTTPException(403, "Este empleado no pertenece a tu personal asignado.")
    if manage:
        scope = supervisor_scope(db, user)
        if scope is not None and not scope.can_manage_access:
            raise HTTPException(403, "Tu perfil de supervisor es solo de consulta.")

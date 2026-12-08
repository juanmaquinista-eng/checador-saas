"""«Usuarios y roles» and «Bitácora de seguridad» (0.7.0).

Rules that keep the permission model safe:
* Only administrators create, edit, reset or deactivate administrator accounts.
* Nobody can hand out a permission they do not have themselves (no escalation).
* The «Administrador» role cannot be edited or deleted; built-in roles cannot be deleted.
* The last active administrator cannot be deactivated or demoted.
* Nobody can deactivate, demote or reset the second factor of their own account here.
"""
from __future__ import annotations

import csv
import io
import json
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from app import permissions as perms
from app.account import (_iso, clean_email, ensure_email_free, close_sessions, lock_remaining_minutes, new_temporary_password, set_password,
                         requires_2fa)
from app.config import settings
from app.db import get_db
from app.models import AccessRole, AppUser, AuditLog, BioStarEmployee, PasswordResetRequest, Role, SupervisorScope
from app.permissions import require_perm
from app.scopes import allowed_biostar_ids
from app.credential_policy import ensure_username, username_problems
from app.security import ensure_new_password, hash_password
from app.services import audit

from app.security import require_confirmation
from app.tenancy import ALL_TENANTS, DEFAULT_TENANT_ID, tenant_of
router = APIRouter(prefix="/api/admin/access")
log_router = APIRouter(prefix="/api/admin/security-log")


# ------------------------------------------------------------------ helpers
def _role_view(db: Session, role: AccessRole) -> dict:
    if role.key == perms.ADMIN_KEY:
        users = db.query(AppUser).filter(AppUser.role == Role.ADMIN).count()
    else:
        users = db.query(AppUser).filter(AppUser.role == Role.SUPERVISOR, AppUser.access_role_id == role.id).count()
    return {"id": role.id, "key": role.key, "name": role.name, "description": role.description or "",
            "permissions": perms.clean_permissions(role.permissions), "scope_mode": role.scope_mode,
            "require_2fa": bool(role.require_2fa), "builtin": bool(role.builtin), "locked": role.key == perms.ADMIN_KEY,
            "users": users}


def _user_view(db: Session, user: AppUser, scope: SupervisorScope | None, pending: set[int]) -> dict:
    role = perms.role_of(db, user)
    mode = perms.scope_mode(db, user)
    return {
        "id": user.id, "username": user.username, "full_name": user.full_name, "email": user.email,
        "active": user.active, "is_admin": user.role == Role.ADMIN,
        "role_id": role.id if role else None, "role_name": role.name if role else "Sin rol",
        "scope_mode": mode,
        "departments": (scope.departments or []) if scope else [], "user_group_ids": (scope.user_group_ids or []) if scope else [],
        "employees_in_scope": None if mode == "all" else len(allowed_biostar_ids(db, user) or set()),
        "totp_enabled": bool(user.totp_enabled), "requires_2fa": requires_2fa(db, user),
        "must_change_password": bool(user.must_change_password),
        "weak_username": bool(username_problems(user.username)),
        "locked_minutes": lock_remaining_minutes(user), "last_login_at": _iso(user.last_login_at),
        "pending_request": user.id in pending,
    }


def _panel_user(db: Session, user_id: int) -> AppUser:
    user = db.get(AppUser, user_id)
    if not user or user.role not in (Role.ADMIN, Role.SUPERVISOR):
        raise HTTPException(404, "Usuario no encontrado.")
    return user


# 0.7.2 · Delegated administration never widens anyone's reach.
#  * Only an administrator grants «todo el personal» (role scope «all»): creating, duplicating or editing a role
#    with that scope, or assigning such a role to a user.
#  * A delegated user only assigns departments / groups inside their own scope, and can't widen their own.
#  * A delegated user only manages accounts that are not more powerful than them: no administrators, no accounts
#    with scope «all», no permissions they lack and no personnel outside their scope. Otherwise a password reset
#    would let them sign in as someone who sees more.
#  * Built-in roles and roles with scope «all» affect the whole company: only an administrator edits them.
ONLY_ADMIN_ALL = "Solo un administrador puede dar acceso a todo el personal."


def _norm_dept(value: str) -> str:
    return str(value).strip().lower()


def _actor_domain(db: Session, actor: AppUser) -> tuple[set[str], set[str]] | None:
    """None = unrestricted (administrator or a role that already sees everyone)."""
    if actor.role == Role.ADMIN or perms.scope_mode(db, actor) == "all":
        return None
    scope = db.query(SupervisorScope).filter(SupervisorScope.app_user_id == actor.id).first()
    if not scope:
        return set(), set()
    return {_norm_dept(d) for d in scope.departments or []}, {str(g).strip() for g in scope.user_group_ids or []}


def _guard_scope_lists(db: Session, actor: AppUser, departments: list[str], groups: list[str]) -> None:
    domain = _actor_domain(db, actor)
    if domain is None:
        return
    depts, grps = domain
    extra = [d for d in _clean_list(departments) if _norm_dept(d) not in depts] + \
            [f"grupo {g}" for g in _clean_list(groups) if g not in grps]
    if extra:
        raise HTTPException(403, "Solo puedes asignar departamentos o grupos de tu propio alcance. Fuera de tu alcance: "
                            + ", ".join(extra[:10]))


def _guard_role_scope(actor: AppUser, scope_mode: str) -> None:
    if scope_mode == "all" and actor.role != Role.ADMIN:
        raise HTTPException(403, ONLY_ADMIN_ALL)


def _manage_problem(db: Session, actor: AppUser, target: AppUser) -> str | None:
    if actor.role == Role.ADMIN:
        return None
    if target.role == Role.ADMIN:
        return "Solo un administrador puede modificar cuentas de administrador."
    if target.id == actor.id:
        return None
    if perms.scope_mode(db, target) == "all":
        return "Solo un administrador puede administrar cuentas con acceso a todo el personal."
    if perms.permissions_of(db, target) - perms.permissions_of(db, actor):
        return "No puedes administrar una cuenta con permisos que tu rol no tiene."
    scope = db.query(SupervisorScope).filter(SupervisorScope.app_user_id == target.id).first()
    try:
        _guard_scope_lists(db, actor, (scope.departments or []) if scope else [], (scope.user_group_ids or []) if scope else [])
    except HTTPException:
        return "Esta cuenta tiene personal asignado fuera de tu alcance."
    return None


def _guard_target(db: Session, actor: AppUser, target: AppUser) -> None:
    problem = _manage_problem(db, actor, target)
    if problem:
        raise HTTPException(403, problem)


def _guard_role_edit(db: Session, actor: AppUser, role: AccessRole) -> None:
    if role.tenant_id is None and tenant_of(db) not in (None, DEFAULT_TENANT_ID):
        raise HTTPException(403, "Los roles incluidos son de todo el servicio. Duplica el rol para personalizarlo.")
    if actor.role == Role.ADMIN:
        return
    if role.builtin:
        raise HTTPException(403, "Solo un administrador puede modificar los roles incluidos.")
    if role.scope_mode == "all":
        raise HTTPException(403, ONLY_ADMIN_ALL)
    for user in db.query(AppUser).filter(AppUser.access_role_id == role.id, AppUser.role == Role.SUPERVISOR).all():
        if _manage_problem(db, actor, user):
            raise HTTPException(403, f"El rol lo usa «{user.username}», una cuenta que no administras. Pide el cambio a un administrador.")


def _guard_grant(db: Session, actor: AppUser, permissions: list[str] | set[str]) -> None:
    missing = set(permissions) - perms.permissions_of(db, actor)
    if missing:
        raise HTTPException(403, "No puedes otorgar permisos que tu propio rol no tiene: " + ", ".join(sorted(missing)))


def _active_admins(db: Session) -> int:
    return db.query(AppUser).filter(AppUser.role == Role.ADMIN, AppUser.active.is_(True)).count()


def _pending_ids(db: Session) -> set[int]:
    return {r.app_user_id for r in db.query(PasswordResetRequest).filter(PasswordResetRequest.status == "pending").all()}


def _clean_list(values: list[str]) -> list[str]:
    seen: list[str] = []
    for value in values or []:
        value = str(value).strip()[:120]
        if value and value not in seen:
            seen.append(value)
    return seen


# ------------------------------------------------------------------ catalog & options
@router.get("/catalog")
def catalog(_: AppUser = Depends(require_perm("users.view", "roles.view", any_of=True))):
    return {"modules": perms.catalog()}


@router.get("/scope-options")
def scope_options(actor: AppUser = Depends(require_perm("users.view")), db: Session = Depends(get_db)):
    employees = db.query(BioStarEmployee).all()
    departments = sorted({e.department for e in employees if e.department})
    groups = {e.user_group_id: (e.user_group_name or e.user_group_id) for e in employees if e.user_group_id}
    domain = _actor_domain(db, actor)
    if domain is not None:  # delegated users only see (and may only assign) their own departments and groups
        departments = [d for d in departments if _norm_dept(d) in domain[0]]
        groups = {k: v for k, v in groups.items() if k in domain[1]}
    return {"departments": departments,
            "user_groups": [{"id": k, "name": v} for k, v in sorted(groups.items(), key=lambda kv: kv[1])]}


# ------------------------------------------------------------------ roles
class RoleIn(BaseModel):
    name: str = Field(min_length=2, max_length=80)
    description: str = Field(default="", max_length=300)
    permissions: list[str] = Field(default_factory=list, max_length=200)
    scope_mode: str = Field(default="assigned", pattern=r"^(all|assigned)$")
    require_2fa: bool = False


def _role_snapshot(role: AccessRole) -> dict:
    return {"nombre": role.name, "permisos": perms.clean_permissions(role.permissions),
            "alcance": "todo el personal" if role.scope_mode == "all" else "personal asignado",
            "exige dos pasos": bool(role.require_2fa)}


def _unique_name(db: Session, name: str, exclude: int | None = None) -> None:
    query = db.query(AccessRole).filter(func.lower(AccessRole.name) == name.strip().lower())
    if exclude:
        query = query.filter(AccessRole.id != exclude)
    if query.first():
        raise HTTPException(409, "Ya existe un rol con ese nombre.")


def _new_key(db: Session, name: str) -> str:
    base = "custom-" + perms.slug(name)
    key, n = base, 2
    while db.query(AccessRole).filter(AccessRole.key == key).execution_options(**ALL_TENANTS).first():
        key, n = f"{base}-{n}", n + 1
    return key


@router.get("/roles")
def list_roles(actor: AppUser = Depends(require_perm("users.view", "roles.view", any_of=True)), db: Session = Depends(get_db)):
    roles = db.query(AccessRole).order_by(AccessRole.builtin.desc(), AccessRole.name).all()
    order = {spec["key"]: i for i, spec in enumerate(perms.BUILTIN_ROLES)}
    roles.sort(key=lambda r: (order.get(r.key, 99), r.name.lower()))
    views = []
    for r in roles:
        view = _role_view(db, r)
        try:
            _guard_role_edit(db, actor, r)
            view["editable"] = r.key != perms.ADMIN_KEY and (actor.role == Role.ADMIN or actor.access_role_id != r.id)
        except HTTPException:
            view["editable"] = False
        view["assignable"] = actor.role == Role.ADMIN or (r.key != perms.ADMIN_KEY and r.scope_mode != "all"
                                                          and not set(view["permissions"]) - perms.permissions_of(db, actor))
        views.append(view)
    return views


@router.post("/roles", status_code=201, dependencies=[Depends(require_confirmation)])
def create_role(payload: RoleIn, actor: AppUser = Depends(require_perm("roles.create")), db: Session = Depends(get_db)):
    permissions = perms.clean_permissions(payload.permissions)
    _guard_grant(db, actor, permissions)
    _guard_role_scope(actor, payload.scope_mode)
    _unique_name(db, payload.name)
    role = AccessRole(key=_new_key(db, payload.name), name=payload.name.strip(), description=payload.description.strip(),
                      permissions=permissions, scope_mode=payload.scope_mode, require_2fa=payload.require_2fa, builtin=False)
    db.add(role)
    db.flush()
    audit(db, actor.id, "role.created", "role", str(role.id), json.dumps(_role_snapshot(role), ensure_ascii=False))
    db.commit()
    return _role_view(db, role)


@router.put("/roles/{role_id}", dependencies=[Depends(require_confirmation)])
def update_role(role_id: int, payload: RoleIn, actor: AppUser = Depends(require_perm("roles.edit")), db: Session = Depends(get_db)):
    role = db.get(AccessRole, role_id)
    if not role:
        raise HTTPException(404, "Rol no encontrado.")
    if role.key == perms.ADMIN_KEY:
        raise HTTPException(409, "El rol Administrador no se puede modificar.")
    permissions = perms.clean_permissions(payload.permissions)
    if actor.role != Role.ADMIN and actor.access_role_id == role.id:
        raise HTTPException(403, "No puedes modificar tu propio rol.")
    _guard_role_edit(db, actor, role)
    _guard_role_scope(actor, payload.scope_mode)
    _guard_grant(db, actor, set(permissions) ^ set(perms.clean_permissions(role.permissions)))
    _unique_name(db, payload.name, exclude=role.id)
    before = _role_snapshot(role)
    role.name, role.description = payload.name.strip(), payload.description.strip()
    role.permissions, role.scope_mode, role.require_2fa = permissions, payload.scope_mode, payload.require_2fa
    after = _role_snapshot(role)
    if before != after:
        for user in db.query(AppUser).filter(AppUser.access_role_id == role.id, AppUser.role == Role.SUPERVISOR).all():
            close_sessions(user)  # new permissions apply on the next sign-in
    added = sorted(set(after["permisos"]) - set(before["permisos"]))
    removed = sorted(set(before["permisos"]) - set(after["permisos"]))
    changes = {k: {"antes": before[k], "después": after[k]} for k in after if k != "permisos" and before[k] != after[k]}
    audit(db, actor.id, "role.updated", "role", str(role.id), json.dumps(
        {**changes, "permisos agregados": added, "permisos quitados": removed}, ensure_ascii=False))
    db.commit()
    return _role_view(db, role)


@router.post("/roles/{role_id}/duplicate", status_code=201, dependencies=[Depends(require_confirmation)])
def duplicate_role(role_id: int, actor: AppUser = Depends(require_perm("roles.create")), db: Session = Depends(get_db)):
    source = db.get(AccessRole, role_id)
    if not source:
        raise HTTPException(404, "Rol no encontrado.")
    permissions = perms.clean_permissions(source.permissions)
    _guard_grant(db, actor, permissions)
    _guard_role_scope(actor, source.scope_mode)
    name, n = f"{source.name} (copia)", 2
    while db.query(AccessRole).filter(func.lower(AccessRole.name) == name.lower()).first():
        name, n = f"{source.name} (copia {n})", n + 1
    role = AccessRole(key=_new_key(db, name), name=name[:80], description=source.description, permissions=permissions,
                      scope_mode=source.scope_mode, require_2fa=bool(source.require_2fa), builtin=False)
    db.add(role)
    db.flush()
    audit(db, actor.id, "role.duplicated", "role", str(role.id), f"desde={source.name}")
    db.commit()
    return _role_view(db, role)


@router.delete("/roles/{role_id}", dependencies=[Depends(require_confirmation)])
def delete_role(role_id: int, actor: AppUser = Depends(require_perm("roles.delete")), db: Session = Depends(get_db)):
    role = db.get(AccessRole, role_id)
    if not role:
        raise HTTPException(404, "Rol no encontrado.")
    if role.builtin:
        raise HTTPException(409, "Los roles incluidos no se pueden eliminar.")
    _guard_role_edit(db, actor, role)
    in_use = db.query(AppUser).filter(AppUser.access_role_id == role.id, AppUser.role == Role.SUPERVISOR).count()
    if in_use:
        raise HTTPException(409, f"El rol está asignado a {in_use} usuario(s). Asígnales otro rol antes de eliminarlo.")
    snapshot = json.dumps(_role_snapshot(role), ensure_ascii=False)
    db.delete(role)
    audit(db, actor.id, "role.deleted", "role", str(role_id), snapshot)
    db.commit()
    return {"deleted": True}


# ------------------------------------------------------------------ users
class UserIn(BaseModel):
    username: str = Field(min_length=3, max_length=80, pattern=r"^[A-Za-z0-9_.-]+$")
    full_name: str = Field(min_length=2, max_length=160)
    email: str | None = Field(default=None, max_length=200)
    role_id: int
    password: str | None = Field(default=None, max_length=128)
    departments: list[str] = Field(default_factory=list, max_length=100)
    user_group_ids: list[str] = Field(default_factory=list, max_length=100)


class UserUpdateIn(BaseModel):
    full_name: str = Field(min_length=2, max_length=160)
    email: str | None = Field(default=None, max_length=200)
    role_id: int
    departments: list[str] = Field(default_factory=list, max_length=100)
    user_group_ids: list[str] = Field(default_factory=list, max_length=100)
    active: bool = True


def _assign_role(db: Session, actor: AppUser, user: AppUser, role_id: int) -> AccessRole:
    role = db.get(AccessRole, role_id)
    if not role:
        raise HTTPException(422, "Selecciona un rol válido.")
    if role.key == perms.ADMIN_KEY:
        if actor.role != Role.ADMIN:
            raise HTTPException(403, "Solo un administrador puede asignar el rol Administrador.")
        user.role = Role.ADMIN
    else:
        _guard_grant(db, actor, perms.clean_permissions(role.permissions))
        _guard_role_scope(actor, role.scope_mode)
        user.role = Role.SUPERVISOR
    user.access_role_id = role.id
    return role


def _save_scope(db: Session, user: AppUser, departments: list[str], groups: list[str]) -> SupervisorScope:
    scope = db.query(SupervisorScope).filter(SupervisorScope.app_user_id == user.id).first()
    if scope is None:
        scope = SupervisorScope(app_user_id=user.id, can_manage_access=True)
        db.add(scope)
    scope.departments, scope.user_group_ids = _clean_list(departments), _clean_list(groups)
    scope.can_manage_access = True  # 0.7.0: the role's permissions decide what the user may change
    return scope


@router.get("/users")
def list_access_users(actor: AppUser = Depends(require_perm("users.view")), db: Session = Depends(get_db)):
    users = (db.query(AppUser).filter(AppUser.role.in_([Role.ADMIN, Role.SUPERVISOR]))
             .order_by(AppUser.active.desc(), AppUser.full_name).all())
    scopes = {s.app_user_id: s for s in db.query(SupervisorScope).all()}
    pending = _pending_ids(db)
    return [{**_user_view(db, u, scopes.get(u.id), pending), "manageable": _manage_problem(db, actor, u) is None} for u in users]


@router.post("/users", status_code=201, dependencies=[Depends(require_confirmation)])
def create_access_user(payload: UserIn, actor: AppUser = Depends(require_perm("users.create")), db: Session = Depends(get_db)):
    if db.query(AppUser).filter(func.lower(AppUser.username) == payload.username.lower()).first():
        raise HTTPException(409, "Ese nombre de usuario ya existe.")
    temporary = not payload.password
    password = payload.password or new_temporary_password()
    ensure_username(payload.username)
    ensure_new_password(password, payload.username, payload.full_name)
    email = clean_email(payload.email)
    if not email and tenant_of(db) not in (None, DEFAULT_TENANT_ID):
        raise HTTPException(422, "Escribe el correo: es con lo que la persona entra al panel.")
    ensure_email_free(db, email)
    user = AppUser(username=payload.username, full_name=payload.full_name.strip(), email=email,
                   password_hash=hash_password(password), role=Role.SUPERVISOR, active=True, must_change_password=True)
    role = _assign_role(db, actor, user, payload.role_id)
    _guard_scope_lists(db, actor, payload.departments, payload.user_group_ids)
    db.add(user)
    db.flush()
    scope = _save_scope(db, user, payload.departments, payload.user_group_ids)
    audit(db, actor.id, "user.created", "user", str(user.id), json.dumps(
        {"usuario": user.username, "rol": role.name, "departamentos": scope.departments, "grupos": scope.user_group_ids,
         "contraseña": "temporal generada" if temporary else "definida por el administrador (cambio obligatorio)"},
        ensure_ascii=False))
    db.commit()
    view = _user_view(db, user, scope, set())
    if temporary:
        view["temporary_password"] = password
    return view


@router.put("/users/{user_id}", dependencies=[Depends(require_confirmation)])
def update_access_user(user_id: int, payload: UserUpdateIn, actor: AppUser = Depends(require_perm("users.edit")), db: Session = Depends(get_db)):
    user = _panel_user(db, user_id)
    _guard_target(db, actor, user)
    scope = db.query(SupervisorScope).filter(SupervisorScope.app_user_id == user.id).first()
    old_role = perms.role_of(db, user)
    before = {"nombre": user.full_name, "correo": user.email, "rol": old_role.name if old_role else None, "activo": user.active,
              "departamentos": (scope.departments or []) if scope else [], "grupos": (scope.user_group_ids or []) if scope else []}
    was_admin, admins_before = user.role == Role.ADMIN, _active_admins(db)
    if (old_role.id if old_role else None) != payload.role_id:
        if user.id == actor.id:
            raise HTTPException(409, "No puedes cambiar tu propio rol.")
        _assign_role(db, actor, user, payload.role_id)
    if not payload.active and user.active:
        if user.id == actor.id:
            raise HTTPException(409, "No puedes desactivar tu propia cuenta.")
        if not perms.has_perm(db, actor, "users.delete"):
            raise HTTPException(403, "Tu rol no puede desactivar usuarios.")
    if was_admin and user.active and (user.role != Role.ADMIN or not payload.active) and admins_before <= 1:
        db.rollback()
        raise HTTPException(409, "Debe quedar al menos un administrador activo.")
    _guard_scope_lists(db, actor, payload.departments, payload.user_group_ids)
    if user.id == actor.id and actor.role != Role.ADMIN:
        current = {_norm_dept(d) for d in (scope.departments or [])} if scope else set()
        current_groups = set(scope.user_group_ids or []) if scope else set()
        if {_norm_dept(d) for d in _clean_list(payload.departments)} - current or set(_clean_list(payload.user_group_ids)) - current_groups:
            db.rollback()
            raise HTTPException(403, "No puedes ampliar tu propio alcance.")
    user.full_name, user.email, user.active = payload.full_name.strip(), clean_email(payload.email), payload.active
    if not user.email and tenant_of(db) not in (None, DEFAULT_TENANT_ID):
        raise HTTPException(422, "Escribe el correo: es con lo que la persona entra al panel.")
    ensure_email_free(db, user.email, user.id)
    scope = _save_scope(db, user, payload.departments, payload.user_group_ids)
    new_role = perms.role_of(db, user)
    after = {"nombre": user.full_name, "correo": user.email, "rol": new_role.name if new_role else None, "activo": user.active,
             "departamentos": scope.departments, "grupos": scope.user_group_ids}
    if before["rol"] != after["rol"] or before["activo"] != after["activo"] or before["departamentos"] != after["departamentos"] \
            or before["grupos"] != after["grupos"]:
        close_sessions(user)
    changes = {k: {"antes": before[k], "después": after[k]} for k in after if before[k] != after[k]}
    audit(db, actor.id, "user.role_changed" if "rol" in changes else "user.updated", "user", str(user.id),
          json.dumps(changes, ensure_ascii=False) if changes else "sin cambios")
    db.commit()
    return _user_view(db, user, scope, _pending_ids(db))


@router.post("/users/{user_id}/reset-password", dependencies=[Depends(require_confirmation)])
def admin_reset_password(user_id: int, actor: AppUser = Depends(require_perm("users.edit")), db: Session = Depends(get_db)):
    user = _panel_user(db, user_id)
    _guard_target(db, actor, user)
    if user.id == actor.id:
        raise HTTPException(409, "Para tu propia cuenta usa «Mi cuenta → Cambiar contraseña».")
    temporary = new_temporary_password()
    set_password(user, temporary, temporary=True)
    for request in db.query(PasswordResetRequest).filter(PasswordResetRequest.app_user_id == user.id,
                                                         PasswordResetRequest.status == "pending").all():
        request.status, request.resolved_by, request.resolved_at = "approved", actor.id, datetime.now(timezone.utc)
    audit(db, actor.id, "reset.password_by_admin", "user", str(user.id), "Contraseña temporal; cambio obligatorio; sesiones cerradas.")
    db.commit()
    return {"temporary_password": temporary, "username": user.username}


@router.post("/users/{user_id}/reset-2fa", dependencies=[Depends(require_confirmation)])
def admin_reset_2fa(user_id: int, actor: AppUser = Depends(require_perm("users.edit")), db: Session = Depends(get_db)):
    user = _panel_user(db, user_id)
    _guard_target(db, actor, user)
    if user.id == actor.id:
        raise HTTPException(409, "No puedes restablecer tu propia verificación en dos pasos desde aquí.")
    user.totp_enabled, user.totp_secret, user.recovery_codes = False, None, None
    close_sessions(user)
    audit(db, actor.id, "reset.2fa_by_admin", "user", str(user.id), "La cuenta deberá configurar de nuevo la app de verificación.")
    db.commit()
    return {"ok": True}


@router.post("/users/{user_id}/logout")
def admin_close_sessions(user_id: int, actor: AppUser = Depends(require_perm("users.edit")), db: Session = Depends(get_db)):
    user = _panel_user(db, user_id)
    _guard_target(db, actor, user)
    close_sessions(user)
    audit(db, actor.id, "user.sessions_closed", "user", str(user.id))
    db.commit()
    return {"ok": True}


@router.post("/users/{user_id}/unlock")
def admin_unlock(user_id: int, actor: AppUser = Depends(require_perm("users.edit")), db: Session = Depends(get_db)):
    user = _panel_user(db, user_id)
    _guard_target(db, actor, user)
    user.locked_until, user.failed_logins = None, 0
    from app.account import clear_locks
    clear_locks(user)
    audit(db, actor.id, "user.unlocked", "user", str(user.id))
    db.commit()
    return {"ok": True}


# ------------------------------------------------------------------ password requests
@router.get("/requests")
def list_requests(status_filter: str = "pending", _: AppUser = Depends(require_perm("requests.view")), db: Session = Depends(get_db)):
    query = db.query(PasswordResetRequest, AppUser).join(AppUser, AppUser.id == PasswordResetRequest.app_user_id)
    if status_filter != "all":
        query = query.filter(PasswordResetRequest.status == status_filter)
    rows = query.order_by(PasswordResetRequest.requested_at.desc()).limit(200).all()
    names = {u.id: u.full_name for u in db.query(AppUser).filter(AppUser.role.in_([Role.ADMIN, Role.SUPERVISOR])).all()}
    return [{"id": r.id, "user_id": u.id, "username": u.username, "full_name": u.full_name, "email": u.email,
             "is_admin": u.role == Role.ADMIN, "status": r.status, "requested_at": _iso(r.requested_at), "ip": r.request_ip,
             "note": r.note, "resolved_by": names.get(r.resolved_by), "resolved_at": _iso(r.resolved_at)} for r, u in rows]


def _pending_request(db: Session, request_id: int) -> tuple[PasswordResetRequest, AppUser]:
    request = db.get(PasswordResetRequest, request_id)
    if not request or request.status != "pending":
        raise HTTPException(404, "La solicitud no existe o ya fue atendida.")
    user = db.get(AppUser, request.app_user_id)
    if not user:
        raise HTTPException(404, "Usuario no encontrado.")
    return request, user


@router.post("/requests/{request_id}/approve", dependencies=[Depends(require_confirmation)])
def approve_request(request_id: int, actor: AppUser = Depends(require_perm("requests.approve")), db: Session = Depends(get_db)):
    request, user = _pending_request(db, request_id)
    _guard_target(db, actor, user)
    if user.id == actor.id:
        raise HTTPException(409, "Otra persona debe aprobar tu propia solicitud.")
    temporary = new_temporary_password()
    set_password(user, temporary, temporary=True)
    request.status, request.resolved_by, request.resolved_at = "approved", actor.id, datetime.now(timezone.utc)
    audit(db, actor.id, "reset.request_approved", "user", str(user.id), f"Solicitud {request.id} · contraseña temporal entregada")
    db.commit()
    return {"temporary_password": temporary, "username": user.username}


@router.post("/requests/{request_id}/reject")
def reject_request(request_id: int, actor: AppUser = Depends(require_perm("requests.approve")), db: Session = Depends(get_db)):
    request, user = _pending_request(db, request_id)
    _guard_target(db, actor, user)
    request.status, request.resolved_by, request.resolved_at = "rejected", actor.id, datetime.now(timezone.utc)
    audit(db, actor.id, "reset.request_rejected", "user", str(user.id), f"Solicitud {request.id}")
    db.commit()
    return {"ok": True}


# ------------------------------------------------------------------ security log
CATEGORIES: dict[str, tuple[str, ...]] = {
    "login": ("auth.",),
    "account": ("account.",),
    "reset": ("reset.", "manager.reset"),
    "users": ("user.", "supervisor.", "setup.admin"),
    "roles": ("role.",),
}
ACTION_LABELS = {
    "auth.login": "Inicio de sesión", "auth.login_failed": "Inicio de sesión fallido", "auth.password_ok": "Contraseña correcta (falta código)",
    "auth.2fa_failed": "Código de dos pasos incorrecto", "auth.locked": "Cuenta bloqueada", "auth.logout": "Cierre de sesión",
    "account.profile_updated": "Perfil actualizado", "account.username_changed": "Nombre de usuario cambiado", "account.password_changed": "Contraseña cambiada",
    "account.password_check_failed": "Contraseña actual incorrecta", "account.2fa_setup_started": "Inicio de configuración de dos pasos",
    "account.2fa_enabled": "Dos pasos activado", "account.2fa_enable_failed": "Código de activación incorrecto",
    "account.2fa_disabled": "Dos pasos desactivado", "account.recovery_code_used": "Código de recuperación usado",
    "account.recovery_codes_regenerated": "Códigos de recuperación regenerados",
    "reset.password_by_2fa": "Contraseña restablecida con dos pasos", "reset.2fa_failed": "Restablecimiento con dos pasos fallido",
    "reset.email_sent": "Enlace de restablecimiento enviado", "reset.email_failed": "Falló el envío del enlace",
    "reset.email_unavailable": "Restablecimiento por correo no disponible", "reset.email_link_invalid": "Enlace caducado o usado",
    "reset.password_by_email": "Contraseña restablecida por correo", "reset.requested": "Solicitud al administrador",
    "reset.request_unknown": "Solicitud para usuario inexistente", "reset.request_approved": "Solicitud aprobada",
    "reset.request_rejected": "Solicitud rechazada", "reset.password_by_admin": "Contraseña restablecida por administrador",
    "reset.2fa_by_admin": "Dos pasos restablecido por administrador",
    "manager.reset_password": "Contraseña restablecida en el servidor", "manager.reset_2fa": "Dos pasos restablecido en el servidor",
    "user.created": "Usuario creado", "user.updated": "Usuario modificado", "user.role_changed": "Cambio de rol",
    "user.active_changed": "Activación cambiada", "user.sessions_closed": "Sesiones cerradas", "user.unlocked": "Cuenta desbloqueada",
    "role.created": "Rol creado", "role.updated": "Rol modificado", "role.duplicated": "Rol duplicado", "role.deleted": "Rol eliminado",
    "supervisor.created": "Supervisor creado", "supervisor.updated": "Supervisor modificado", "setup.admin_created": "Administrador inicial creado",
}
FAILURES = {"auth.login_failed", "auth.2fa_failed", "auth.locked", "account.password_check_failed", "account.2fa_enable_failed",
            "reset.2fa_failed", "reset.email_failed", "reset.email_link_invalid", "reset.request_unknown"}


def _security_query(db: Session, category: str, q: str, start: str | None, end: str | None, outcome: str):
    prefixes = CATEGORIES.get(category) or tuple(p for group in CATEGORIES.values() for p in group)
    query = db.query(AuditLog).filter(or_(*[AuditLog.action.startswith(p) for p in prefixes]))
    tz = ZoneInfo(settings.app_timezone)
    try:
        if start:
            query = query.filter(AuditLog.created_at >= datetime.fromisoformat(start).replace(tzinfo=tz).astimezone(timezone.utc))
        if end:
            query = query.filter(AuditLog.created_at < (datetime.fromisoformat(end).replace(tzinfo=tz) + timedelta(days=1)).astimezone(timezone.utc))
    except ValueError:
        raise HTTPException(422, "Las fechas deben tener el formato AAAA-MM-DD.")
    if outcome == "failed":
        query = query.filter(AuditLog.action.in_(FAILURES))
    elif outcome == "ok":
        query = query.filter(AuditLog.action.notin_(FAILURES))
    q = (q or "").strip().lower()
    users = {u.id: u for u in db.query(AppUser).filter(AppUser.role.in_([Role.ADMIN, Role.SUPERVISOR])).all()}
    if q:
        ids = [str(uid) for uid, u in users.items() if q in u.username.lower() or q in (u.full_name or "").lower()]
        conditions = [func.lower(AuditLog.details).contains(q), AuditLog.ip.contains(q)]
        if ids:
            conditions += [AuditLog.entity_id.in_(ids), AuditLog.actor_id.in_([int(i) for i in ids])]
        query = query.filter(or_(*conditions))
    return query.order_by(AuditLog.created_at.desc(), AuditLog.id.desc()), users


PERMISSION_LABELS = {f"{m}.{a}": f"{label} ({al.lower()})" for m, label, actions in perms.MODULES for a, al in actions}


def _plain(value) -> str:
    if isinstance(value, list):
        return ", ".join(PERMISSION_LABELS.get(str(v), str(v)) for v in value) or "ninguno"
    if value is None or value == "":
        return "—"
    if isinstance(value, bool):
        return "sí" if value else "no"
    return str(value)


def humanize_details(details: str | None) -> str:
    """Audit details are stored as JSON for roles and users; show them as readable text."""
    if not details or not details.lstrip().startswith("{"):
        return details or ""
    try:
        data = json.loads(details)
    except ValueError:
        return details
    parts = []
    for key, value in data.items():
        label = key.replace("_", " ")
        if isinstance(value, dict) and set(value) == {"antes", "después"}:
            parts.append(f"{label}: {_plain(value['antes'])} → {_plain(value['después'])}")
        elif isinstance(value, dict):
            parts.append(f"{label}: " + "; ".join(f"{k.replace('_', ' ')} {_plain(v)}" for k, v in value.items()))
        else:
            parts.append(f"{label}: {_plain(value)}")
    return " · ".join(parts)


def _log_row(row: AuditLog, users: dict[int, AppUser], roles: dict[str, str] | None = None) -> dict:
    target = None
    if row.entity == "user" and row.entity_id and row.entity_id.isdigit():
        target = users.get(int(row.entity_id))
    actor = users.get(row.actor_id) if row.actor_id else None
    return {"id": row.id, "at": _iso(row.created_at), "action": row.action, "label": ACTION_LABELS.get(row.action, row.action),
            "failed": row.action in FAILURES, "actor": actor.username if actor else ("Servidor" if row.action.startswith("manager.") else None),
            "target": target.username if target else ((roles or {}).get(row.entity_id, f"Rol {row.entity_id}") if row.entity == "role" else None),
            "entity": row.entity, "ip": row.ip, "details": humanize_details(row.details)}


@log_router.get("")
def security_log(category: str = "all", q: str = "", start: str | None = None, end: str | None = None, outcome: str = "all",
                 limit: int = 300, _: AppUser = Depends(require_perm("audit.view")), db: Session = Depends(get_db)):
    query, users = _security_query(db, category, q, start, end, outcome)
    roles = {str(r.id): r.name for r in db.query(AccessRole).all()}
    return [_log_row(r, users, roles) for r in query.limit(max(1, min(limit, 2000))).all()]


@log_router.get("/export.csv")
def security_log_csv(category: str = "all", q: str = "", start: str | None = None, end: str | None = None, outcome: str = "all",
                     actor: AppUser = Depends(require_perm("audit.export")), db: Session = Depends(get_db)):
    query, users = _security_query(db, category, q, start, end, outcome)
    roles = {str(r.id): r.name for r in db.query(AccessRole).all()}
    tz = ZoneInfo(settings.app_timezone)
    buffer = io.StringIO()
    buffer.write("﻿")
    writer = csv.writer(buffer)
    writer.writerow(["Fecha y hora", "Evento", "Resultado", "Realizado por", "Cuenta afectada", "IP", "Detalle"])
    for row in query.limit(20000).all():
        item = _log_row(row, users, roles)
        when = row.created_at if row.created_at.tzinfo else row.created_at.replace(tzinfo=timezone.utc)
        writer.writerow([when.astimezone(tz).strftime("%Y-%m-%d %H:%M:%S"), item["label"], "Fallido" if item["failed"] else "Correcto",
                         item["actor"] or "", item["target"] or "", item["ip"] or "", item["details"] or ""])
    audit(db, actor.id, "audit.exported", "audit", None, f"Categoría: {category}")
    db.commit()
    return StreamingResponse(iter([buffer.getvalue()]), media_type="text/csv; charset=utf-8",
                             headers={"Content-Disposition": 'attachment; filename="bitacora-seguridad.csv"'})

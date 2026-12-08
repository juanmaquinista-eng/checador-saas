"""Roles and permissions of the web panel (0.7.0).

Every panel endpoint declares the permission it needs (``require_perm``). A
permission is ``<module>.<action>``; a role is a named set of permissions plus
a data scope:

* ``all``      – the user sees every employee.
* ``assigned`` – only the departments / user groups assigned to that user
  (``SupervisorScope``), exactly like supervisors in 0.5.

The built-in «Administrador» role has every permission and cannot be edited or
deleted. Administrators are still ``Role.ADMIN`` accounts; every other panel
user is ``Role.SUPERVISOR`` with an ``access_role_id`` (built-in or custom).
"""
from __future__ import annotations

import re
import unicodedata

from fastapi import Depends, HTTPException
from sqlalchemy.orm import Session

from app.models import AccessRole, AppUser, Role, Tenant
from app.tenancy import DEFAULT_TENANT_ID

# module -> (label, [(action, label), ...]). Order = order in the role editor.
MODULES: list[tuple[str, str, list[tuple[str, str]]]] = [
    ("dashboard", "Resumen", [("view", "Ver")]),
    ("employees", "Directorio y acceso móvil", [("view", "Ver"), ("create", "Crear cuentas móviles"),
                                                ("edit", "Editar acceso móvil"), ("sync", "Sincronizar con BioStar X")]),
    ("punches", "Checadas", [("view", "Ver"), ("edit", "Reenviar a BioStar X"), ("export", "Exportar"),
                             ("photo", "Ver foto de evidencia")]),
    ("reports", "Reportes", [("view", "Ver"), ("export", "Exportar"), ("sync", "Leer eventos de BioStar X"),
                              ("mail", "Enviar por correo")]),
    ("attendance", "Reglas de asistencia", [("edit", "Configurar reglas de retardo"),
                                            ("waive", "Quitar penalizaciones y comentar")]),
    ("anomalies", "Anomalías", [("view", "Ver"), ("approve", "Revisar y cerrar")]),
    ("geofences", "Geocercas", [("view", "Ver"), ("create", "Crear"), ("edit", "Editar"), ("delete", "Eliminar")]),
    ("users", "Usuarios del panel", [("view", "Ver"), ("create", "Crear"), ("edit", "Editar y restablecer"),
                                     ("delete", "Desactivar")]),
    ("roles", "Roles", [("view", "Ver"), ("create", "Crear"), ("edit", "Editar"), ("delete", "Eliminar")]),
    ("requests", "Solicitudes de contraseña", [("view", "Ver"), ("approve", "Aprobar o rechazar")]),
    ("audit", "Bitácora de seguridad", [("view", "Ver"), ("export", "Exportar")]),
    ("privacy", "Privacidad (ARCO)", [("view", "Ver"), ("edit", "Editar aviso"), ("export", "Exportar datos")]),
    ("integration", "Integración BioStar X", [("view", "Ver"), ("edit", "Configurar")]),
    ("system", "Sistema y servicios", [("view", "Ver"), ("edit", "Administrar")]),
    ("license", "Licencia", [("view", "Ver"), ("edit", "Instalar")]),
]
ALL_PERMISSIONS: list[str] = [f"{m}.{a}" for m, _, actions in MODULES for a, _ in actions]
PERMISSION_SET = frozenset(ALL_PERMISSIONS)

ADMIN_KEY = "admin"
BUILTIN_ROLES: list[dict] = [
    {"key": ADMIN_KEY, "name": "Administrador", "scope_mode": "all", "require_2fa": True,
     "description": "Acceso total a la plataforma. No se puede editar ni eliminar.", "permissions": ALL_PERMISSIONS},
    {"key": "supervisor", "name": "Supervisor", "scope_mode": "assigned", "require_2fa": False,
     "description": "Consulta y administra solo al personal de sus departamentos o grupos.",
     "permissions": ["dashboard.view", "employees.view", "employees.edit", "punches.view", "reports.view",
                     "reports.export", "anomalies.view", "anomalies.approve", "geofences.view"]},
    {"key": "rh", "name": "Recursos Humanos", "scope_mode": "all", "require_2fa": False,
     "description": "Directorio, cuentas móviles, checadas, reportes, anomalías y privacidad de todo el personal.",
     "permissions": ["dashboard.view", "employees.view", "employees.create", "employees.edit", "employees.sync",
                     "punches.view", "punches.export", "punches.photo", "reports.view", "reports.export", "reports.sync", "reports.mail",
                     "anomalies.view", "anomalies.approve", "geofences.view", "privacy.view", "privacy.export"]},
    {"key": "auditor", "name": "Consulta / Auditor", "scope_mode": "all", "require_2fa": False,
     "description": "Solo lectura de toda la información y de la bitácora de seguridad.",
     "permissions": ["dashboard.view", "employees.view", "punches.view", "reports.view", "anomalies.view",
                     "geofences.view", "audit.view", "privacy.view"]},
]


def clean_permissions(values) -> list[str]:
    return [p for p in ALL_PERMISSIONS if p in set(values or [])]


def slug(text: str) -> str:
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "-", text).strip("-")[:50] or "rol"


def ensure_builtin_roles(db: Session) -> None:
    """Create the built-in roles and give every panel user a role (upgrade from 0.6)."""
    by_key = {r.key: r for r in db.query(AccessRole).all()}
    for spec in BUILTIN_ROLES:
        role = by_key.get(spec["key"])
        if role is None:
            if db.query(AccessRole).filter(AccessRole.name == spec["name"]).first():
                continue  # a custom role already uses the name; keep the user's role
            role = AccessRole(key=spec["key"], name=spec["name"], description=spec["description"],
                              permissions=list(spec["permissions"]), scope_mode=spec["scope_mode"],
                              require_2fa=spec["require_2fa"], builtin=True)
            db.add(role)
            by_key[spec["key"]] = role
        elif spec["key"] == ADMIN_KEY:
            role.permissions, role.scope_mode, role.require_2fa, role.builtin = list(ALL_PERMISSIONS), "all", True, True
    db.flush()
    admin_role, supervisor_role = by_key.get(ADMIN_KEY), by_key.get("supervisor")
    for user in db.query(AppUser).filter(AppUser.role.in_([Role.ADMIN, Role.SUPERVISOR]), AppUser.access_role_id.is_(None)).all():
        role = admin_role if user.role == Role.ADMIN else supervisor_role
        if role is not None:
            user.access_role_id = role.id
    db.commit()


def role_of(db: Session, user: AppUser) -> AccessRole | None:
    if user.role == Role.EMPLOYEE:
        return None
    role = db.get(AccessRole, user.access_role_id) if user.access_role_id else None
    if user.role == Role.ADMIN:
        return db.query(AccessRole).filter(AccessRole.key == ADMIN_KEY).first() or role
    if role is None:  # account created before roles existed (0.6) or by the legacy supervisors API
        role = db.query(AccessRole).filter(AccessRole.key == "supervisor").first()
    return role


def is_admin(user: AppUser) -> bool:
    return user.role == Role.ADMIN


# 1.0.0 (SaaS): the license and the BioStar X connection are the platform's (the principal company's); a company only
# sees BioStar X when the platform switched it on for it.
PLATFORM_PERMISSIONS = {"license.view", "license.edit", "integration.edit"}
BIOSTAR_PERMISSIONS = {"integration.view", "employees.sync"}


def permissions_of(db: Session, user: AppUser) -> set[str]:
    if user.role == Role.ADMIN:
        granted = set(ALL_PERMISSIONS)
    else:
        role = role_of(db, user)
        granted = set(role.permissions or []) & PERMISSION_SET if role else set()
    if user.tenant_id != DEFAULT_TENANT_ID:
        company = db.get(Tenant, user.tenant_id)
        granted -= PLATFORM_PERMISSIONS | (set() if company and company.biostar_enabled else BIOSTAR_PERMISSIONS)
    return granted


def has_perm(db: Session, user: AppUser, permission: str) -> bool:
    return permission in permissions_of(db, user)


def scope_mode(db: Session, user: AppUser) -> str:
    if user.role == Role.ADMIN:
        return "all"
    role = role_of(db, user)
    return role.scope_mode if role else "assigned"


def requires_2fa(db: Session, user: AppUser) -> bool:
    if user.role == Role.ADMIN:
        return True
    role = role_of(db, user)
    return bool(role and role.require_2fa)


def require_perm(*needed: str, any_of: bool = False):
    """Dependency: the panel user must hold the permission(s)."""
    from app.db import get_db
    from app.security import get_current_user
    for permission in needed:
        if permission not in PERMISSION_SET:
            raise ValueError(f"Permiso desconocido: {permission}")

    def dependency(user: AppUser = Depends(get_current_user), db: Session = Depends(get_db)) -> AppUser:
        if user.role == Role.EMPLOYEE:
            raise HTTPException(403, "Esta función es solo para el personal del panel.")
        granted = permissions_of(db, user)
        ok = any(p in granted for p in needed) if any_of else all(p in granted for p in needed)
        if not ok:
            raise HTTPException(403, "Tu rol no tiene permiso para esta función.")
        return user

    dependency.__name__ = "require_" + "_".join(p.replace(".", "_") for p in needed)
    return dependency


def catalog() -> list[dict]:
    return [{"key": m, "label": label, "actions": [{"key": a, "label": al, "permission": f"{m}.{a}"} for a, al in actions]}
            for m, label, actions in MODULES]

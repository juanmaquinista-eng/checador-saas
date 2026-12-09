"""First-run web wizard and company branding.

The very first step (creating the administrator) is only accepted from the
server itself (https://localhost:<port>/setup) and only while no administrator
exists. Requests that came through Cloudflare or any proxy are refused.
"""
from __future__ import annotations

import re
import socket
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, RedirectResponse
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func
from sqlalchemy.orm import Session

from app import licensing, settings_store
from app.config import data_path, settings
from app.db import get_db
from app.models import AppUser, AuditLog, Role
from app.security import create_access_token, hash_password, require_admin, validate_admin_password

router = APIRouter()
STATIC_DIR = Path(__file__).parent / "static"
COMPLETED_KEY = "setup:completed"
BRANDING_KEY = "branding"
LOGO_TYPES = {b"\x89PNG\r\n\x1a\n": ("png", "image/png"), b"\xff\xd8\xff": ("jpg", "image/jpeg")}
DEFAULT_BRANDING = {"company_name": "", "tagline": "Control de asistencia móvil", "primary_color": "#2e6be6", "has_logo": False}
PROXY_HEADERS = ("cf-connecting-ip", "cf-ray", "cf-visitor", "x-forwarded-for", "x-forwarded-host", "forwarded", "x-real-ip")


def is_local_request(request: Request) -> bool:
    host = request.client.host if request.client else ""
    if host not in ("127.0.0.1", "::1", "localhost", "testclient"):
        return False
    return not any(h in request.headers for h in PROXY_HEADERS)


def admin_exists(db: Session) -> bool:
    return db.query(AppUser.id).filter(AppUser.role == Role.ADMIN).first() is not None


def setup_completed(db: Session) -> bool:
    return bool(settings_store.get_value(db, COMPLETED_KEY, False)) and admin_exists(db)


def mark_legacy_installations(db: Session) -> None:
    """Installations upgraded from 0.5.x already have an administrator: skip the wizard."""
    if admin_exists(db) and settings_store.get_value(db, COMPLETED_KEY) is None:
        settings_store.set_value(db, COMPLETED_KEY, True)


def server_addresses() -> list[str]:
    from app.tls import local_ipv4
    hosts = ["localhost"]
    try:
        hosts.append(socket.gethostname())
    except OSError:
        pass
    hosts += sorted(local_ipv4())
    port = "" if settings.https_port == 443 else f":{settings.https_port}"
    return [f"https://{h}{port}" for h in hosts]


@router.get("/setup", include_in_schema=False)
def setup_page(db: Session = Depends(get_db)):
    if setup_completed(db):
        return RedirectResponse("/", status_code=303)
    return FileResponse(STATIC_DIR / "setup.html")


@router.get("/api/setup/status")
def setup_status(request: Request, db: Session = Depends(get_db)):
    from app.netpolicy import _public_client
    base = {"admin_exists": admin_exists(db), "completed": setup_completed(db), "local_request": is_local_request(request),
            "https_port": settings.https_port}
    if _public_client(request):
        return base  # 0.9.1: no installation ID, host names or internal addresses for the internet
    return {
        **base,
        "version": licensing.APP_VERSION,
        "installation_id": licensing.installation_id(),
        "addresses": server_addresses(),
        "https_port": settings.https_port,
    }


class SetupAdminIn(BaseModel):
    username: str = Field(min_length=3, max_length=80)
    full_name: str = Field(min_length=3, max_length=160)
    password: str = Field(min_length=8, max_length=128)

    @field_validator("username")
    @classmethod
    def check_username(cls, value: str) -> str:
        value = value.strip()
        if not re.fullmatch(r"[A-Za-z0-9_.-]{3,80}", value):
            raise ValueError("El usuario solo admite letras, números, punto, guion y guion bajo.")
        return value


@router.post("/api/setup/admin", status_code=201)
def setup_admin(payload: SetupAdminIn, request: Request, db: Session = Depends(get_db)):
    if admin_exists(db):
        raise HTTPException(409, "El administrador ya fue creado. Inicia sesión para continuar.")
    if not is_local_request(request):
        raise HTTPException(403, "Por seguridad, el administrador inicial solo se crea desde el propio servidor: abre https://localhost en ese equipo.")
    from app.credential_policy import ensure_username
    from app.security import ensure_new_password
    ensure_username(payload.username)
    ensure_new_password(payload.password, payload.username, payload.full_name)
    if db.query(AppUser).filter(func.lower(AppUser.username) == payload.username.lower()).first():
        raise HTTPException(409, "Ese nombre de usuario ya existe.")
    admin = AppUser(username=payload.username, full_name=payload.full_name.strip(), password_hash=hash_password(payload.password),
                    role=Role.ADMIN, active=True)
    db.add(admin)
    db.flush()
    db.add(AuditLog(actor_id=admin.id, action="setup.admin_created", entity="user", entity_id=str(admin.id),
                    details="Administrador creado desde el asistente de instalación."))
    db.commit()
    settings_store.set_value(db, COMPLETED_KEY, False)
    from app.account import issue_session
    # 0.7.1: the session can only set up two-step verification until it is active (next wizard step).
    return issue_session(db, admin)


class CredentialCheckIn(BaseModel):
    username: str = Field(default="", max_length=80)
    full_name: str = Field(default="", max_length=160)
    password: str = Field(default="", max_length=128)


@router.post("/api/setup/check-credentials")
def check_credentials(payload: CredentialCheckIn, request: Request, db: Session = Depends(get_db)):
    """Live feedback for the wizard form. Local requests only, before the administrator exists."""
    if admin_exists(db) or not is_local_request(request):
        raise HTTPException(403, "No disponible.")
    from app.credential_policy import password_problems, username_problems
    return {"username": username_problems(payload.username) if payload.username else [],
            "password": password_problems(payload.password, payload.username, payload.full_name) if payload.password else []}


# ------------------------------------------------------------------ restore on a new server (0.7.2)
MAX_RESTORE_BYTES = 4 * 1024 ** 3


@router.post("/api/setup/restore")
async def setup_restore(request: Request, file: UploadFile = File(...), password: str = Form(..., max_length=200),
                        db: Session = Depends(get_db)):
    """«¿Vienes de otro servidor?»: restore a complete backup instead of creating a new administrator.

    Only on the server itself and only while the installation is empty. The file is decrypted and verified first
    (wrong password or a damaged file is reported here); then the service restarts with the restored data.
    """
    from app import full_backup, winsvc
    from app.config import INSTALL_DIR, INSTALLED
    if admin_exists(db):
        raise HTTPException(409, "Esta instalación ya tiene datos. Para restaurar sobre ella usa el Administrador de servicios.")
    if not is_local_request(request):
        raise HTTPException(403, "Por seguridad, la restauración solo se hace desde el propio servidor.")
    target = full_backup.upload_target()
    size = 0
    try:
        with target.open("wb") as sink:
            while chunk := await file.read(1024 * 1024):
                size += len(chunk)
                if size > MAX_RESTORE_BYTES:
                    raise HTTPException(413, "El archivo es demasiado grande.")
                sink.write(chunk)
        try:
            manifest = await run_in_threadpool(full_backup.stage_restore, target, password)
        except full_backup.FullBackupError as exc:
            raise HTTPException(422, str(exc))
    finally:
        target.unlink(missing_ok=True)
    summary = {"created_at": manifest.get("created_at"), "app_version": manifest.get("app_version"), "host": manifest.get("host"),
               "database": manifest["database"]["kind"], "files": len(manifest.get("files", []))}
    if winsvc.IS_WINDOWS and INSTALLED:
        data_path("restore/last.json").unlink(missing_ok=True)
        script = INSTALL_DIR / "app" / "scripts" / "restore_backup.py"
        import sys
        winsvc.spawn_detached([sys.executable, "-E", "-s", str(script), "--full"], cwd=str(INSTALL_DIR / "app"))
        return {"started": True, "backup": summary,
                "message": "Respaldo verificado. CANE-IT se reiniciará con los datos restaurados en menos de un minuto."}
    return {"started": False, "staged": True, "backup": summary,
            "message": "Respaldo verificado. Detén el servicio y ejecuta scripts/restore_backup.py --full para aplicarlo."}


@router.get("/api/setup/restore/status")
def setup_restore_status(request: Request):
    import json
    if not is_local_request(request):
        raise HTTPException(403, "No disponible.")
    try:
        return json.loads(data_path("restore/last.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"ok": None}


@router.post("/api/setup/complete")
def setup_complete(admin: AppUser = Depends(require_admin), db: Session = Depends(get_db)):
    if not settings.backup_password:
        # 0.9.1: the «Respaldos» step is mandatory (encrypted daily backup with the keys and certificate).
        raise HTTPException(409, "Falta el paso «Respaldos»: define la contraseña de los respaldos completos.")
    settings_store.set_value(db, COMPLETED_KEY, True)
    db.add(AuditLog(actor_id=admin.id, action="setup.completed", entity="system", entity_id="setup", details="Asistente terminado."))
    db.commit()
    return {"completed": True}


# ------------------------------------------------------------------ branding
def _brand_company(db: Session | None = None) -> int:
    """Whose brand: the company of this session or request; the platform's before anyone signs in."""
    from app.config import current_tenant
    from app.tenancy import DEFAULT_TENANT_ID, tenant_of
    return (tenant_of(db) if db is not None else None) or current_tenant.get() or DEFAULT_TENANT_ID


def _brand_key(company: int) -> str:
    return BRANDING_KEY if company == 1 else f"t{company}:{BRANDING_KEY}"


def _logo_path(company: int, ext: str) -> Path:
    return data_path(f"branding/logo.{ext}" if company == 1 else f"branding/t{company}/logo.{ext}")


def branding(db: Session, company: int | None = None) -> dict:
    company = company or _brand_company(db)
    data = {**DEFAULT_BRANDING, **(settings_store.get_value(db, _brand_key(company), {}) or {})}
    if company != 1 and not data["company_name"]:
        from app.models import Tenant
        data["company_name"] = getattr(db.get(Tenant, company), "name", "")
    data["has_logo"] = _logo_file(company) is not None
    data["logo_url"] = "/branding/logo" if company == 1 else f"/branding/logo?company={company}"
    return data


def _logo_file(company: int = 1) -> Path | None:
    for ext in ("png", "jpg"):
        path = _logo_path(company, ext)
        if path.exists():
            return path
    return None


def logo_kind(content: bytes) -> tuple[str, str]:
    kind = next((v for magic, v in LOGO_TYPES.items() if content.startswith(magic)), None)
    if not kind:
        raise HTTPException(415, "Sube el logotipo en PNG o JPG.")
    if len(content) > 1024 * 1024:
        raise HTTPException(413, "El logotipo no debe pesar más de 1 MB.")
    return kind


def save_logo(company: int, content: bytes) -> None:
    kind = logo_kind(content)
    for old in ("png", "jpg"):
        _logo_path(company, old).unlink(missing_ok=True)
    target = _logo_path(company, kind[0])
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(content)


class BrandingIn(BaseModel):
    company_name: str = Field(default="", max_length=120)
    tagline: str = Field(default="Control de asistencia móvil", max_length=120)
    primary_color: str = Field(default="#2e6be6")

    @field_validator("primary_color")
    @classmethod
    def check_color(cls, value: str) -> str:
        if not re.fullmatch(r"#[0-9a-fA-F]{6}", value):
            raise ValueError("El color debe tener el formato #RRGGBB.")
        return value.lower()


@router.get("/api/branding")
def get_branding(db: Session = Depends(get_db)):
    return branding(db)


@router.put("/api/admin/branding")
def put_branding(payload: BrandingIn, admin: AppUser = Depends(require_admin), db: Session = Depends(get_db)):
    settings_store.set_value(db, _brand_key(admin.tenant_id), payload.model_dump())
    db.add(AuditLog(actor_id=admin.id, action="branding.updated", entity="system", entity_id="branding", details=payload.company_name))
    db.commit()
    return branding(db, admin.tenant_id)


@router.post("/api/admin/branding/logo")
async def upload_logo(file: UploadFile = File(...), admin: AppUser = Depends(require_admin), db: Session = Depends(get_db)):
    content = await file.read(1024 * 1024 + 1)
    save_logo(admin.tenant_id, content)
    db.add(AuditLog(actor_id=admin.id, action="branding.logo", entity="system", entity_id="branding", details=f"{len(content)} bytes"))
    db.commit()
    return branding(db, admin.tenant_id)


@router.delete("/api/admin/branding/logo")
def delete_logo(admin: AppUser = Depends(require_admin), db: Session = Depends(get_db)):
    for old in ("png", "jpg"):
        _logo_path(admin.tenant_id, old).unlink(missing_ok=True)
    return branding(db, admin.tenant_id)


@router.get("/branding/logo", include_in_schema=False)
def logo(company: int = 1):
    path = _logo_file(company)
    if not path:
        raise HTTPException(404, "Sin logotipo.")
    return FileResponse(path, media_type="image/png" if path.suffix == ".png" else "image/jpeg",
                        headers={"Cache-Control": "no-cache"})

"""Sign-in, two-step verification (TOTP) and password recovery for panel users (0.7.0).

* Two-step verification works with Google Authenticator, Microsoft Authenticator
  or any TOTP app (RFC 6238, 6 digits, 30 s). It is mandatory for administrators
  and for roles marked «exigir verificación en dos pasos».
* 10 single-use recovery codes per user, shown once and stored as HMAC hashes.
* Forgotten password:
    - with two-step verification: username + code (or recovery code) + new password;
    - by e-mail: single-use link valid ``password_reset_minutes`` (SMTP settings);
    - by request to an administrator (approved in «Usuarios y roles»);
    - on the server: «Administrador de servicios CANE-IT» (Windows administrator).
* Every password or two-step change closes all the account's sessions.
* Accounts are locked for ``login_lock_minutes`` after ``login_max_attempts`` failures.
Everything is written to the audit log with the client IP.
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import secrets
import socket
from datetime import datetime, timedelta, timezone
from io import BytesIO

import pyotp
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import func
from sqlalchemy.orm import Session

from app import permissions as perms
from app.config import settings
from app.db import get_db
from app.models import AppUser, PasswordResetRequest, PasswordResetToken, Role
from app.security import (ENROLL, FULL, MFA, PASSWORD, create_access_token, decode_token, get_current_user,
                          ensure_new_password, hash_password, validate_admin_password, verify_password)
from app.services import audit
from app.tenancy import ALL_TENANTS, DEFAULT_TENANT_ID, set_tenant

LOGGER = logging.getLogger("caneit.attendance.account")
router = APIRouter()
ISSUER = "CANE-IT Attendance Hub"
RECOVERY_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _aware(value: datetime | None) -> datetime | None:
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


# ------------------------------------------------------------------ helpers
PANEL_ROLES = (Role.ADMIN, Role.SUPERVISOR)


def find_user(db: Session, username: str) -> AppUser | None:
    """1.0.0 (SaaS): panel users sign in with their e-mail, unique across companies."""
    username = (username or "").strip().lower()
    if not username:
        return None
    if "@" in username:
        matches = db.query(AppUser).filter(func.lower(AppUser.email) == username, AppUser.role.in_(PANEL_ROLES)).limit(2).all()
        user = matches[0] if len(matches) == 1 else None
    else:
        # shortcut: a user name only identifies accounts of the principal company (pre-SaaS installations)
        user = db.query(AppUser).filter(func.lower(AppUser.username) == username,
                                        AppUser.tenant_id == DEFAULT_TENANT_ID).first()
    if user is not None:
        set_tenant(db, user.tenant_id)  # what this request writes next (audit, session) belongs to the user's company
    return user


def is_panel_user(user: AppUser | None) -> bool:
    return bool(user and user.role in (Role.ADMIN, Role.SUPERVISOR))


def requires_2fa(db: Session, user: AppUser) -> bool:
    if user.role == Role.ADMIN:
        return bool(settings.require_admin_2fa)
    return perms.requires_2fa(db, user)


def session_scope(db: Session, user: AppUser) -> str:
    if user.must_change_password:
        return PASSWORD
    if requires_2fa(db, user) and not user.totp_enabled:
        return ENROLL
    return FULL


def issue_session(db: Session, user: AppUser) -> dict:
    scope = session_scope(db, user)
    return {"access_token": create_access_token(user, scope), "expires_in": settings.access_token_minutes * 60,
            "session_scope": scope, "user": user_view(db, user, scope)}


def user_view(db: Session, user: AppUser, scope: str = FULL) -> dict:
    role = perms.role_of(db, user)
    return {
        "id": user.id, "username": user.username, "full_name": user.full_name, "role": user.role.value,
        "biostar_user_id": user.biostar_user_id, "active": user.active, "email": user.email,
        "access_role_id": role.id if role else None, "role_name": role.name if role else "Empleado",
        "permissions": sorted(perms.permissions_of(db, user)) if is_panel_user(user) else [],
        "scope_mode": perms.scope_mode(db, user) if is_panel_user(user) else "self",
        "totp_enabled": bool(user.totp_enabled), "requires_2fa": requires_2fa(db, user) if is_panel_user(user) else False,
        "must_change_password": bool(user.must_change_password), "session_scope": scope,
        "recovery_codes_left": len(user.recovery_codes or []),
        "weak_username": is_panel_user(user) and bool(_username_problems(user.username)),
        "last_login_at": _iso(user.last_login_at),
    }


def _username_problems(username: str) -> list[str]:
    from app.credential_policy import username_problems
    return username_problems(username)


def _iso(value: datetime | None) -> str | None:
    value = _aware(value)
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z") if value else None


# 0.9.1: failures lock the account only for the place they come from (account + IP), so somebody on the internet
# cannot keep the administrator locked out by typing wrong passwords. The whole account is locked only after many
# more failures (ACCOUNT_LOCK_FACTOR × the limit), typical of an attack from many addresses.
ACCOUNT_LOCK_FACTOR = 5
# shortcut: per server, so N servers allow N times more (the account lock in the DB holds); Redis past 2 servers
_PAIR_FAILURES: dict[tuple[int, str], list[float]] = {}
_PAIR_LOCKS: dict[tuple[int, str], float] = {}


def _caller_ip() -> str:
    from app.observability import CLIENT_IP
    return CLIENT_IP.get() or "local"


def _pair(user: AppUser) -> tuple[int, str]:
    return int(user.id or 0), _caller_ip()


def lock_remaining_minutes(user: AppUser) -> int:
    now = utcnow()
    candidates = []
    until = _aware(user.locked_until)
    if until and until > now:
        candidates.append((until - now).total_seconds())
    pair_until = _PAIR_LOCKS.get(_pair(user))
    if pair_until and pair_until > now.timestamp():
        candidates.append(pair_until - now.timestamp())
    if not candidates:
        return 0
    return max(1, int(max(candidates) // 60) + 1)


def ensure_not_locked(user: AppUser) -> None:
    minutes = lock_remaining_minutes(user)
    if minutes:
        raise HTTPException(423, f"La cuenta está bloqueada por intentos fallidos. Inténtalo de nuevo en {minutes} "
                                 "min o pide a un administrador que la desbloquee.")


def register_failure(db: Session, user: AppUser | None, action: str, username: str) -> None:
    audit(db, user.id if user else None, action, "user", str(user.id) if user else None, f"usuario: {username[:80]}")
    if user is not None:
        limit = max(1, settings.login_max_attempts)
        lock_seconds = max(1, settings.login_lock_minutes) * 60
        now = utcnow().timestamp()
        key = _pair(user)
        window = [t for t in _PAIR_FAILURES.get(key, []) if now - t < lock_seconds] + [now]
        _PAIR_FAILURES[key] = window
        if len(window) >= limit:
            _PAIR_LOCKS[key] = now + lock_seconds
            _PAIR_FAILURES[key] = []
            audit(db, None, "auth.locked_ip", "user", str(user.id),
                  f"Bloqueada {settings.login_lock_minutes} min desde {key[1]} tras {limit} intentos fallidos.")
        user.failed_logins = int(user.failed_logins or 0) + 1
        if user.failed_logins >= limit * ACCOUNT_LOCK_FACTOR:
            user.locked_until = utcnow() + timedelta(minutes=max(1, settings.login_lock_minutes))
            user.failed_logins = 0
            audit(db, None, "auth.locked", "user", str(user.id),
                  f"Bloqueada {settings.login_lock_minutes} min tras {limit * ACCOUNT_LOCK_FACTOR} intentos fallidos "
                  "desde varias direcciones.")
        if len(_PAIR_FAILURES) > 20000:
            for stale in [k for k, w in _PAIR_FAILURES.items() if not w or now - w[-1] > lock_seconds]:
                _PAIR_FAILURES.pop(stale, None)
            for stale in [k for k, t in _PAIR_LOCKS.items() if t < now]:
                _PAIR_LOCKS.pop(stale, None)
    db.commit()


def clear_locks(user: AppUser) -> None:
    """An administrator's «Desbloquear» clears the per-address locks too."""
    for store in (_PAIR_FAILURES, _PAIR_LOCKS):
        for key in [k for k in store if k[0] == user.id]:
            store.pop(key, None)


def register_success(user: AppUser) -> None:
    user.failed_logins = 0
    user.locked_until = None
    _PAIR_FAILURES.pop(_pair(user), None)


def close_sessions(user: AppUser, reason: str = "sessions_closed") -> int:
    """Ends every session of the account: panel / web tokens (token_version) and phone sessions.

    Phone sessions are revoked explicitly *and* carry the version they were opened with, so a
    session that slipped through (another process, a race) still fails on its next request or refresh.
    Returns how many phone sessions were revoked.
    """
    from sqlalchemy.orm import object_session
    from app.models import MobileSession
    user.token_version = int(user.token_version or 0) + 1
    db = object_session(user)
    if db is None or user.id is None:
        return 0
    now = utcnow()
    revoked = 0
    for session in db.query(MobileSession).filter(MobileSession.app_user_id == user.id, MobileSession.revoked_at.is_(None)).all():
        session.revoked_at, session.revoked_reason = now, reason[:80]
        revoked += 1
    return revoked


def new_temporary_password() -> str:
    """Readable temporary password that satisfies the password policy (random, so never in a list)."""
    from app.security import validate_new_password
    while True:
        body = "".join(secrets.choice("abcdefghjkmnpqrstuvwxyz23456789") for _ in range(10))
        candidate = f"Tm-{body[:5]}-{body[5:]}-{secrets.choice('ABCDEFGHJKLMNPQRSTUVWXYZ')}{secrets.randbelow(10)}!"
        if not validate_new_password(candidate):
            return candidate


def set_password(user: AppUser, password: str, *, temporary: bool) -> None:
    ensure_new_password(password, user.username, user.full_name)
    user.password_hash = hash_password(password)
    user.must_change_password = temporary
    register_success(user)
    close_sessions(user)


# ------------------------------------------------------------------ TOTP
def _encrypt(value: str) -> str:
    from app import settings_store
    return settings_store.encrypt(value)


def _decrypt(value: str | None) -> str | None:
    if not value:
        return None
    from app import settings_store
    try:
        return settings_store.decrypt(value)
    except Exception:  # noqa: BLE001 - a key change makes the secret unreadable
        LOGGER.warning("No se pudo descifrar el secreto de dos pasos de una cuenta.")
        return None


def verify_totp(user: AppUser, code: str, secret: str | None = None) -> bool:
    code = "".join(ch for ch in (code or "") if ch.isdigit())
    secret = secret or _decrypt(user.totp_secret)
    if len(code) != 6 or not secret:
        return False
    totp = pyotp.TOTP(secret)
    now = utcnow()
    for offset in (0, -1, 1):
        moment = now + timedelta(seconds=30 * offset)
        if hmac.compare_digest(totp.at(moment), code):
            step = int(moment.timestamp()) // 30
            return _claim_totp_step(user, step)
    return False


def _claim_totp_step(user: AppUser, step: int) -> bool:
    """Replay protection (0.7.2): each code is accepted once per account, even across restarts or processes.

    A conditional UPDATE is atomic in SQLite and PostgreSQL (the row lock makes a concurrent second request see
    the new value), so two requests with the same code can't both succeed.
    """
    from sqlalchemy import or_, update
    from sqlalchemy.orm import object_session
    from sqlalchemy.orm.attributes import set_committed_value
    db = object_session(user)
    if db is None or user.id is None:
        return False
    result = db.execute(update(AppUser).where(AppUser.id == user.id)
                        .where(or_(AppUser.totp_last_step.is_(None), AppUser.totp_last_step < step))
                        .values(totp_last_step=step).execution_options(synchronize_session=False))
    if result.rowcount != 1:
        return False
    set_committed_value(user, "totp_last_step", step)
    return True


def forget_totp_steps(db: Session | None = None) -> None:
    """Testing / support helper: clears the replay guard of every account."""
    from sqlalchemy import update
    from app.db import SessionLocal
    own = db is None
    db = db or SessionLocal()
    try:
        db.execute(update(AppUser).values(totp_last_step=None))
        db.commit()
    finally:
        if own:
            db.close()


def _recovery_hash(code: str) -> str:
    normalized = "".join(ch for ch in code.upper() if ch.isalnum())
    return hmac.new(settings.secret_key.encode(), f"recovery:{normalized}".encode(), hashlib.sha256).hexdigest()


def new_recovery_codes(user: AppUser) -> list[str]:
    codes = ["".join(secrets.choice(RECOVERY_ALPHABET) for _ in range(4)) + "-" +
             "".join(secrets.choice(RECOVERY_ALPHABET) for _ in range(4)) for _ in range(10)]
    user.recovery_codes = [_recovery_hash(c) for c in codes]
    return codes


def use_recovery_code(user: AppUser, code: str) -> bool:
    if not code or len("".join(ch for ch in code if ch.isalnum())) != 8:
        return False
    wanted = _recovery_hash(code)
    remaining = list(user.recovery_codes or [])
    for stored in remaining:
        if hmac.compare_digest(stored, wanted):
            remaining.remove(stored)
            user.recovery_codes = remaining
            return True
    return False


def verify_second_factor(user: AppUser, code: str) -> str | None:
    """Return 'totp' or 'recovery' when the code is valid."""
    if not user.totp_enabled:
        return None
    if verify_totp(user, code):
        return "totp"
    if use_recovery_code(user, code):
        return "recovery"
    return None


def qr_svg(uri: str) -> str:
    import qrcode
    import qrcode.image.svg
    image = qrcode.make(uri, image_factory=qrcode.image.svg.SvgPathImage, box_size=8, border=2)
    buffer = BytesIO()
    image.save(buffer)
    return buffer.getvalue().decode("utf-8")


# ------------------------------------------------------------------ sign-in
class LoginIn(BaseModel):
    username: str = Field(min_length=1, max_length=80)
    password: str = Field(min_length=1, max_length=128)


class MfaIn(BaseModel):
    mfa_token: str = Field(min_length=10, max_length=2000)
    code: str = Field(min_length=6, max_length=20)


def login(payload: LoginIn, db: Session) -> dict:
    user = find_user(db, payload.username)
    if user is not None:
        ensure_not_locked(user)
    if not verify_password(payload.password, user.password_hash if user else None) or not user.active:
        register_failure(db, user if user and user.active else None, "auth.login_failed", payload.username)
        raise HTTPException(status_code=401, detail="Usuario o contraseña incorrectos.")
    if user.totp_enabled:
        audit(db, user.id, "auth.password_ok", "user", str(user.id), "Contraseña correcta; falta el código de dos pasos.")
        db.commit()
        return {"mfa_required": True, "mfa_token": create_access_token(user, MFA, minutes=5)}
    return _finish_login(db, user, "password")


def _finish_login(db: Session, user: AppUser, method: str) -> dict:
    register_success(user)
    user.last_login_at = utcnow()
    result = issue_session(db, user)
    methods = {"password": "contraseña", "password+totp": "contraseña + app de verificación",
               "password+recovery": "contraseña + código de recuperación"}
    scopes = {"full": "completa", "enroll": "debe activar dos pasos", "password": "debe cambiar la contraseña temporal"}
    audit(db, user.id, "auth.login", "user", str(user.id),
          f"Método: {methods.get(method, method)} · sesión: {scopes.get(result['session_scope'], result['session_scope'])}")
    db.commit()
    return result


def login_mfa(payload: MfaIn, db: Session) -> dict:
    user, _ = decode_token(payload.mfa_token, db, expected_scope=MFA)
    ensure_not_locked(user)
    method = verify_second_factor(user, payload.code)
    if not method:
        register_failure(db, user, "auth.2fa_failed", user.username)
        raise HTTPException(401, "El código no es correcto o ya se utilizó.")
    if method == "recovery":
        audit(db, user.id, "account.recovery_code_used", "user", str(user.id), f"Quedan {len(user.recovery_codes or [])} códigos")
    return _finish_login(db, user, "password+" + method)


@router.get("/api/auth/me")
def whoami(request: Request, user: AppUser = Depends(get_current_user), db: Session = Depends(get_db)):
    return user_view(db, user, getattr(request.state, "token_scope", FULL))


@router.post("/api/auth/logout")
def logout(request: Request, user: AppUser = Depends(get_current_user), db: Session = Depends(get_db)):
    from app.security import revoke_token
    revoke_token(db, getattr(request.state, "token_payload", {}) or {})  # 0.9.1: this token stops working now
    audit(db, user.id, "auth.logout", "user", str(user.id))
    db.commit()
    return {"ok": True}


# ------------------------------------------------------------------ my account
class ProfileIn(BaseModel):
    full_name: str | None = Field(default=None, min_length=2, max_length=160)
    email: str | None = Field(default=None, max_length=200)


class PasswordChangeIn(BaseModel):
    current_password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=8, max_length=128)


class PasswordConfirmIn(BaseModel):
    current_password: str = Field(min_length=1, max_length=128)


class CodeIn(BaseModel):
    code: str = Field(min_length=6, max_length=20)


class CodeAndPasswordIn(BaseModel):
    current_password: str = Field(min_length=1, max_length=128)
    code: str = Field(min_length=6, max_length=20)


def ensure_email_free(db: Session, email: str | None, user_id: int | None = None) -> None:
    """A panel user's e-mail signs them in, so no two panel accounts share it, in any company."""
    if not email:
        return
    query = db.query(AppUser.id).filter(func.lower(AppUser.email) == email.lower(), AppUser.role.in_(PANEL_ROLES))
    if user_id is not None:
        query = query.filter(AppUser.id != user_id)
    if query.execution_options(**ALL_TENANTS).first():
        raise HTTPException(409, "Ese correo ya lo usa otra cuenta del panel.")


def clean_email(value: str | None) -> str | None:
    value = (value or "").strip()
    if not value:
        return None
    if len(value) > 200 or value.count("@") != 1 or "." not in value.split("@")[1] or " " in value:
        raise HTTPException(422, "El correo electrónico no es válido.")
    return value


def _panel_only(user: AppUser) -> None:
    if not is_panel_user(user):
        raise HTTPException(403, "Esta función es solo para el personal del panel.")


def _check_password(db: Session, user: AppUser, password: str) -> None:
    ensure_not_locked(user)
    if not verify_password(password, user.password_hash):
        register_failure(db, user, "account.password_check_failed", user.username)
        raise HTTPException(422, "La contraseña actual no es correcta.")


class ConfirmIn(BaseModel):
    current_password: str = Field(min_length=1, max_length=128)
    code: str | None = Field(default=None, max_length=20)


@router.post("/api/account/confirm")
def confirm_identity(payload: ConfirmIn, request: Request, user: AppUser = Depends(get_current_user), db: Session = Depends(get_db)):
    """0.9.1: password + two-step code again before updates, certificates, tunnel, backups, users and roles."""
    from app.security import CONFIRM_MINUTES, create_confirm_token
    _panel_only(user)
    _check_password(db, user, payload.current_password)
    if user.totp_enabled and not verify_second_factor(user, payload.code or ""):
        register_failure(db, user, "account.confirm_2fa_failed", user.username)
        raise HTTPException(422, "El código de la app no es correcto o ya se utilizó.")
    audit(db, user.id, "account.identity_confirmed", "user", str(user.id), f"Válida {CONFIRM_MINUTES} min")
    db.commit()
    return {"confirm_token": create_confirm_token(user), "expires_in": CONFIRM_MINUTES * 60, "needs_code": bool(user.totp_enabled)}


@router.get("/api/account")
def my_account(request: Request, user: AppUser = Depends(get_current_user), db: Session = Depends(get_db)):
    return user_view(db, user, getattr(request.state, "token_scope", FULL))


@router.put("/api/account/profile")
def update_profile(payload: ProfileIn, user: AppUser = Depends(get_current_user), db: Session = Depends(get_db)):
    _panel_only(user)
    before = (user.full_name, user.email)
    if payload.full_name is not None:
        user.full_name = payload.full_name.strip()
    if payload.email is not None:
        user.email = clean_email(payload.email)
        ensure_email_free(db, user.email, user.id)
    audit(db, user.id, "account.profile_updated", "user", str(user.id), f"antes={before}; después={(user.full_name, user.email)}")
    db.commit()
    return user_view(db, user)


@router.post("/api/account/password")
def change_password(payload: PasswordChangeIn, user: AppUser = Depends(get_current_user), db: Session = Depends(get_db)):
    _panel_only(user)
    _check_password(db, user, payload.current_password)
    if verify_password(payload.new_password, user.password_hash):
        raise HTTPException(422, "La contraseña nueva debe ser distinta de la actual.")
    set_password(user, payload.new_password, temporary=False)
    audit(db, user.id, "account.password_changed", "user", str(user.id), "Las demás sesiones se cerraron.")
    db.commit()
    return issue_session(db, user)


class UsernameChangeIn(BaseModel):
    new_username: str = Field(min_length=3, max_length=80, pattern=r"^[A-Za-z0-9_.-]+$")
    current_password: str = Field(min_length=1, max_length=128)


@router.post("/api/account/username")
def change_username(payload: UsernameChangeIn, user: AppUser = Depends(get_current_user), db: Session = Depends(get_db)):
    """0.7.1: lets accounts created as «admin» (or similar) move to a personal user name."""
    from app.credential_policy import ensure_username
    _panel_only(user)
    _check_password(db, user, payload.current_password)
    new = payload.new_username.strip()
    ensure_username(new)
    other = find_user(db, new)
    if other and other.id != user.id:
        raise HTTPException(409, "Ese nombre de usuario ya existe.")
    old = user.username
    user.username = new
    audit(db, user.id, "account.username_changed", "user", str(user.id), f"antes: {old} · después: {new}")
    db.commit()
    return user_view(db, user)


@router.post("/api/account/2fa/setup")
def setup_2fa(payload: PasswordConfirmIn, user: AppUser = Depends(get_current_user), db: Session = Depends(get_db)):
    _panel_only(user)
    _check_password(db, user, payload.current_password)
    if user.totp_enabled:
        raise HTTPException(409, "La verificación en dos pasos ya está activa. Desactívala primero para cambiar de teléfono.")
    secret = pyotp.random_base32()
    user.totp_secret = _encrypt(secret)
    uri = pyotp.TOTP(secret).provisioning_uri(name=f"{user.username}@{socket.gethostname()}"[:80], issuer_name=ISSUER)
    audit(db, user.id, "account.2fa_setup_started", "user", str(user.id))
    db.commit()
    return {"secret": secret, "otpauth_uri": uri, "qr_svg": qr_svg(uri), "issuer": ISSUER, "account": user.username}


@router.post("/api/account/2fa/enable")
def enable_2fa(payload: CodeIn, user: AppUser = Depends(get_current_user), db: Session = Depends(get_db)):
    _panel_only(user)
    secret = _decrypt(user.totp_secret)
    if user.totp_enabled or not secret:
        raise HTTPException(409, "Primero genera el código QR.")
    if not verify_totp(user, payload.code, secret):
        audit(db, user.id, "account.2fa_enable_failed", "user", str(user.id))
        db.commit()
        raise HTTPException(422, "El código no coincide. Revisa que la hora del teléfono sea automática e inténtalo con el código nuevo.")
    user.totp_enabled = True
    codes = new_recovery_codes(user)
    close_sessions(user)
    audit(db, user.id, "account.2fa_enabled", "user", str(user.id), "Se generaron 10 códigos de recuperación.")
    db.commit()
    return {"recovery_codes": codes, **issue_session(db, user)}


@router.post("/api/account/2fa/disable")
def disable_2fa(payload: CodeAndPasswordIn, user: AppUser = Depends(get_current_user), db: Session = Depends(get_db)):
    _panel_only(user)
    if requires_2fa(db, user):
        raise HTTPException(409, "Tu rol exige la verificación en dos pasos; no se puede desactivar. Si cambiaste de teléfono, "
                                 "pide a un administrador que la restablezca o usa un código de recuperación.")
    _check_password(db, user, payload.current_password)
    if not verify_second_factor(user, payload.code):
        raise HTTPException(422, "El código no es correcto o ya se utilizó.")
    user.totp_enabled, user.totp_secret, user.recovery_codes = False, None, None
    close_sessions(user)
    audit(db, user.id, "account.2fa_disabled", "user", str(user.id))
    db.commit()
    return issue_session(db, user)


@router.post("/api/account/2fa/recovery-codes")
def regenerate_recovery_codes(payload: CodeAndPasswordIn, user: AppUser = Depends(get_current_user), db: Session = Depends(get_db)):
    _panel_only(user)
    _check_password(db, user, payload.current_password)
    if not user.totp_enabled or not verify_totp(user, payload.code):
        raise HTTPException(422, "El código de la app no es correcto.")
    codes = new_recovery_codes(user)
    audit(db, user.id, "account.recovery_codes_regenerated", "user", str(user.id))
    db.commit()
    return {"recovery_codes": codes}


# ------------------------------------------------------------------ forgot password (public)
GENERIC_EMAIL = ("Si la cuenta existe y tiene un correo registrado, enviamos un enlace para restablecer la contraseña. "
                 "Revisa tu bandeja de entrada (y la carpeta de correo no deseado).")
GENERIC_REQUEST = ("Listo. Si la cuenta existe, un administrador recibirá tu solicitud. Te entregará una contraseña "
                   "temporal que deberás cambiar al entrar.")


class ResetTotpIn(BaseModel):
    username: str = Field(min_length=1, max_length=80)
    code: str = Field(min_length=6, max_length=20)
    new_password: str = Field(min_length=8, max_length=128)


class ResetEmailIn(BaseModel):
    username: str = Field(min_length=1, max_length=200)


class ResetEmailConfirmIn(BaseModel):
    token: str = Field(min_length=20, max_length=200)
    new_password: str = Field(min_length=8, max_length=128)
    code: str | None = Field(default=None, max_length=20)  # 0.9.1: required when the account has two-step on


class ResetRequestIn(BaseModel):
    username: str = Field(min_length=1, max_length=80)
    note: str | None = Field(default=None, max_length=300)


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def panel_url() -> str:
    base = (settings.panel_public_url or "").strip().rstrip("/")
    if base:
        return base
    return f"https://{socket.gethostname()}:{settings.https_port}"


LOCAL_ONLY_TOTP_RESET = ("Por seguridad, restablecer solo con el código de la app funciona únicamente en el propio servidor "
                         "(https://localhost). Desde otro equipo usa «Enviarme un enlace por correo»: el enlace también te pedirá "
                         "el código de tu app.")


async def _notify_reset(user: AppUser, how: str) -> None:
    """0.9.1: the account owner always learns that the password changed."""
    if not user.email:
        return
    try:
        from app.notify import send_email, smtp_configured
        if smtp_configured():
            await send_email("CANE-IT · Tu contraseña se cambió",
                             f"Hola, {user.full_name}:\n\nLa contraseña de tu cuenta «{user.username}» en CANE-IT Attendance Hub "
                             f"se restableció ({how}) el {utcnow():%Y-%m-%d %H:%M} UTC.\n\nSi no fuiste tú, avisa de inmediato "
                             "a tu administrador.\n", to=user.email)
    except Exception as exc:  # noqa: BLE001
        LOGGER.warning("No se pudo avisar del cambio de contraseña: %s", exc)


def reset_totp(payload: ResetTotpIn, db: Session, *, local: bool = True) -> dict:
    if not local:
        raise HTTPException(403, LOCAL_ONLY_TOTP_RESET)
    user = find_user(db, payload.username)
    if user is not None:
        ensure_not_locked(user)
    ensure_new_password(payload.new_password, user.username if user else None, user.full_name if user else None)
    method = verify_second_factor(user, payload.code) if user and user.active and is_panel_user(user) else None
    if not method:
        register_failure(db, user if user and user.active else None, "reset.2fa_failed", payload.username)
        raise HTTPException(401, "El usuario o el código no son correctos.")
    set_password(user, payload.new_password, temporary=False)
    audit(db, user.id, "reset.password_by_2fa", "user", str(user.id), f"Con {'código de recuperación' if method == 'recovery' else 'app de verificación'} · sesiones cerradas")
    db.commit()
    return {"ok": True, "message": "Contraseña restablecida. Ya puedes iniciar sesión con la nueva contraseña."}


async def reset_email(payload: ResetEmailIn, db: Session) -> dict:
    from app.notify import send_email, smtp_configured
    if not smtp_configured():
        raise HTTPException(409, "El envío de correo no está configurado en este servidor. Usa la verificación en dos pasos "
                                 "o pide el cambio al administrador.")
    wanted = payload.username.strip().lower()
    user = find_user(db, wanted)
    if user is None and "@" in wanted:
        matches = db.query(AppUser).filter(func.lower(AppUser.email) == wanted).all()
        user = matches[0] if len(matches) == 1 else None
    if not (user and user.active and is_panel_user(user) and user.email):
        audit(db, user.id if user else None, "reset.email_unavailable", "user", str(user.id) if user else None,
              f"Solicitado para: {payload.username[:80]}")
        db.commit()
        return {"ok": True, "message": GENERIC_EMAIL}
    recent = (db.query(PasswordResetToken).filter(PasswordResetToken.app_user_id == user.id,
              PasswordResetToken.created_at >= utcnow() - timedelta(minutes=2)).count())
    if recent:
        return {"ok": True, "message": GENERIC_EMAIL}
    token = secrets.token_urlsafe(32)
    minutes = max(5, settings.password_reset_minutes)
    db.add(PasswordResetToken(app_user_id=user.id, token_hash=_token_hash(token), expires_at=utcnow() + timedelta(minutes=minutes)))
    link = f"{panel_url()}/?reset={token}"
    body = (f"Hola, {user.full_name}:\n\nRecibimos una solicitud para restablecer la contraseña de tu cuenta «{user.username}» "
            f"en CANE-IT Attendance Hub.\n\nAbre este enlace para elegir una contraseña nueva (vale {minutes} minutos y "
            f"solo se puede usar una vez):\n\n{link}\n\nSi no fuiste tú, ignora este mensaje; tu contraseña no cambiará.\n")
    try:
        await send_email("CANE-IT · Restablecer contraseña", body, to=user.email)
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        LOGGER.warning("No se pudo enviar el correo de restablecimiento: %s", exc)
        audit(db, user.id, "reset.email_failed", "user", str(user.id), f"{type(exc).__name__}: {str(exc)[:200]}")
        db.commit()
        raise HTTPException(502, "No se pudo enviar el correo. Revisa la configuración de correo o pide el cambio al administrador.")
    audit(db, user.id, "reset.email_sent", "user", str(user.id), f"Vigencia: {minutes} min")
    db.commit()
    return {"ok": True, "message": GENERIC_EMAIL}


def reset_email_confirm(payload: ResetEmailConfirmIn, db: Session) -> dict:
    row = db.query(PasswordResetToken).filter(PasswordResetToken.token_hash == _token_hash(payload.token)).first()
    if not row or row.used_at or _aware(row.expires_at) < utcnow():
        audit(db, row.app_user_id if row else None, "reset.email_link_invalid", "user", str(row.app_user_id) if row else None)
        db.commit()
        raise HTTPException(410, "El enlace ya se utilizó o caducó. Solicita uno nuevo.")
    user = db.get(AppUser, row.app_user_id)
    if not user or not user.active:
        raise HTTPException(410, "El enlace ya no es válido.")
    if user.totp_enabled:
        # 0.9.1: the e-mail alone is one factor; with two-step on, the code from the app is required too.
        ensure_not_locked(user)
        if not payload.code or not verify_second_factor(user, payload.code):
            register_failure(db, user, "reset.email_2fa_failed", user.username)
            raise HTTPException(401, "Escribe el código de tu app de verificación (o un código de recuperación).")
    set_password(user, payload.new_password, temporary=False)
    row.used_at = utcnow()
    for other in db.query(PasswordResetToken).filter(PasswordResetToken.app_user_id == user.id, PasswordResetToken.used_at.is_(None)).all():
        other.used_at = row.used_at
    audit(db, user.id, "reset.password_by_email", "user", str(user.id), "Sesiones cerradas")
    db.commit()
    return {"ok": True, "message": "Contraseña restablecida. Ya puedes iniciar sesión."}


async def reset_request(payload: ResetRequestIn, request_ip: str | None, db: Session) -> dict:
    user = find_user(db, payload.username)
    if not (user and user.active and is_panel_user(user)):
        audit(db, None, "reset.request_unknown", "user", None, f"Usuario: {payload.username[:80]}")
        db.commit()
        return {"ok": True, "message": GENERIC_REQUEST}
    pending = db.query(PasswordResetRequest).filter(PasswordResetRequest.app_user_id == user.id,
                                                    PasswordResetRequest.status == "pending").first()
    if not pending:
        db.add(PasswordResetRequest(app_user_id=user.id, request_ip=request_ip, note=(payload.note or "").strip()[:300] or None))
        audit(db, user.id, "reset.requested", "user", str(user.id), (payload.note or "")[:300] or None)
        db.commit()
        try:
            from app.notify import notify
            await notify("CANE-IT · Solicitud de cambio de contraseña",
                         f"{user.full_name} ({user.username}) pidió restablecer su contraseña. Atiéndela en "
                         f"Usuarios y roles → Solicitudes: {panel_url()}")
        except Exception:  # noqa: BLE001
            LOGGER.warning("No se pudo avisar de la solicitud de contraseña.")
    return {"ok": True, "message": GENERIC_REQUEST}

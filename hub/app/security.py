import os
import secrets
import threading
from functools import lru_cache
from datetime import datetime, timedelta, timezone
import jwt
from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError, InvalidHashError
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session
from app.config import settings
from app.db import get_db
from app.models import AppUser, Role, Tenant
from app.tenancy import ACTING_HEADER, acting_company, ensure_company_active, set_tenant

password_hash = PasswordHasher(time_cost=3, memory_cost=65536, parallelism=2)
bearer = HTTPBearer(auto_error=False)


def hash_password(password: str) -> str:
    return password_hash.hash(password)


def validate_admin_password(password: str) -> list[str]:
    """Return unmet requirements for the initial administrator password.

    The policy follows the installer prompt: at least 8 characters, at least
    one uppercase letter, one letter, one decimal digit and one non-alphanumeric
    special character. Whitespace does not count as a special character.
    """
    errors: list[str] = []
    if len(password) < 8:
        errors.append("Debe contener al menos 8 caracteres.")
    if not any(char.isupper() for char in password):
        errors.append("Debe incluir al menos una letra mayúscula.")
    if not any(char.isalpha() for char in password):
        errors.append("Debe incluir letras.")
    if not any(char.isdigit() for char in password):
        errors.append("Debe incluir al menos un número.")
    if not any(not char.isalnum() and not char.isspace() for char in password):
        errors.append("Debe incluir al menos un carácter especial (no espacio).")
    if len(password) > 128:
        errors.append("No debe superar 128 caracteres.")
    return errors


def validate_new_password(password: str, username: str | None = None, full_name: str | None = None) -> list[str]:
    """0.7.1: character rules + no common/leaked password, no user name, name or product inside."""
    from app.credential_policy import password_problems
    return validate_admin_password(password) + password_problems(password, username, full_name)


def ensure_new_password(password: str, username: str | None = None, full_name: str | None = None) -> None:
    problems = validate_new_password(password, username, full_name)
    if problems:
        raise HTTPException(422, " ".join(problems))


# 0.7.2: each Argon2 check uses 64 MB of RAM and a full CPU core for a moment. When a whole shift signs in at
# once, checks wait their turn here instead of exhausting the server's memory and database connections.
_HASH_SLOTS = threading.BoundedSemaphore(max(2, min(8, os.cpu_count() or 2)))


@lru_cache(maxsize=1)
def _dummy_hash() -> str:
    return hash_password(secrets.token_urlsafe(16))


def verify_password(password: str, hashed: str | None) -> bool:
    """With no hash (unknown user) the check still costs the same, so timing doesn't reveal which accounts exist."""
    hashed = hashed or _dummy_hash()
    with _HASH_SLOTS:
        try:
            return password_hash.verify(hashed, password)
        except (VerifyMismatchError, InvalidHashError):
            return False


# Token scopes. "full" = normal session. A restricted session can only reach the account
# endpoints: "enroll" (must set up two-step verification first) and "password" (must
# change a temporary password first). "mfa" tokens only finish a two-step login.
FULL, ENROLL, PASSWORD, MFA = "full", "enroll", "password", "mfa"
RESTRICTED_PATHS = ("/api/account/", "/api/auth/me", "/api/auth/logout")


def create_access_token(user: AppUser, scope: str = FULL, minutes: int | None = None) -> str:
    now = datetime.now(timezone.utc)
    import secrets
    # 0.9.1: "typ" keeps panel and phone tokens apart; "jti" lets «Cerrar sesión» revoke this token.
    payload = {"sub": str(user.id), "role": user.role.value, "tv": int(user.token_version or 0), "scope": scope,
               "typ": "panel", "jti": secrets.token_urlsafe(18), "tid": user.tenant_id,
               "iat": now, "exp": now + timedelta(minutes=minutes or settings.access_token_minutes)}
    return jwt.encode(payload, settings.secret_key, algorithm="HS256")


def decode_token(token: str, db: Session, expected_scope: str | None = None) -> tuple[AppUser, dict]:
    try:
        payload = jwt.decode(token, settings.secret_key, algorithms=["HS256"])
        user_id = int(payload.get("sub", ""))
    except (jwt.InvalidTokenError, ValueError, TypeError):
        raise HTTPException(status_code=401, detail="La sesión no es válida o ha caducado.")
    if payload.get("typ") != "panel":
        # 0.9.1: a phone token (or any other) is never accepted by the panel API.
        raise HTTPException(status_code=401, detail="La sesión no es válida o ha caducado.")
    if is_revoked(db, payload.get("jti")):
        raise HTTPException(status_code=401, detail="La sesión se cerró. Vuelve a iniciar sesión.")
    user = db.get(AppUser, user_id)
    if not user or not user.active:
        raise HTTPException(status_code=401, detail="La cuenta está inactiva o no existe.")
    if int(payload.get("tv", 0)) != int(user.token_version or 0):
        raise HTTPException(status_code=401, detail="La sesión se cerró porque cambió la seguridad de la cuenta. Vuelve a iniciar sesión.")
    scope = payload.get("scope", FULL)
    if expected_scope is not None and scope != expected_scope:
        raise HTTPException(status_code=401, detail="La sesión no es válida o ha caducado.")
    return user, payload


def is_revoked(db: Session, jti: str | None) -> bool:
    from app.models import RevokedToken
    return bool(jti) and db.get(RevokedToken, str(jti)) is not None


def revoke_token(db: Session, payload: dict) -> None:
    from app.models import RevokedToken
    jti = payload.get("jti")
    if not jti or db.get(RevokedToken, str(jti)) is not None:
        return
    expires = datetime.fromtimestamp(int(payload.get("exp", 0)), tz=timezone.utc)
    db.add(RevokedToken(jti=str(jti), expires_at=expires))


def prune_revoked(db: Session) -> int:
    from app.models import RevokedToken
    removed = db.query(RevokedToken).filter(RevokedToken.expires_at < datetime.now(timezone.utc)).delete()
    db.commit()
    return removed


def get_current_user(request: Request, credentials: HTTPAuthorizationCredentials = Depends(bearer), db: Session = Depends(get_db)) -> AppUser:
    if credentials is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Autenticación requerida.")
    user, payload = decode_token(credentials.credentials, db)
    ensure_company_active(db, user.tenant_id)
    header = request.headers.get(ACTING_HEADER)
    acting = acting_company(request.url.path, header, user.tenant_id)
    if header:
        company = db.get(Tenant, acting) if acting and user.role == Role.ADMIN else None
        if company is None or not company.biostar_enabled:
            raise HTTPException(status_code=403, detail="Solo el administrador de la plataforma configura BioStar X de una empresa que lo tenga activado.")
    set_tenant(db, acting or user.tenant_id)  # from here on this request only sees that company
    scope = payload.get("scope", FULL)
    if scope == MFA:
        raise HTTPException(status_code=401, detail="Falta el código de verificación en dos pasos.")
    if scope != FULL and not request.url.path.startswith(RESTRICTED_PATHS):
        detail = ("Primero configura la verificación en dos pasos." if scope == ENROLL
                  else "Primero cambia tu contraseña temporal.")
        raise HTTPException(status_code=403, detail=detail)
    if user.role != Role.EMPLOYEE and not request.url.path.startswith(RESTRICTED_PATHS + ("/api/auth/legal",)):
        from app.legal import require_panel_acceptance
        require_panel_acceptance(db, user)  # 1.0.0: a client's panel user first accepts the terms and the privacy notice
    request.state.token_scope = scope
    request.state.token_payload = payload
    return user


def require_admin(user: AppUser = Depends(get_current_user)) -> AppUser:
    if user.role != Role.ADMIN:
        raise HTTPException(status_code=403, detail="Se requiere el rol de administrador.")
    return user


# ------------------------------------------------------------------ 0.9.1 · confirm identity for sensitive actions
CONFIRM_HEADER = "x-caneit-confirm"
CONFIRM_MINUTES = 5
CONFIRM_REQUIRED = "Confirma tu identidad para continuar: escribe tu contraseña y el código de tu app."


def create_confirm_token(user: AppUser) -> str:
    now = datetime.now(timezone.utc)
    return jwt.encode({"sub": str(user.id), "tv": int(user.token_version or 0), "typ": "confirm", "iat": now,
                       "exp": now + timedelta(minutes=CONFIRM_MINUTES)}, settings.secret_key, algorithm="HS256")


def require_confirmation(request: Request, user: AppUser = Depends(get_current_user)) -> AppUser:
    """Sensitive actions need a confirmation made in the last few minutes (password + two-step code)."""
    if not settings.confirm_sensitive_actions:
        return user
    token = request.headers.get(CONFIRM_HEADER, "")
    try:
        payload = jwt.decode(token, settings.secret_key, algorithms=["HS256"]) if token else None
    except jwt.InvalidTokenError:
        payload = None
    if not payload or payload.get("typ") != "confirm" or str(payload.get("sub")) != str(user.id) \
            or int(payload.get("tv", -1)) != int(user.token_version or 0):
        raise HTTPException(status_code=428, detail=CONFIRM_REQUIRED)
    return user

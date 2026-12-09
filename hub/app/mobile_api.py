"""Versioned API for the native Android/iOS app: /api/mobile/v1.

- Short-lived access token (JWT) + rotating refresh token stored hashed.
- Optional one-phone-per-employee binding (MOBILE_SINGLE_DEVICE=true) to
  discourage "buddy punching"; an administrator can release the phone.
- The punch itself goes through exactly the same checks as the web flow.
"""
from __future__ import annotations

import hashlib
import secrets
from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone

import jwt
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field
from sqlalchemy import func
from sqlalchemy.orm import Session

from app import evidence, legal, licensing, privacy
from app.config import settings
from app.db import get_db
from app.tenancy import DEFAULT_TENANT_ID, act_as, ensure_company_active, set_tenant
from app.models import AppUser, BioStarEmployee, Geofence, MobileAccessPolicy, MobileSession, Punch, PunchType, Role
from app.biostar_sync import directory_entry
from app.schemas import PunchIn
from app.scopes import allowed_biostar_ids, ensure_in_scope, require_staff
from app.permissions import require_perm
from app.security import verify_password
from app.services import audit

router = APIRouter()
# applied per-route below via dependencies
bearer = HTTPBearer(auto_error=False)
# shortcut: per server, so N servers allow N times more (the account lock in the DB holds); Redis past 2 servers
FAILED: dict[str, deque] = defaultdict(deque)


class MobileLoginIn(BaseModel):
    username: str = Field(min_length=3, max_length=80)
    password: str = Field(min_length=1, max_length=128)
    device_id: str = Field(min_length=8, max_length=160)
    device_name: str | None = Field(default=None, max_length=160)
    platform: str | None = Field(default=None, pattern=r"^(android|ios|web)$")


class RefreshIn(BaseModel):
    refresh_token: str = Field(min_length=20, max_length=200)
    device_id: str = Field(min_length=8, max_length=160)


class MobilePunchIn(BaseModel):
    punch_type: PunchType
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)
    accuracy_m: float = Field(gt=0, le=10000)
    mock_location: bool | None = None
    idempotency_key: str = Field(min_length=12, max_length=100)
    # 0.9.0: how the person confirmed it was them on the phone (huella/rostro, PIN del teléfono, or not possible).
    # Since 0.9.2 it is only informative: the proof is device_signature.
    device_auth: str | None = Field(default=None, pattern=r"^(biometric|device_credential|unavailable|skipped)$")
    # 0.9.2: ECDSA P-256 signature (base64 DER) by the phone's hardware key over device_keys.punch_message.
    device_signature: str | None = Field(default=None, max_length=200)
    # 0.9.3 (app 1.2.0): «caneit-punch-v2» signs the SHA-256 of the evidence selfie too.
    signature_version: int = Field(default=1, ge=1, le=2)
    # 0.9.3: front-camera selfie, JPEG in base64 (about 40–80 KB). Only accepted inside a v2 signature.
    photo_jpeg: str | None = Field(default=None, max_length=410_000)


class DeviceKeyIn(BaseModel):
    device_key: str = Field(min_length=80, max_length=400)
    device_key_kind: str = Field(pattern=r"^(android-keystore|android-strongbox|ios-secure-enclave)$")


DEVICE_KEY_REQUIRED = ("Esta empresa pide confirmar cada checada con huella, rostro o PIN. Actualiza la app CANE-IT Asistencia "
                       "a la versión 1.1.0 o posterior.")
DEVICE_SIGNATURE_INVALID = "La checada no se confirmó con huella, rostro o PIN de este teléfono. Inténtalo de nuevo."
NO_SCREEN_LOCK = ("Tu teléfono no tiene bloqueo de pantalla (huella, rostro o PIN). Configúralo en Ajustes del teléfono "
                  "para poder checar.")


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value


def _issue(db: Session, user: AppUser, session: MobileSession, *, keep_prev: bool = False) -> dict:
    """New access token + rotated refresh token.

    0.9.0: the refresh token the phone currently holds stays valid as ``prev_refresh_hash`` until the phone shows
    it received the new pair (it uses the new access token or the new refresh token). A response lost on a weak
    signal therefore never locks the employee out. ``keep_prev`` is used when the phone came back with that
    previous token: it keeps working until the phone finally receives a pair.
    """
    now = datetime.now(timezone.utc)
    refresh = secrets.token_urlsafe(48)
    generation = int(session.refresh_generation or 0)
    if not keep_prev:
        session.prev_refresh_hash = session.refresh_token_hash if generation > 0 else None
    session.refresh_generation = generation + 1
    session.latest_seen = False
    session.refresh_token_hash = _hash(refresh)
    session.last_used_at = now
    session.expires_at = now + timedelta(days=settings.mobile_refresh_token_days)
    session.token_version = int(user.token_version or 0)
    access = jwt.encode({
        "sub": str(user.id), "role": user.role.value, "sid": session.id, "typ": "mobile", "tv": session.token_version,
        "tid": user.tenant_id,
        "gen": session.refresh_generation, "iat": now, "exp": now + timedelta(minutes=settings.access_token_minutes),
    }, settings.secret_key, algorithm="HS256")
    return {"access_token": access, "token_type": "bearer", "expires_in": settings.access_token_minutes * 60,
            "refresh_token": refresh, "refresh_expires_at": session.expires_at.isoformat()}


def _active_sessions(db: Session, user_id: int) -> list[MobileSession]:
    now = datetime.now(timezone.utc)
    rows = db.query(MobileSession).filter(MobileSession.app_user_id == user_id, MobileSession.revoked_at.is_(None)).all()
    return [row for row in rows if _aware(row.expires_at) > now]


# shortcut: per server, so N servers allow N times more (the account lock in the DB holds); Redis past 2 servers
RATE: dict[str, deque] = defaultdict(deque)
RATE_LIMIT_PER_MINUTE = 120         # per phone session (an app never needs more)
PUBLIC_LIMIT_PER_MINUTE = 600       # per IP for sign-in / refresh: many phones share one carrier or office IP


def _caller_ip(request: Request) -> str:
    from app.observability import CLIENT_IP
    return CLIENT_IP.get() or (request.client.host if request.client else "unknown")


def rate_limit(request: Request) -> None:
    """0.7.2: limit per phone session, not per IP. Behind Cloudflare Tunnel every request comes from 127.0.0.1,
    so a per-IP limit of 120/min would have rejected a 500-person shift change."""
    auth = request.headers.get("authorization", "")
    if auth[:7].lower() == "bearer " and len(auth) > 20:
        key, limit = "t:" + hashlib.sha256(auth.encode()).hexdigest()[:32], RATE_LIMIT_PER_MINUTE
    else:
        key, limit = "ip:" + _caller_ip(request), PUBLIC_LIMIT_PER_MINUTE
    now = datetime.now(timezone.utc).timestamp()
    window = RATE[key]
    while window and now - window[0] > 60:
        window.popleft()
    if len(window) >= limit:
        raise HTTPException(429, "Demasiadas solicitudes. Espera un minuto.")
    window.append(now)
    if len(RATE) > 20000:  # forget idle callers so the table can't grow without limit
        for stale in [k for k, w in RATE.items() if not w or now - w[-1] > 60]:
            RATE.pop(stale, None)


def get_mobile_session(credentials: HTTPAuthorizationCredentials = Depends(bearer), db: Session = Depends(get_db)) -> tuple[AppUser, MobileSession]:
    if credentials is None:
        raise HTTPException(401, "Autenticación requerida.")
    try:
        payload = jwt.decode(credentials.credentials, settings.secret_key, algorithms=["HS256"])
        user_id, session_id = int(payload["sub"]), int(payload["sid"])
    except (jwt.InvalidTokenError, KeyError, ValueError, TypeError):
        raise HTTPException(401, "La sesión no es válida o ha caducado.")
    if payload.get("typ") != "mobile":
        raise HTTPException(401, "La sesión no es válida o ha caducado.")
    session = db.get(MobileSession, session_id)
    user = db.get(AppUser, user_id)
    if not session or session.app_user_id != user_id or session.revoked_at is not None or not user or not user.active \
            or int(session.token_version or 0) != int(user.token_version or 0) \
            or int(payload.get("tv", -1)) != int(user.token_version or 0):
        raise HTTPException(401, "La sesión del teléfono fue cerrada. Inicia sesión de nuevo.")
    set_tenant(db, user.tenant_id)
    ensure_company_active(db, user.tenant_id)
    if not session.latest_seen and payload.get("gen") == session.refresh_generation:
        # The phone has the newest pair: the previous refresh token stops working. Its hash is kept so that, if it
        # ever comes back, the session is closed (somebody copied it).
        session.latest_seen = True
        db.commit()
    return user, session


@router.post("/api/mobile/v1/auth/login", dependencies=[Depends(rate_limit)])
def mobile_login(payload: MobileLoginIn, request: Request, db: Session = Depends(get_db)):
    from app.account import ensure_not_locked, register_failure, register_success
    if not settings.mobile_password_login:
        # 0.9.1: phones are activated with the one-time QR code; password sign-in is off unless the company needs it.
        raise HTTPException(403, "Esta empresa activa la app solo con el código QR que te envía tu administrador.")
    key = f"{_caller_ip(request)}:{payload.username.lower()}"
    now = datetime.now(timezone.utc)
    attempts = FAILED[key]
    while attempts and now.timestamp() - attempts[0] > 900:
        attempts.popleft()
    if len(attempts) >= 8:
        raise HTTPException(429, "Demasiados intentos. Inténtalo de nuevo en 15 minutos.")
    # shortcut: password sign-in on the phone (off by default) only serves the principal company; others use the QR
    user = db.query(AppUser).filter(func.lower(AppUser.username) == payload.username.lower(),
                                    AppUser.tenant_id == DEFAULT_TENANT_ID).first()
    if user is not None:
        act_as(db, user.tenant_id)
        ensure_not_locked(user)  # 0.9.1: the same account lock as the panel
    if not verify_password(payload.password, user.password_hash if user else None) or not user.active:
        attempts.append(now.timestamp())
        register_failure(db, user if user and user.active else None, "mobile.login_failed", payload.username)
        raise HTTPException(401, "Usuario o contraseña incorrectos.")
    register_success(user)
    if user.role != Role.EMPLOYEE:
        raise HTTPException(403, "La app móvil es solo para empleados. Los administradores usan el portal web.")
    attempts.clear()
    sessions = _active_sessions(db, user.id)
    other_phone = [s for s in sessions if s.device_id != payload.device_id]
    if settings.mobile_single_device and other_phone:
        audit(db, user.id, "mobile.login_other_device_denied", "app_user", str(user.id), f"device={payload.device_id[:60]}")
        db.commit()
        raise HTTPException(409, "Tu cuenta ya está vinculada a otro teléfono. Pide al administrador que libere el dispositivo.")
    for old in sessions:
        if old.device_id == payload.device_id:
            old.revoked_at = now
    session = MobileSession(app_user_id=user.id, device_id=payload.device_id, device_name=payload.device_name,
                            platform=payload.platform, refresh_token_hash=_hash(secrets.token_urlsafe(16)),
                            expires_at=now)
    db.add(session)
    db.flush()
    tokens = _issue(db, user, session)
    audit(db, user.id, "mobile.login", "mobile_session", str(session.id), f"platform={payload.platform}; device={payload.device_id[:60]}")
    db.commit()
    return {**tokens, "profile": _profile(db, user, session)}


@router.post("/api/mobile/v1/auth/refresh", dependencies=[Depends(rate_limit)])
def mobile_refresh(payload: RefreshIn, db: Session = Depends(get_db)):
    digest = _hash(payload.refresh_token)
    session = db.query(MobileSession).filter(MobileSession.refresh_token_hash == digest).first()
    via_previous = False
    if session is None:
        session = db.query(MobileSession).filter(MobileSession.prev_refresh_hash == digest).first()
        via_previous = session is not None
    now = datetime.now(timezone.utc)
    if not session or session.revoked_at is not None or _aware(session.expires_at) <= now or session.device_id != payload.device_id:
        raise HTTPException(401, "La sesión del teléfono caducó. Pide a tu administrador un código nuevo para activar la app.")
    act_as(db, session.tenant_id)
    if via_previous and session.latest_seen:
        # The old token came back after the phone already used the new one: someone copied it. Close the session.
        session.revoked_at, session.revoked_reason = now, "refresh_reuse"
        audit(db, session.app_user_id, "mobile.refresh_reuse", "mobile_session", str(session.id), f"device={session.device_id[:60]}")
        db.commit()
        raise HTTPException(401, "Por seguridad se cerró la sesión de este teléfono. Pide a tu administrador un código nuevo.")
    user = db.get(AppUser, session.app_user_id)
    if not user or not user.active:
        raise HTTPException(401, "La cuenta está inactiva.")
    if int(session.token_version or 0) != int(user.token_version or 0):
        # The password changed or the access was suspended after this phone signed in.
        session.revoked_at, session.revoked_reason = now, "credentials_changed"
        db.commit()
        raise HTTPException(401, "La contraseña o el acceso de la cuenta cambiaron. Inicia sesión de nuevo.")
    tokens = _issue(db, user, session, keep_prev=via_previous)
    db.commit()
    return tokens


@router.post("/api/mobile/v1/auth/logout", dependencies=[Depends(rate_limit)])
def mobile_logout(auth: tuple[AppUser, MobileSession] = Depends(get_mobile_session), db: Session = Depends(get_db)):
    user, session = auth
    session.revoked_at = datetime.now(timezone.utc)
    audit(db, user.id, "mobile.logout", "mobile_session", str(session.id))
    db.commit()
    return {"ok": True}


def _version_tuple(value: str) -> tuple[int, ...]:
    return tuple(int(part) for part in value.split(".") if part.isdigit())


def _min_app_version(base: str) -> str:
    """The oldest app that can still punch with the current rules."""
    needed = [base]
    if settings.mobile_require_device_auth:
        needed.append("1.1.0")
    if evidence.mode() == "required":
        needed.append(evidence.MIN_APP_VERSION)
    return max(needed, key=_version_tuple)


def _profile(db: Session, user: AppUser, session: MobileSession | None = None) -> dict:
    policy = db.query(MobileAccessPolicy).filter(MobileAccessPolicy.app_user_id == user.id).first()
    source = directory_entry(db, user.biostar_user_id)
    fence_ids = (policy.allowed_geofence_ids or []) if policy else []
    fences = db.query(Geofence).filter(Geofence.id.in_(fence_ids), Geofence.active.is_(True)).all() if fence_ids else []
    lic = licensing.evaluate(db)
    from app.mobile_enroll import MIN_APP_VERSION, _company, public_url, tls_pin
    from app.services import NEXT_ALLOWED, last_punch
    allowed_types = (policy.allowed_punch_types or []) if policy else []
    last = last_punch(db, user.id)
    previous = last.punch_type if last else None
    if last and datetime.now(timezone.utc) - _aware(last.recorded_at) > timedelta(hours=settings.shift_max_hours):
        previous = None
    next_allowed = [t for t in allowed_types if not settings.punch_sequence_enforced or PunchType(t) in NEXT_ALLOWED[previous]]
    pin = tls_pin()
    return {
        "company": _company(db),
        "server": {"url": public_url(), "tls_pins": [pin] if pin else []},
        "require_device_auth": settings.mobile_require_device_auth,
        "device_key_registered": bool(session and session.device_key),
        "session_id": session.id if session else None,
        "min_app_version": _min_app_version(MIN_APP_VERSION),
        "photo_evidence": {"mode": evidence.mode(), "max_bytes": evidence.MAX_BYTES},
        "last_punch": None if not last else {"punch_type": last.punch_type.value, "recorded_at": _aware(last.recorded_at).isoformat(),
                                             "geofence_name": last.geofence.name if last.geofence else None},
        "next_allowed": next_allowed,
        "id": user.id, "username": user.username, "full_name": user.full_name,
        "biostar_user_id": user.biostar_user_id, "department": source.department if source else None,
        "mobile_access_enabled": bool(policy and policy.enabled),
        "allowed_punch_types": (policy.allowed_punch_types or []) if policy else [],
        "geofences": [{"id": f.id, "name": f.name, "latitude": f.latitude, "longitude": f.longitude, "radius_m": f.radius_m,
                       "allowed_weekdays": f.allowed_weekdays, "start_time": f.start_time, "end_time": f.end_time} for f in fences],
        "max_gps_accuracy_m": settings.max_gps_accuracy_m,
        "timezone": settings.app_timezone,
        "server_time": datetime.now(timezone.utc).isoformat(),
        "punching_allowed_by_license": lic.punching_allowed,
        "privacy": {**{k: v for k, v in privacy.current_notice(db).items() if k != "photo_warning"}, "accepted": privacy.has_accepted(db, user),
                    "required": settings.privacy_acceptance_required},
        "terms": {k: v for k, v in legal.document("terminos", db).items() if k in ("title", "text", "version")},
    }


@router.get("/api/mobile/v1/me", dependencies=[Depends(rate_limit)])
def mobile_me(auth: tuple[AppUser, MobileSession] = Depends(get_mobile_session), db: Session = Depends(get_db)):
    return _profile(db, auth[0], auth[1])


@router.post("/api/mobile/v1/device-key", dependencies=[Depends(rate_limit)])
def mobile_device_key(payload: DeviceKeyIn, auth: tuple[AppUser, MobileSession] = Depends(get_mobile_session),
                      db: Session = Depends(get_db)):
    """0.9.2: a phone activated with app 1.0.0 registers its hardware key once, after updating to 1.1.0.

    Only while the session has no key: replacing a key would let whoever copied a session take over the signing.
    A new key needs a new activation (QR)."""
    from app.device_keys import DeviceKeyError, normalize_public_key
    user, session = auth
    if session.device_key:
        raise HTTPException(409, "Este teléfono ya tiene su llave. Para cambiarla pide un código de activación nuevo.")
    try:
        session.device_key = normalize_public_key(payload.device_key)
    except DeviceKeyError as exc:
        raise HTTPException(422, str(exc))
    session.device_key_kind, session.device_key_at = payload.device_key_kind, datetime.now(timezone.utc)
    audit(db, user.id, "mobile.device_key_registered", "mobile_session", str(session.id), payload.device_key_kind)
    db.commit()
    return {"ok": True, "device_key_registered": True}


class PrivacyAcceptIn(BaseModel):
    terms: bool = False
    privacy: bool = False


@router.post("/api/mobile/v1/privacy/accept", dependencies=[Depends(rate_limit)])
def mobile_privacy_accept(payload: PrivacyAcceptIn, request: Request, auth: tuple[AppUser, MobileSession] = Depends(get_mobile_session),
                          db: Session = Depends(get_db)):
    """1.0.0: two separate boxes (terms of use and the company's privacy notice), as the app 1.3.0 shows them."""
    return privacy.accept(db, auth[0], "app", terms=payload.terms, notice_ok=payload.privacy, request=request)


# A plain «def»: FastAPI runs it in a worker thread, so a slow database never stalls every other phone.
@router.post("/api/mobile/v1/punches", dependencies=[Depends(rate_limit)])
def mobile_v1_punch(payload: MobilePunchIn, request: Request, auth: tuple[AppUser, MobileSession] = Depends(get_mobile_session), db: Session = Depends(get_db)):
    from app.main import mobile_punch  # same rules as the web flow
    from app.device_keys import punch_message, punch_message_v2, verify
    from app.models import AttendanceAttempt
    user, session = auth
    session.last_used_at = datetime.now(timezone.utc)
    remote = request.client.host if request.client else None

    # 0.9.3: the evidence selfie. Validated before anything else so a broken photo never becomes a punch.
    try:
        photo = evidence.decode(payload.photo_jpeg)
    except evidence.EvidenceError as exc:
        raise HTTPException(422, str(exc))
    if payload.signature_version >= 2:
        message = punch_message_v2(session.id, payload.idempotency_key, payload.punch_type.value, payload.latitude,
                                   payload.longitude, photo.sha256 if photo else "")
    else:
        if photo is not None:
            raise HTTPException(422, "La foto de evidencia debe ir dentro de la firma del teléfono. Actualiza la app.")
        message = punch_message(session.id, payload.idempotency_key, payload.punch_type.value, payload.latitude, payload.longitude)

    # 0.9.2: the proof is checked BEFORE the punch is processed (0.9.0 processed it and only flagged it afterwards).
    signed = bool(session.device_key) and verify(session.device_key, message, payload.device_signature)
    if settings.mobile_require_device_auth and not signed:
        if payload.device_auth == "unavailable" and not payload.device_signature:
            reason = "no_screen_lock"
        else:
            reason = "device_key_missing" if not session.device_key else "bad_signature"
        db.add(AttendanceAttempt(employee_id=user.id, latitude=payload.latitude, longitude=payload.longitude,
                                 reason={"device_key_missing": "App sin llave del teléfono (actualizar a 1.1.0)",
                                         "no_screen_lock": "Teléfono sin bloqueo de pantalla",
                                         "bad_signature": "Sin confirmación con huella, rostro o PIN"}[reason],
                                 remote_addr=remote, device_id=session.device_id))
        audit(db, user.id, "mobile.punch_rejected_device_auth", "mobile_session", str(session.id), reason)
        db.commit()
        if reason == "device_key_missing":
            raise HTTPException(426, DEVICE_KEY_REQUIRED)
        raise HTTPException(403, NO_SCREEN_LOCK if reason == "no_screen_lock" else DEVICE_SIGNATURE_INVALID)

    mode = evidence.mode()
    if mode == "required" and photo is None:
        old_app = payload.signature_version < 2
        db.add(AttendanceAttempt(employee_id=user.id, latitude=payload.latitude, longitude=payload.longitude,
                                 reason="Sin foto de evidencia" + (" (app sin cámara de evidencia)" if old_app else ""),
                                 remote_addr=remote, device_id=session.device_id))
        audit(db, user.id, "mobile.punch_rejected_photo", "mobile_session", str(session.id),
              "old_app" if old_app else "no_photo")
        db.commit()
        raise HTTPException(426 if old_app else 422, evidence.PHOTO_UPDATE_APP if old_app else evidence.PHOTO_REQUIRED)
    if mode == "off":
        photo = None  # the company didn't turn it on: the notice doesn't cover photos, so nothing is kept

    file_name = None
    if photo is not None:
        try:
            file_name = evidence.store(photo)
        except (OSError, evidence.EvidenceError) as exc:
            evidence.LOGGER.error("No se pudo guardar una foto de evidencia: %s", exc)
            if mode == "required":
                raise HTTPException(503, "El servidor no pudo guardar la foto de evidencia. Inténtalo en un momento.")
            photo = None

    punch_in = PunchIn(**payload.model_dump(exclude={"device_auth", "device_signature", "signature_version", "photo_jpeg"}),
                       device_id=session.device_id)
    request.state.punch_channel = "app"
    try:
        result = mobile_punch(punch_in, request, user, db)
    except BaseException:
        evidence.erase(file_name)  # a rejected punch keeps no photo
        raise
    if photo is not None and file_name:
        row, created = evidence.attach(db, result["id"], photo, file_name, signed=signed)
        if not created:
            evidence.erase(file_name)  # a retry of a punch that already has its photo
        result["photo"] = evidence.photo_view(row)
    if not signed:
        # Not required by the company: accepted, but the panel shows that nobody confirmed it on the phone.
        from app.models import PunchFlag
        exists = db.query(PunchFlag).filter(PunchFlag.punch_id == result["id"], PunchFlag.kind == "device_auth_missing").first()
        if not exists:
            db.add(PunchFlag(punch_id=result["id"], kind="device_auth_missing",
                             detail="La checada no se confirmó con huella, rostro o PIN del teléfono."))
            db.commit()
            result["flags"] = sorted(set(result.get("flags", [])) | {"device_auth_missing"})
    return result


@router.get("/api/mobile/v1/punches", dependencies=[Depends(rate_limit)])
def mobile_v1_history(limit: int = 30, auth: tuple[AppUser, MobileSession] = Depends(get_mobile_session), db: Session = Depends(get_db)):
    from app.main import punch_view
    rows = (db.query(Punch).filter(Punch.employee_id == auth[0].id)
            .order_by(Punch.recorded_at.desc()).limit(max(1, min(limit, 200))).all())
    return [punch_view(row) for row in rows]


# ----------------------------------------------------------- administración
@router.get("/api/admin/mobile/devices")
def admin_list_devices(app_user_id: int | None = None, staff: AppUser = Depends(require_perm("employees.view")), db: Session = Depends(get_db)):
    q = db.query(MobileSession, AppUser).join(AppUser, AppUser.id == MobileSession.app_user_id).filter(MobileSession.revoked_at.is_(None))
    allowed = allowed_biostar_ids(db, staff)
    if allowed is not None:
        q = q.filter(AppUser.biostar_user_id.in_(allowed or {"__none__"}))
    if app_user_id:
        q = q.filter(MobileSession.app_user_id == app_user_id)
    now = datetime.now(timezone.utc)
    return [{"session_id": s.id, "app_user_id": u.id, "username": u.username, "full_name": u.full_name,
             "device_id": s.device_id, "device_name": s.device_name, "platform": s.platform,
             "last_used_at": _aware(s.last_used_at).isoformat(), "expires_at": _aware(s.expires_at).isoformat()}
            for s, u in q.order_by(MobileSession.last_used_at.desc()).all() if _aware(s.expires_at) > now]


@router.post("/api/admin/mobile/users/{app_user_id}/release-devices")
def admin_release_devices(app_user_id: int, admin: AppUser = Depends(require_staff), db: Session = Depends(get_db)):
    target = db.get(AppUser, app_user_id)
    if not target:
        raise HTTPException(404, "Empleado no encontrado.")
    ensure_in_scope(db, admin, target.biostar_user_id, manage=True)
    now = datetime.now(timezone.utc)
    released = 0
    for session in db.query(MobileSession).filter(MobileSession.app_user_id == app_user_id, MobileSession.revoked_at.is_(None)).all():
        session.revoked_at, session.revoked_reason = now, "released_by_admin"
        released += 1
    audit(db, admin.id, "mobile.devices_released", "app_user", str(app_user_id), f"sessions={released}")
    db.commit()
    return {"released": released}

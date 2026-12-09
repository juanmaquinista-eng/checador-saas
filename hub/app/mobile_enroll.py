"""0.9.0 · Activation of the native app with a one-time QR code.

Flow
----
1. An administrator creates the employee's mobile account (or presses «Invitar a la app»). The Hub creates a
   one-time activation code, valid ``MOBILE_INVITE_HOURS`` (72 h by default), and e-mails the employee a QR
   code and an «Activar en este teléfono» button. The same QR can be shown on screen or printed.
2. The QR holds a link to this server: ``https://<dirección pública>/activar#c=<código>&k=<llave>``.
   The code travels in the fragment (``#``), which browsers and Cloudflare never send to a server or log.
   ``k`` is only present when the server uses its own (self-signed) certificate: it is the SHA-256 of the
   certificate's public key, so the app trusts exactly this server and nothing else.
3. The app reads the QR, asks the server who the code belongs to (``/enroll/preview``), the employee confirms
   and the app activates (``/enroll/activate``). The code is consumed atomically: it works once, for one phone.
   Activating replaces any phone the employee had before.

Security notes
--------------
* Only the SHA-256 of the code is stored. Codes have 100 random bits (20 characters of a 32-letter alphabet).
* Issuing a new code cancels the previous one. Codes expire. Wrong codes are throttled per IP and globally.
* If the activation response is lost on a bad mobile connection, the same phone (same random device id)
  can repeat the activation for 15 minutes; the first session is closed and a new one is issued.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import html
import logging
import secrets
import struct
import zlib
from collections import deque
from datetime import datetime, timedelta, timezone
from urllib.parse import quote, urlsplit
from zoneinfo import ZoneInfo

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app import licensing
from app.config import settings
from app.db import get_db
from app.models import AppUser, BioStarEmployee, MobileEnrollment, MobileSession, Role
from app.biostar_sync import directory_entry
from app.permissions import require_perm
from app.scopes import ensure_in_scope
from app.services import audit
from app.tenancy import act_as

LOGGER = logging.getLogger("caneit.attendance.mobile_enroll")
router = APIRouter()

ALPHABET = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"  # 32 symbols, no 0/O, 1/I to avoid typing mistakes
CODE_LENGTH = 20                               # 20 × 5 bits = 100 random bits
APP_SCHEME = "caneitasistencia"
ANDROID_PACKAGE = "mx.caneit.asistencia"
RETRY_WINDOW = timedelta(minutes=15)
MIN_APP_VERSION = "1.0.0"

# shortcut: per server (codes carry 100 random bits, this only slows noise); Redis past 2 servers
_FAILURES: dict[str, deque] = {}
_GLOBAL_FAILURES: deque = deque()
FAIL_WINDOW_SECONDS = 900
FAIL_LIMIT_PER_IP = 10
FAIL_LIMIT_PER_NETWORK = 60      # same /24 (IPv4) or /48 (IPv6)
# 0.9.1: the global count no longer blocks anyone (codes carry 100 random bits, so guessing is hopeless, while a
# global block let a handful of addresses stop every real activation). It only writes a warning to the log.
FAIL_ALERT_GLOBAL = 300
_ALERTED_AT: list[float] = []


# ------------------------------------------------------------------ codes
def new_code() -> str:
    return "".join(secrets.choice(ALPHABET) for _ in range(CODE_LENGTH))


def normalize_code(raw: str) -> str | None:
    cleaned = "".join(ch for ch in (raw or "").upper() if ch.isalnum())
    if len(cleaned) != CODE_LENGTH or any(ch not in ALPHABET for ch in cleaned):
        return None
    return cleaned


def display_code(code: str) -> str:
    return "-".join(code[i:i + 4] for i in range(0, len(code), 4))


def code_hash(code: str) -> str:
    return hashlib.sha256(("caneit-enroll:" + code).encode("ascii")).hexdigest()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value


# ------------------------------------------------------------------ address and certificate
def public_url() -> str:
    return (settings.mobile_public_url or "").rstrip("/")


def tls_pin() -> str | None:
    """The pin travels only when phones reach the server's own certificate (IP pública, DNS dinámico o red local).

    Through Cloudflare Tunnel (or with a certificate from a public authority) the phone validates the certificate
    the normal way, so Cloudflare can renew its certificates freely.
    """
    if settings.mobile_connection_mode == "tunnel":
        return None
    from app import tls
    try:
        if not tls.active_is_self_signed():
            return None
        return tls.spki_pin()
    except Exception as exc:  # noqa: BLE001
        LOGGER.error("No se pudo calcular la huella del certificado: %s", exc)
        return None


def activation_link(code: str, base: str | None = None) -> str:
    base = (base or public_url()).rstrip("/")
    pin = tls_pin()
    fragment = f"c={display_code(code)}" + (f"&k={quote(pin, safe='')}" if pin else "")
    return f"{base}/activar#{fragment}"


def server_label(base: str | None = None) -> str:
    parts = urlsplit(base or public_url())
    return parts.netloc or ""


# ------------------------------------------------------------------ QR images (no extra dependencies)
def qr_matrix(text_value: str) -> list[list[bool]]:
    import qrcode
    qr = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_M, border=4)
    qr.add_data(text_value)
    qr.make(fit=True)
    return qr.get_matrix()


def qr_png(text_value: str, scale: int = 8) -> bytes:
    """Black-on-white 1-bit PNG. E-mail clients (Gmail, Outlook) do not show SVG, so the e-mail gets a PNG."""
    matrix = qr_matrix(text_value)
    size = len(matrix) * scale
    rows = bytearray()
    for row in matrix:
        bits = []
        for cell in row:
            bits.extend([0 if cell else 1] * scale)  # 1 = white
        packed = bytearray()
        for i in range(0, len(bits), 8):
            chunk = bits[i:i + 8] + [1] * (8 - len(bits[i:i + 8]))
            byte = 0
            for bit in chunk:
                byte = (byte << 1) | bit
            packed.append(byte)
        line = b"\x00" + bytes(packed)
        rows += line * scale

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)

    header = struct.pack(">IIBBBBB", size, size, 1, 0, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(bytes(rows), 9)) + chunk(b"IEND", b"")


def qr_svg(text_value: str) -> str:
    matrix = qr_matrix(text_value)
    n = len(matrix)
    path = "".join(f"M{x},{y}h1v1h-1z" for y, row in enumerate(matrix) for x, cell in enumerate(row) if cell)
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {n} {n}" shape-rendering="crispEdges">'
            f'<rect width="{n}" height="{n}" fill="#fff"/><path d="{path}" fill="#000"/></svg>')


# ------------------------------------------------------------------ issue / revoke
def _company(db: Session) -> str:
    from app.setup_wizard import branding
    try:
        return (branding(db).get("company_name") or "").strip()
    except Exception:  # noqa: BLE001
        return ""


def employee_email(db: Session, user: AppUser) -> str | None:
    if user.email:
        return user.email
    source = directory_entry(db, user.biostar_user_id)
    email = (source.email or "").strip() if source else ""
    return email if "@" in email and "." in email.split("@")[-1] else None


def revoke_pending(db: Session, user_id: int, reason: str) -> int:
    now = _now()
    count = 0
    for row in db.query(MobileEnrollment).filter(MobileEnrollment.app_user_id == user_id, MobileEnrollment.used_at.is_(None),
                                                 MobileEnrollment.revoked_at.is_(None)).all():
        if _aware(row.expires_at) > now:
            row.revoked_at, row.revoked_reason = now, reason
            count += 1
    return count


def enrollment_status(row: MobileEnrollment | None) -> dict | None:
    if row is None:
        return None
    now = _now()
    if row.used_at:
        status = "used"
    elif row.revoked_at:
        status = "revoked"
    elif _aware(row.expires_at) <= now:
        status = "expired"
    else:
        status = "pending"
    iso = lambda v: _aware(v).isoformat() if v else None  # noqa: E731
    return {"id": row.id, "status": status, "created_at": iso(row.created_at), "expires_at": iso(row.expires_at),
            "used_at": iso(row.used_at), "device_name": row.used_device_name, "platform": row.used_platform,
            "revoked_reason": row.revoked_reason, "email_to": row.email_to, "email_status": row.email_status,
            "email_error": row.email_error, "email_sent_at": iso(row.email_sent_at)}


def latest_enrollment(db: Session, user_id: int) -> MobileEnrollment | None:
    return (db.query(MobileEnrollment).filter(MobileEnrollment.app_user_id == user_id)
            .order_by(MobileEnrollment.created_at.desc(), MobileEnrollment.id.desc()).first())


def create_enrollment(db: Session, user: AppUser, actor: AppUser | None) -> tuple[MobileEnrollment, str]:
    if user.role != Role.EMPLOYEE:
        raise HTTPException(409, "Solo las cuentas de empleado usan la app móvil.")
    if not user.active:
        raise HTTPException(409, "La cuenta del empleado está suspendida. Reactívala antes de invitarlo a la app.")
    if not public_url():
        raise HTTPException(409, "Primero configura la dirección para la app en Sistema → Red y acceso remoto.")
    revoke_pending(db, user.id, "replaced")
    code = new_code()
    row = MobileEnrollment(app_user_id=user.id, code_hash=code_hash(code), created_by=actor.id if actor else None,
                           expires_at=_now() + timedelta(hours=settings.mobile_invite_hours))
    db.add(row)
    db.flush()
    return row, code


# ------------------------------------------------------------------ e-mail
def _local_time(value: datetime) -> str:
    try:
        zone = ZoneInfo(settings.app_timezone)
    except Exception:  # noqa: BLE001
        zone = timezone.utc
    local = _aware(value).astimezone(zone)
    months = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre",
              "noviembre", "diciembre"]
    return f"{local.day} de {months[local.month - 1]} de {local.year} a las {local:%H:%M}"


def build_email(db: Session, user: AppUser, code: str, expires_at: datetime) -> tuple[str, str, str, bytes]:
    """Returns (subject, plain text, html, qr png)."""
    company = _company(db) or "tu empresa"
    link = activation_link(code)
    base = public_url()
    android = settings.mobile_android_url or f"{base}/app/android"
    ios = settings.mobile_ios_url
    expires = _local_time(expires_at)
    subject = f"Activa tu app de asistencia · {company}"
    text_body = (
        f"Hola, {user.full_name}:\n\n"
        f"{company} te dio acceso a la app CANE-IT Asistencia para registrar tus entradas y salidas desde tu celular.\n\n"
        f"1. Instala la app:\n   Android: {android}\n" + (f"   iPhone: {ios}\n" if ios else "") +
        f"2. Abre la app y escanea el código QR de este correo.\n"
        f"   Si estás leyendo este correo en tu celular, abre este enlace para activarlo ahí mismo:\n   {link}\n\n"
        f"Si no puedes escanear, en la app elige «Escribir el código» y captura:\n"
        f"   Dirección: {server_label()}\n   Código: {display_code(code)}\n\n"
        f"El código vence el {expires} y solo se puede usar una vez, en un solo teléfono.\n"
        f"No lo compartas: quien lo use podría registrar asistencia a tu nombre.\n"
        f"Si no esperabas este correo, avisa a tu administrador.\n"
    )
    e = html.escape
    store_buttons = (f'<a href="{e(android)}" style="display:inline-block;margin:4px 8px 4px 0;padding:10px 16px;'
                     f'border-radius:8px;background:#eef3fd;color:#1f4fb8;text-decoration:none;font-weight:600">Descargar para Android</a>')
    if ios:
        store_buttons += (f'<a href="{e(ios)}" style="display:inline-block;margin:4px 8px 4px 0;padding:10px 16px;'
                          f'border-radius:8px;background:#eef3fd;color:#1f4fb8;text-decoration:none;font-weight:600">Descargar para iPhone</a>')
    html_body = f"""<!doctype html><html lang="es"><body style="margin:0;padding:0;background:#f3f5f9;font-family:Segoe UI,Roboto,Arial,sans-serif;color:#1d2433">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:#f3f5f9;padding:24px 12px"><tr><td align="center">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="max-width:560px;background:#ffffff;border-radius:14px;padding:28px">
<tr><td>
<p style="margin:0 0 4px;font-size:13px;color:#5b6478;text-transform:uppercase;letter-spacing:.06em">{e(company)}</p>
<h1 style="margin:0 0 16px;font-size:22px">Activa tu app de asistencia</h1>
<p style="margin:0 0 16px;font-size:15px;line-height:1.5">Hola, {e(user.full_name)}. Ya puedes registrar tus entradas y salidas desde tu celular con la app <b>CANE-IT Asistencia</b>.</p>
<p style="margin:0 0 6px;font-size:15px"><b>1.</b> Instala la app:</p>
<p style="margin:0 0 16px">{store_buttons}</p>
<p style="margin:0 0 10px;font-size:15px"><b>2.</b> Abre la app y escanea este código:</p>
<p style="margin:0 0 16px;text-align:center"><img src="cid:qr-activacion" width="240" height="240" alt="Código QR de activación" style="border:1px solid #e3e7ef;border-radius:10px"></p>
<p style="margin:0 0 8px;font-size:15px">¿Estás leyendo este correo en tu celular? Toca el botón para activarlo ahí mismo:</p>
<p style="margin:0 0 20px;text-align:center"><a href="{e(link)}" style="display:inline-block;padding:14px 26px;border-radius:10px;background:#2e6be6;color:#ffffff;text-decoration:none;font-weight:700;font-size:16px">Activar en este teléfono</a></p>
<p style="margin:0 0 6px;font-size:13px;color:#5b6478">¿No puedes escanear? En la app elige «Escribir el código»:</p>
<p style="margin:0 0 20px;font-size:14px;background:#f6f8fb;border-radius:8px;padding:10px 12px">Dirección: <b>{e(server_label())}</b><br>Código: <b style="font-family:Consolas,Menlo,monospace;letter-spacing:.04em">{e(display_code(code))}</b></p>
<p style="margin:0;font-size:13px;color:#5b6478;line-height:1.5">El código vence el {e(expires)} y solo funciona una vez, en un solo teléfono. No lo compartas: quien lo use podría registrar asistencia a tu nombre. Si no esperabas este correo, avisa a tu administrador.</p>
</td></tr></table>
<p style="font-size:12px;color:#8a93a6;margin:14px 0 0">CANE-IT Attendance Hub</p>
</td></tr></table></body></html>"""
    return subject, text_body, html_body, qr_png(link)


def _send_invitation_sync(to: str, subject: str, text_body: str, html_body: str, png: bytes) -> None:
    import smtplib
    import ssl
    from email.message import EmailMessage
    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = settings.smtp_from or settings.smtp_username
    message["To"] = to
    message.set_content(text_body)
    message.add_alternative(html_body, subtype="html")
    message.get_payload()[1].add_related(png, maintype="image", subtype="png", cid="<qr-activacion>",
                                         filename="activacion.png")
    context = ssl.create_default_context()
    if settings.smtp_port == 465:
        with smtplib.SMTP_SSL(settings.smtp_host, settings.smtp_port, context=context, timeout=20) as smtp:
            if settings.smtp_username:
                smtp.login(settings.smtp_username, settings.smtp_password)
            smtp.send_message(message)
        return
    with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=20) as smtp:
        if settings.smtp_starttls:
            smtp.starttls(context=context)
        if settings.smtp_username:
            smtp.login(settings.smtp_username, settings.smtp_password)
        smtp.send_message(message)


SEND = _send_invitation_sync  # replaced in tests


async def email_invitation(db: Session, row: MobileEnrollment, user: AppUser, code: str, to: str | None) -> None:
    import asyncio
    from app.notify import smtp_configured
    row.email_to = to
    if not to:
        row.email_status, row.email_error = "no_email", "El empleado no tiene correo en BioStar X ni en CANE-IT."
        return
    if not smtp_configured():
        row.email_status, row.email_error = "smtp_not_configured", "El envío de correo no está configurado (Sistema → Respaldos y alertas)."
        return
    subject, text_body, html_body, png = build_email(db, user, code, row.expires_at)
    try:
        await asyncio.to_thread(SEND, to, subject, text_body, html_body, png)
        row.email_status, row.email_error, row.email_sent_at = "sent", None, _now()
    except Exception as exc:  # noqa: BLE001
        LOGGER.warning("No se pudo enviar la invitación a la app: %s", exc)
        row.email_status, row.email_error = "failed", f"{type(exc).__name__}: {str(exc)[:240]}"


async def invite(db: Session, user: AppUser, actor: AppUser | None, *, send_email: bool, email: str | None = None) -> dict:
    row, code = create_enrollment(db, user, actor)
    if send_email:
        await email_invitation(db, row, user, code, (email or "").strip() or employee_email(db, user))
    audit(db, actor.id if actor else None, "mobile.invitation_created", "app_user", str(user.id),
          f"vence={_aware(row.expires_at).isoformat()}; correo={row.email_status}; destino={row.email_to or '-'}")
    db.commit()
    link = activation_link(code)
    return {"invitation": enrollment_status(row), "link": link, "code": display_code(code), "server": server_label(),
            "qr_svg": qr_svg(link), "expires_local": _local_time(row.expires_at)}


# ------------------------------------------------------------------ throttling
def _caller_ip(request: Request) -> str:
    from app.observability import CLIENT_IP
    return CLIENT_IP.get() or (request.client.host if request.client else "unknown")


def _prune(window: deque, now: float) -> None:
    while window and now - window[0] > FAIL_WINDOW_SECONDS:
        window.popleft()


def _network_key(ip: str) -> str:
    import ipaddress
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return "net:" + ip
    prefix = 24 if addr.version == 4 else 48
    return "net:" + str(ipaddress.ip_network(f"{addr}/{prefix}", strict=False))


def _check_throttle(request: Request) -> None:
    now = _now().timestamp()
    ip = _caller_ip(request)
    ip_window = _FAILURES.setdefault(ip, deque())
    net_window = _FAILURES.setdefault(_network_key(ip), deque())
    _prune(ip_window, now)
    _prune(net_window, now)
    if len(ip_window) >= FAIL_LIMIT_PER_IP or len(net_window) >= FAIL_LIMIT_PER_NETWORK:
        raise HTTPException(429, "Demasiados códigos incorrectos. Espera 15 minutos e inténtalo de nuevo.")


def _register_failure(request: Request) -> None:
    now = _now().timestamp()
    ip = _caller_ip(request)
    _FAILURES.setdefault(ip, deque()).append(now)
    _FAILURES.setdefault(_network_key(ip), deque()).append(now)
    _GLOBAL_FAILURES.append(now)
    _prune(_GLOBAL_FAILURES, now)
    if len(_GLOBAL_FAILURES) >= FAIL_ALERT_GLOBAL and (not _ALERTED_AT or now - _ALERTED_AT[-1] > FAIL_WINDOW_SECONDS):
        _ALERTED_AT[:] = [now]
        logging.getLogger("caneit.security").warning(
            "Muchos códigos de activación incorrectos en 15 minutos (%s). Revise si alguien está probando códigos.",
            len(_GLOBAL_FAILURES))
    if len(_FAILURES) > 5000:
        for key in [k for k, w in _FAILURES.items() if not w or now - w[-1] > FAIL_WINDOW_SECONDS]:
            _FAILURES.pop(key, None)


# ------------------------------------------------------------------ public endpoints (the app)
class CodeIn(BaseModel):
    code: str = Field(min_length=10, max_length=60)


class ActivateIn(CodeIn):
    device_id: str = Field(min_length=16, max_length=160, pattern=r"^[A-Za-z0-9_.:-]+$")
    device_name: str | None = Field(default=None, max_length=160)
    platform: str | None = Field(default=None, pattern=r"^(android|ios)$")
    app_version: str | None = Field(default=None, max_length=40)
    # 0.9.2: public half of the phone's hardware key (app 1.1.0+). See app.device_keys.
    device_key: str | None = Field(default=None, min_length=80, max_length=400)
    device_key_kind: str | None = Field(default=None, pattern=r"^(android-keystore|android-strongbox|ios-secure-enclave)$")


GENERIC_INVALID = "El código no es válido. Revisa que esté completo o pide uno nuevo a tu administrador."


def _lookup(db: Session, request: Request, raw: str) -> MobileEnrollment:
    _check_throttle(request)
    code = normalize_code(raw)
    row = db.query(MobileEnrollment).filter(MobileEnrollment.code_hash == code_hash(code)).first() if code else None
    if row is None:
        _register_failure(request)
        raise HTTPException(404, GENERIC_INVALID)
    act_as(db, row.tenant_id)
    return row


def _ensure_usable(row: MobileEnrollment, user: AppUser | None) -> None:
    if row.revoked_at:
        raise HTTPException(410, "Este código fue reemplazado por uno más reciente o cancelado. Usa el último que recibiste.")
    if row.used_at:
        raise HTTPException(410, "Este código ya se usó para activar un teléfono. Si necesitas activar otro, pide un código nuevo.")
    if _aware(row.expires_at) <= _now():
        raise HTTPException(410, "Este código venció. Pide uno nuevo a tu administrador.")
    if not user or not user.active or user.role != Role.EMPLOYEE:
        raise HTTPException(403, "La cuenta está suspendida. Consulta a tu administrador.")


@router.get("/api/mobile/v1/hello")
def hello(request: Request, probe: str | None = None, db: Session = Depends(get_db)):
    """Public: lets the app (and the panel's «Probar») confirm it reached a CANE-IT Attendance Hub."""
    from app.mobile_api import rate_limit
    rate_limit(request)
    from app.netpolicy import _public_client
    body = {"service": "caneit-attendance-hub", "api": 1, "min_app_version": MIN_APP_VERSION, "company": _company(db),
            "server_time": _now().isoformat()}
    if not _public_client(request):
        body["version"] = licensing.APP_VERSION  # 0.9.1: the version is not announced to the internet
    if probe and 8 <= len(probe) <= 80:
        body["probe"] = hmac.new(settings.secret_key.encode(), ("probe:" + probe).encode(), hashlib.sha256).hexdigest()[:32]
    return body


@router.post("/api/mobile/v1/enroll/preview")
def enroll_preview(payload: CodeIn, request: Request, db: Session = Depends(get_db)):
    from app.mobile_api import rate_limit
    rate_limit(request)
    row = _lookup(db, request, payload.code)
    user = db.get(AppUser, row.app_user_id)
    _ensure_usable(row, user)
    from app.setup_wizard import branding
    brand = branding(db)  # the employee's company, not the platform's
    return {"full_name": user.full_name, "company": _company(db), "expires_at": _aware(row.expires_at).isoformat(),
            "has_logo": brand["has_logo"], "logo_url": brand["logo_url"], "primary_color": brand["primary_color"]}


async def notify_activation(to: str, full_name: str, device: str, when: str) -> None:
    """0.9.1: the employee learns that a phone was activated with their code (someone else could have used it)."""
    try:
        from app.notify import send_email, smtp_configured
        if smtp_configured():
            await send_email("CANE-IT Asistencia · Se activó un teléfono",
                             f"Hola, {full_name}:\n\nTu código de activación se usó el {when} en el teléfono «{device}». "
                             "Desde ahora ese teléfono puede registrar tu asistencia y cualquier teléfono anterior quedó "
                             "desactivado.\n\nSi no fuiste tú, avisa de inmediato a tu administrador para que lo desactive.\n",
                             to=to)
    except Exception as exc:  # noqa: BLE001
        logging.getLogger("caneit.mobile").warning("No se pudo enviar el aviso de activación: %s", exc)


@router.post("/api/mobile/v1/enroll/activate")
def enroll_activate(payload: ActivateIn, request: Request, background: BackgroundTasks, db: Session = Depends(get_db)):
    from app.mobile_api import _issue, _profile, rate_limit
    rate_limit(request)
    device_key = None
    if payload.device_key:
        from app.device_keys import DeviceKeyError, normalize_public_key
        try:
            device_key = normalize_public_key(payload.device_key)
        except DeviceKeyError as exc:
            raise HTTPException(422, str(exc))
    row = _lookup(db, request, payload.code)
    user = db.get(AppUser, row.app_user_id)
    now = _now()
    retry = (row.used_at is not None and row.revoked_at is None and row.used_device_id == payload.device_id
             and now - _aware(row.used_at) <= RETRY_WINDOW)
    if retry:
        # The phone never got the first answer (bad signal): close that session and issue a new one.
        if not user or not user.active:
            raise HTTPException(403, "La cuenta está suspendida. Consulta a tu administrador.")
        previous = db.get(MobileSession, row.session_id) if row.session_id else None
        if previous and previous.revoked_at is None:
            previous.revoked_at, previous.revoked_reason = now, "activation_retried"
    else:
        _ensure_usable(row, user)
        claimed = (db.query(MobileEnrollment)
                   .filter(MobileEnrollment.id == row.id, MobileEnrollment.used_at.is_(None), MobileEnrollment.revoked_at.is_(None))
                   .update({MobileEnrollment.used_at: now, MobileEnrollment.used_device_id: payload.device_id,
                            MobileEnrollment.used_device_name: (payload.device_name or "")[:160] or None,
                            MobileEnrollment.used_platform: payload.platform}, synchronize_session=False))
        if claimed != 1:
            db.rollback()
            raise HTTPException(410, "Este código ya se usó para activar un teléfono. Si necesitas activar otro, pide un código nuevo.")
        # One phone per employee: the new phone replaces any earlier one.
        for old in db.query(MobileSession).filter(MobileSession.app_user_id == user.id, MobileSession.revoked_at.is_(None)).all():
            old.revoked_at, old.revoked_reason = now, "replaced_by_activation"
        revoke_pending(db, user.id, "activated_other")
    session = MobileSession(app_user_id=user.id, device_id=payload.device_id, device_name=(payload.device_name or "")[:160] or None,
                            platform=payload.platform, refresh_token_hash=secrets.token_hex(32), expires_at=now,
                            app_version=payload.app_version, enrollment_id=row.id, device_key=device_key,
                            device_key_kind=payload.device_key_kind if device_key else None, device_key_at=now if device_key else None)
    db.add(session)
    db.flush()
    tokens = _issue(db, user, session)
    db.query(MobileEnrollment).filter(MobileEnrollment.id == row.id).update({MobileEnrollment.session_id: session.id},
                                                                            synchronize_session=False)
    audit(db, user.id, "mobile.activation_retried" if retry else "mobile.activated", "mobile_session", str(session.id),
          f"platform={payload.platform}; device={(payload.device_name or '')[:60]}; app={payload.app_version or '-'}")
    db.commit()
    if not retry:
        to = row.email_to or employee_email(db, user)
        if to:
            background.add_task(notify_activation, to, user.full_name, (payload.device_name or "sin nombre")[:60],
                                _local_time(now))
    return {**tokens, "profile": _profile(db, user, session)}


# ------------------------------------------------------------------ admin endpoints
class InviteIn(BaseModel):
    send_email: bool = True
    email: str | None = Field(default=None, max_length=200, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _target(db: Session, staff: AppUser, app_user_id: int) -> AppUser:
    user = db.get(AppUser, app_user_id)
    if not user or user.role != Role.EMPLOYEE:
        raise HTTPException(404, "Empleado no encontrado.")
    ensure_in_scope(db, staff, user.biostar_user_id, manage=True)
    return user


@router.post("/api/admin/mobile/users/{app_user_id}/invitation", status_code=201)
async def admin_invite(app_user_id: int, payload: InviteIn, staff: AppUser = Depends(require_perm("employees.edit")),
                       db: Session = Depends(get_db)):
    user = _target(db, staff, app_user_id)
    return await invite(db, user, staff, send_email=payload.send_email, email=payload.email)


@router.get("/api/admin/mobile/users/{app_user_id}/invitation")
def admin_invitation_status(app_user_id: int, staff: AppUser = Depends(require_perm("employees.view")), db: Session = Depends(get_db)):
    user = _target(db, staff, app_user_id)
    now = _now()
    devices = [{"session_id": s.id, "device_name": s.device_name, "platform": s.platform, "app_version": s.app_version,
                "created_at": _aware(s.created_at).isoformat(), "last_used_at": _aware(s.last_used_at).isoformat()}
               for s in db.query(MobileSession).filter(MobileSession.app_user_id == user.id, MobileSession.revoked_at.is_(None)).all()
               if _aware(s.expires_at) > now]
    return {"invitation": enrollment_status(latest_enrollment(db, user.id)), "devices": devices,
            "email": employee_email(db, user), "public_url": public_url()}


@router.delete("/api/admin/mobile/users/{app_user_id}/invitation")
def admin_cancel_invitation(app_user_id: int, staff: AppUser = Depends(require_perm("employees.edit")), db: Session = Depends(get_db)):
    user = _target(db, staff, app_user_id)
    cancelled = revoke_pending(db, user.id, "cancelled")
    audit(db, staff.id, "mobile.invitation_cancelled", "app_user", str(user.id), f"cancelados={cancelled}")
    db.commit()
    return {"cancelled": cancelled}


# ------------------------------------------------------------------ address test (panel)
class AddressTestIn(BaseModel):
    url: str | None = Field(default=None, max_length=200)


async def probe_address(url: str) -> dict:
    """Calls /api/mobile/v1/hello on the public address and checks that the answer comes from this very server."""
    import ssl
    import httpx
    from app import tls
    nonce = secrets.token_hex(12)
    expected = hmac.new(settings.secret_key.encode(), ("probe:" + nonce).encode(), hashlib.sha256).hexdigest()[:32]
    pin = tls_pin()
    if pin:
        # Same rule the app applies: only this server's public key is accepted.
        context = ssl.create_default_context()
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        verify: object = context
    else:
        verify = True
    try:
        async with httpx.AsyncClient(timeout=12, verify=verify, follow_redirects=False) as client:
            async with client.stream("GET", f"{url}/api/mobile/v1/hello", params={"probe": nonce}) as response:
                presented = None
                if pin:
                    stream = response.extensions.get("network_stream")
                    ssl_object = stream.get_extra_info("ssl_object") if stream else None
                    der = ssl_object.getpeercert(binary_form=True) if ssl_object else None
                    if der:
                        from cryptography import x509
                        from cryptography.hazmat.primitives import serialization
                        cert = x509.load_der_x509_certificate(der)
                        spki = cert.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
                        presented = base64.b64encode(hashlib.sha256(spki).digest()).decode()
                await response.aread()
    except httpx.ConnectTimeout:
        return {"ok": False, "detail": "Tiempo agotado: nadie respondió en esa dirección. Revisa el túnel o el reenvío de puertos."}
    except httpx.ConnectError as exc:
        text_value = str(exc)
        if "CERTIFICATE_VERIFY_FAILED" in text_value or "certificate" in text_value.lower():
            return {"ok": False, "detail": "La dirección respondió con un certificado que un celular no aceptaría. "
                                           "Con Cloudflare Tunnel el certificado es automático; revisa que el dominio apunte al túnel."}
        return {"ok": False, "detail": f"No se pudo conectar: {text_value[:200]}"}
    except httpx.HTTPError as exc:
        return {"ok": False, "detail": f"No se pudo conectar: {type(exc).__name__}: {str(exc)[:200]}"}
    if pin and presented and presented != pin:
        return {"ok": False, "detail": "Esa dirección presenta otro certificado, no el de este servidor."}
    if response.status_code != 200:
        hint = " Activa «Por internet solo la app» o revisa la ruta del túnel." if response.status_code == 404 else ""
        return {"ok": False, "detail": f"La dirección respondió con el código HTTP {response.status_code}.{hint}"}
    try:
        data = response.json()
    except ValueError:
        return {"ok": False, "detail": "La dirección respondió, pero no es CANE-IT Attendance Hub."}
    if data.get("service") != "caneit-attendance-hub":
        return {"ok": False, "detail": "La dirección respondió, pero no es CANE-IT Attendance Hub."}
    if not hmac.compare_digest(str(data.get("probe", "")), expected):
        return {"ok": False, "detail": "La dirección lleva a otro servidor CANE-IT, no a este."}
    return {"ok": True, "detail": "Los celulares pueden llegar a este servidor por esa dirección.", "pinned": bool(pin),
            "version": data.get("version")}


@router.post("/api/admin/system/mobile-address/test")
async def admin_test_address(payload: AddressTestIn, _: AppUser = Depends(require_perm("system.edit"))):
    from app.config import normalize_public_url
    raw = (payload.url or settings.mobile_public_url or "").strip()
    if not raw:
        raise HTTPException(422, "Escribe la dirección para la app.")
    try:
        url = normalize_public_url(raw)
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    result = await probe_address(url)
    result["url"] = url
    return result


@router.get("/api/admin/system/mobile-address")
def admin_address_info(_: AppUser = Depends(require_perm("system.view"))):
    from app import tls
    try:
        self_signed = tls.active_is_self_signed()
        pin = tls.spki_pin()
    except Exception:  # noqa: BLE001
        self_signed, pin = True, None
    return {"public_url": public_url(), "mode": settings.mobile_connection_mode, "self_signed": self_signed,
            "pin": pin if settings.mobile_connection_mode != "tunnel" and self_signed else None,
            "origin_url": f"http://localhost:{settings.local_http_port}", "app_only": settings.mobile_tunnel_app_only,
            "invite_hours": settings.mobile_invite_hours}

"""0.9.1 · fixes from the security audit of 0.9.0.

Each test reproduces the attack that worked (or could have worked) before the fix: the tunnel exposing the panel,
the panel answering a public IP, sensitive actions without re-authentication, tokens crossing between the phone and
the panel, a stranger locking an administrator out, the TOTP reset from the internet, CSV formulas, the seat limit
and the local certificate authority.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

import jwt
import pyotp
import pytest
from cryptography import x509
from fastapi.testclient import TestClient

from app import account, licensing, main, mobile_enroll
from app.config import settings
from app.db import SessionLocal
from app.models import AppUser, MobileAccessPolicy, Role
from app.reports import csv_safe
from app.security import hash_password
from app.server import LocalListener

PASS = "Prueba-Segura-2026!"
CF = {"cf-ray": "8abc-QRO", "cf-connecting-ip": "201.0.0.9", "cf-visitor": '{"scheme":"https"}'}


def _h(token):
    return {"Authorization": f"Bearer {token}"}


def _user(role=Role.ADMIN, totp=False, email=None):
    name = f"seg{uuid4().hex[:8]}"
    secret = pyotp.random_base32() if totp else None
    with SessionLocal() as db:
        user = AppUser(username=name, full_name="Persona Prueba", password_hash=hash_password(PASS), role=role, active=True,
                       email=email, totp_secret=secret, totp_enabled=bool(totp))
        db.add(user)
        db.commit()
        return name, user.id, secret


@pytest.fixture()
def client():
    main.FAILED_LOGINS.clear()
    account._PAIR_FAILURES.clear()
    account._PAIR_LOCKS.clear()
    with TestClient(main.app) as c:
        yield c
    account._PAIR_FAILURES.clear()
    account._PAIR_LOCKS.clear()


def _login(client, name):
    response = client.post("/api/auth/login", json={"username": name, "password": PASS})
    assert response.status_code == 200, response.text
    return response.json()["access_token"]


# ------------------------------------------------------------------ A1 · tunnel detected by the listener
def test_tunnel_is_detected_by_the_listener_even_after_uvicorn_rewrote_the_ip(monkeypatch):
    """On the 8780 listener uvicorn replaces the client with the X-Forwarded-For address (a public IP). 0.9.0 then
    believed the request came from the internet directly and only checked panel exposure, not «solo la app»."""
    monkeypatch.setattr(settings, "mobile_tunnel_app_only", True)
    monkeypatch.setattr(settings, "panel_allow_internet", True)  # even with the panel allowed, app-only wins
    with TestClient(LocalListener(main.app), client=("201.0.0.9", 41000)) as tunnel:
        headers = {**CF, "x-forwarded-for": "201.0.0.9"}
        assert tunnel.get("/api/admin/users", headers=headers).status_code == 404
        assert tunnel.get("/api/setup/status", headers=headers).status_code == 404
        assert tunnel.get("/", headers=headers).status_code == 404
        assert tunnel.get("/api/mobile/v1/hello", headers=headers).status_code == 200
        assert tunnel.get("/activar", headers=headers).status_code == 200


def test_tunnel_app_only_is_the_default():
    from app.config import Settings
    fresh = Settings()
    assert fresh.mobile_tunnel_app_only is True and fresh.panel_allow_internet is False
    assert fresh.mobile_password_login is False and fresh.mobile_invite_hours == 24


# ------------------------------------------------------------------ A3 · the panel only answers the local network
@pytest.mark.parametrize("ip,blocked", [("200.33.12.7", True), ("8.8.8.8", True), ("192.168.1.40", False),
                                        ("10.0.0.5", False), ("172.20.1.9", False), ("100.64.3.3", False)])
def test_panel_answers_only_private_addresses(monkeypatch, ip, blocked):
    monkeypatch.setattr(settings, "panel_allow_internet", False)
    with TestClient(main.app, client=(ip, 51000)) as c:
        status = c.get("/api/admin/users").status_code
        assert (status == 404) is blocked
        # The phone API always answers (it has its own authentication).
        assert c.get("/api/mobile/v1/hello").status_code == 200


def test_public_status_pages_do_not_leak_details(monkeypatch):
    monkeypatch.setattr(settings, "panel_allow_internet", True)  # even when the panel is published
    with TestClient(main.app, client=("200.33.12.7", 51000)) as c:
        status = c.get("/api/setup/status").json()
        assert set(status) <= {"admin_exists", "completed", "local_request", "https_port"}
        assert c.get("/api/health").json() == {"status": "ok"}
        assert "version" not in c.get("/api/mobile/v1/hello").json()
        assert c.get("/caneit-ca.crt").status_code == 404


# ------------------------------------------------------------------ confirmation of sensitive actions
def test_sensitive_actions_require_a_fresh_confirmation(client, monkeypatch):
    monkeypatch.setattr(settings, "confirm_sensitive_actions", True)
    name, _, secret = _user(totp=True)
    response = client.post("/api/auth/login", json={"username": name, "password": PASS})
    body = response.json()
    if "access_token" not in body:  # two-step sign in
        body = client.post("/api/auth/login/mfa", json={"mfa_token": body["mfa_token"], "code": pyotp.TOTP(secret).now()}).json()
    admin = _h(body["access_token"])
    new_user = {"username": f"nuevo{uuid4().hex[:6]}", "full_name": "Nueva Persona", "role": "supervisor"}
    blocked = client.post("/api/admin/users", headers=admin, json=new_user)
    assert blocked.status_code == 428
    assert client.put("/api/admin/system/settings/backups", headers=admin, json={}).status_code == 428
    # Password alone is not enough when the account has two steps.
    assert client.post("/api/account/confirm", headers=admin, json={"current_password": PASS}).status_code == 422
    assert client.post("/api/account/confirm", headers=admin, json={"current_password": "otra-cosa"}).status_code in (400, 401, 422)
    # (the code used to sign in can't be reused: take the next one)
    next_code = pyotp.TOTP(secret).at(datetime.now(timezone.utc) + timedelta(seconds=30))
    confirm = client.post("/api/account/confirm", headers=admin,
                          json={"current_password": PASS, "code": next_code}).json()["confirm_token"]
    allowed = client.post("/api/admin/users", headers={**admin, "X-CANEIT-Confirm": confirm}, json=new_user)
    assert allowed.status_code != 428
    # Another user's confirmation does not count.
    other, _, _ = _user()
    other_token = _h(_login(client, other))
    assert client.post("/api/admin/users", headers={**other_token, "X-CANEIT-Confirm": confirm}, json=new_user).status_code == 428


def test_confirmation_token_is_not_a_session_token(client):
    from app.security import create_confirm_token
    _, user_id, _ = _user()
    with SessionLocal() as db:
        token = create_confirm_token(db.get(AppUser, user_id))
    assert client.get("/api/auth/me", headers=_h(token)).status_code == 401


def test_program_update_only_from_the_server(monkeypatch):
    name, _, _ = _user()
    with TestClient(main.app, client=("192.168.1.40", 51000)) as lan:
        admin = _h(_login(lan, name))
        response = lan.post("/api/admin/system/update", headers=admin, files={"file": ("x.exe", b"MZ", "application/octet-stream")})
        assert response.status_code == 403


# ------------------------------------------------------------------ tokens
def test_phone_token_does_not_open_the_panel(client):
    _, user_id, _ = _user()
    now = datetime.now(timezone.utc)
    phone = jwt.encode({"sub": str(user_id), "role": "admin", "sid": 1, "typ": "mobile", "tv": 0, "gen": 1, "iat": now,
                        "exp": now + timedelta(minutes=10)}, settings.secret_key, algorithm="HS256")
    assert client.get("/api/auth/me", headers=_h(phone)).status_code == 401
    assert client.get("/api/admin/users", headers=_h(phone)).status_code == 401


def test_panel_token_does_not_work_in_the_phone_api(client):
    name, _, _ = _user()
    token = _login(client, name)
    assert client.get("/api/mobile/v1/me", headers=_h(token)).status_code == 401


def test_logout_revokes_the_token(client):
    name, _, _ = _user()
    token = _login(client, name)
    assert client.get("/api/auth/me", headers=_h(token)).status_code == 200
    assert client.post("/api/auth/logout", headers=_h(token)).status_code == 200
    assert client.get("/api/auth/me", headers=_h(token)).status_code == 401


# ------------------------------------------------------------------ lockout by user + IP
def test_failed_logins_from_one_address_do_not_lock_out_another(monkeypatch):
    name, _, _ = _user()
    account._PAIR_FAILURES.clear()
    account._PAIR_LOCKS.clear()
    main.FAILED_LOGINS.clear()
    with TestClient(main.app, client=("192.168.50.66", 40000)) as attacker:
        for _ in range(settings.login_max_attempts + 2):
            attacker.post("/api/auth/login", json={"username": name, "password": "incorrecta-123"})
        assert attacker.post("/api/auth/login", json={"username": name, "password": PASS}).status_code in (401, 423, 429)
    main.FAILED_LOGINS.clear()
    with TestClient(main.app, client=("192.168.1.20", 40000)) as owner:
        assert owner.post("/api/auth/login", json={"username": name, "password": PASS}).status_code == 200
    with SessionLocal() as db:
        from app.models import AuditLog
        assert db.query(AuditLog).filter(AuditLog.action == "auth.locked_ip").count() >= 1


# ------------------------------------------------------------------ password reset
def test_totp_reset_only_from_the_server(monkeypatch):
    name, _, secret = _user(totp=True)
    with TestClient(main.app, client=("192.168.1.40", 51000)) as lan:
        response = lan.post("/api/auth/reset/totp", json={"username": name, "code": pyotp.TOTP(secret).now(),
                                                          "new_password": "Otra-Frase-Larga-2026!"})
        assert response.status_code == 403
    with TestClient(main.app) as local:
        response = local.post("/api/auth/reset/totp", json={"username": name, "code": pyotp.TOTP(secret).now(),
                                                            "new_password": "Otra-Frase-Larga-2026!"})
        assert response.status_code == 200, response.text


def test_email_reset_link_needs_the_second_factor(client, monkeypatch):
    name, user_id, secret = _user(totp=True, email="persona@ejemplo.mx")
    import secrets
    from app.models import PasswordResetToken
    token = secrets.token_urlsafe(32)
    with SessionLocal() as db:
        db.add(PasswordResetToken(app_user_id=user_id, token_hash=account._token_hash(token),
                                  expires_at=datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(minutes=30)))
        db.commit()
    body = {"token": token, "new_password": "Otra-Frase-Larga-2026!"}
    assert client.post("/api/auth/reset/email/confirm", json=body).status_code in (401, 422)
    body["code"] = pyotp.TOTP(secret).now()
    assert client.post("/api/auth/reset/email/confirm", json=body).status_code == 200


# ------------------------------------------------------------------ data
def test_csv_cells_cannot_become_formulas():
    assert csv_safe("=HYPERLINK(\"http://x\")") == "'=HYPERLINK(\"http://x\")"
    assert csv_safe("+52 614") == "'+52 614" and csv_safe("@SUM(A1)") == "'@SUM(A1)" and csv_safe("-1") == "'-1"
    assert csv_safe("María") == "María" and csv_safe(7) == 7 and csv_safe(None) is None


def test_seat_limit_applies_when_punching():
    ids = []
    with SessionLocal() as db:
        for i in range(3):
            user = AppUser(username=f"emp{uuid4().hex[:8]}", full_name=f"Empleado {i}", password_hash="x", role=Role.EMPLOYEE,
                           active=True)
            db.add(user)
            db.flush()
            db.add(MobileAccessPolicy(app_user_id=user.id, enabled=True))
            ids.append(user.id)
        db.commit()
        enabled = db.query(MobileAccessPolicy).filter(MobileAccessPolicy.enabled.is_(True)).count()
        first = [row[0] for row in db.query(MobileAccessPolicy.app_user_id).join(AppUser, AppUser.id == MobileAccessPolicy.app_user_id)
                 .filter(MobileAccessPolicy.enabled.is_(True), AppUser.active.is_(True), AppUser.role == Role.EMPLOYEE)
                 .order_by(MobileAccessPolicy.id).all()]
        status = SimpleNamespace(seats_used=enabled, seats_allowed=len(first) - 1)
        assert licensing.within_seats(db, first[0], status)
        assert not licensing.within_seats(db, first[-1], status)
        assert licensing.within_seats(db, first[-1], SimpleNamespace(seats_used=1, seats_allowed=5))


def test_enrollment_has_no_global_lockout(monkeypatch):
    """0.9.0 stopped every activation after 300 wrong codes from anywhere: a few addresses could block a company."""
    mobile_enroll._FAILURES.clear()
    mobile_enroll._GLOBAL_FAILURES.clear()
    for i in range(40):
        with TestClient(main.app, client=(f"200.{i}.1.1", 40000)) as c:
            for _ in range(mobile_enroll.FAIL_LIMIT_PER_IP):
                c.post("/api/mobile/v1/enroll/preview", json={"code": "2345-6789-ABCD-EFGH-JKLM"})
    with TestClient(main.app, client=("187.9.9.9", 40000)) as honest:
        response = honest.post("/api/mobile/v1/enroll/preview", json={"code": "2345-6789-ABCD-EFGH-JKLM"})
        assert response.status_code == 404  # wrong code, but not 429
    with TestClient(main.app, client=("200.0.1.1", 40000)) as attacker:
        assert attacker.post("/api/mobile/v1/enroll/preview", json={"code": "2345-6789-ABCD-EFGH-JKLM"}).status_code == 429
    mobile_enroll._FAILURES.clear()
    mobile_enroll._GLOBAL_FAILURES.clear()


# ------------------------------------------------------------------ local certificate authority
def test_local_ca_is_constrained_and_keeps_the_pinned_key(tmp_path, monkeypatch):
    from cryptography.hazmat.primitives import serialization
    from app import tls
    monkeypatch.setattr(tls, "data_path", lambda value: tmp_path / value)
    monkeypatch.setattr(tls, "_trust_on_this_server", lambda path: None)
    cert_path, key_path = tls.ensure_self_signed()
    chain = x509.load_pem_x509_certificates(cert_path.read_bytes())
    leaf, ca = chain[0], chain[-1]
    assert leaf.issuer == ca.subject and len(chain) >= 2
    basic = ca.extensions.get_extension_for_class(x509.BasicConstraints).value
    assert basic.ca and basic.path_length == 0
    constraints = ca.extensions.get_extension_for_class(x509.NameConstraints)
    assert constraints.critical and constraints.value.permitted_subtrees
    for entry in leaf.extensions.get_extension_for_class(x509.SubjectAlternativeName).value:
        if isinstance(entry, x509.IPAddress):
            assert not entry.value.is_global
    spki = leaf.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    # Renewal keeps the same key, so phones keep their pin: here the certificate is gone and gets issued again.
    cert_path.unlink()
    cert_path, _ = tls.ensure_self_signed()
    renewed = x509.load_pem_x509_certificates(cert_path.read_bytes())[0]
    assert renewed.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo) == spki


def test_upgrade_from_090_certificate_keeps_the_phone_pin(tmp_path, monkeypatch):
    """0.9.0 had a self-signed certificate that phones pinned by its public key. 0.9.1 re-issues it from the
    local CA with the same key, so activated phones keep working after the update."""
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID
    from app import tls
    monkeypatch.setattr(tls, "data_path", lambda value: tmp_path / value)
    monkeypatch.setattr(tls, "_trust_on_this_server", lambda path: None)
    cert_path, key_path = tls.self_signed_paths()
    cert_path.parent.mkdir(parents=True, exist_ok=True)
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "servidor")])
    now = datetime.now(timezone.utc)
    old = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
           .serial_number(1).not_valid_before(now - timedelta(days=10)).not_valid_after(now + timedelta(days=700))
           .sign(key, hashes.SHA256()))
    cert_path.write_bytes(old.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                           serialization.NoEncryption()))
    tls.ensure_self_signed()
    new = x509.load_pem_x509_certificates(cert_path.read_bytes())[0]
    der = serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    assert new.issuer != new.subject
    assert new.public_key().public_bytes(*der) == key.public_key().public_bytes(*der)

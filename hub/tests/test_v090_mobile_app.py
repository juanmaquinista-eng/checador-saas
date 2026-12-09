"""0.9.0 · native app activation with a one-time QR code, public address and tunnel exposure.

Each behaviour has its negative case: used, expired, replaced and wrong codes; activation retried after a lost
answer; refresh tokens that survive a lost answer but not a copy; the tunnel answering only the phone API.
"""
from __future__ import annotations

import struct
import zlib
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app import licensing, main, mobile_enroll
from app.config import normalize_public_url, settings
from app.db import SessionLocal
from app.models import AppUser, BioStarEmployee, MobileEnrollment, MobileSession, Role
from app.security import hash_password

ADMIN_PASS = "Admin-Seguro-2026!"
PUBLIC = "https://asistencia.ejemplo.mx"


def _h(token):
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture()
def client(monkeypatch):
    monkeypatch.setattr(licensing, "DEMO_SEATS", 10_000)
    monkeypatch.setattr(settings, "privacy_acceptance_required", False)
    monkeypatch.setattr(settings, "mobile_public_url", PUBLIC)
    monkeypatch.setattr(settings, "mobile_connection_mode", "tunnel")
    monkeypatch.setattr(settings, "smtp_host", "smtp.ejemplo.mx")
    monkeypatch.setattr(settings, "smtp_from", "asistencia@ejemplo.mx")
    mobile_enroll._FAILURES.clear()
    mobile_enroll._GLOBAL_FAILURES.clear()
    notices = []

    async def fake_notice(*args):
        notices.append(args)
    monkeypatch.setattr(mobile_enroll, "notify_activation", fake_notice)
    from app import mobile_api
    mobile_api.RATE.clear()
    main.FAILED_LOGINS.clear()
    with TestClient(main.app) as c:
        yield c
    mobile_enroll._FAILURES.clear()
    mobile_enroll._GLOBAL_FAILURES.clear()


@pytest.fixture()
def outbox(monkeypatch):
    sent = []
    monkeypatch.setattr(mobile_enroll, "SEND", lambda to, subject, text, html, png: sent.append(
        {"to": to, "subject": subject, "text": text, "html": html, "png": png}))
    return sent


def _admin(client):
    name = f"jefa{uuid4().hex[:6]}"
    with SessionLocal() as db:
        db.add(AppUser(username=name, full_name="Administradora Prueba", password_hash=hash_password(ADMIN_PASS),
                       role=Role.ADMIN, active=True))
        db.commit()
    return _h(client.post("/api/auth/login", json={"username": name, "password": ADMIN_PASS}).json()["access_token"])


def _employee(client, admin, *, email="persona@ejemplo.mx", send_invitation=True):
    fence = client.post("/api/admin/geofences", headers=admin, json={"name": f"Planta {uuid4().hex[:4]}", "latitude": 28.70,
                                                                     "longitude": -106.10, "radius_m": 100}).json()
    bid = f"Q{uuid4().hex[:8]}"
    with SessionLocal() as db:
        db.add(BioStarEmployee(biostar_user_id=bid, name="María Pérez Soto", email=email, department="Planta"))
        db.commit()
    created = client.post(f"/api/admin/biostar/employees/{bid}/mobile-account", headers=admin, json={
        "username": f"maria.{uuid4().hex[:6]}", "enabled": True, "allowed_punch_types": ["entry", "exit"],
        "allowed_geofence_ids": [fence["id"]], "send_invitation": send_invitation})
    assert created.status_code == 201, created.text
    return created.json(), fence


def _code_from(created):
    return created["invitation"]["code"]


def _activate(client, code, device="phone-0001-abcdefgh", platform="android"):
    return client.post("/api/mobile/v1/enroll/activate", json={"code": code, "device_id": device, "device_name": "Moto G",
                                                               "platform": platform, "app_version": "1.0.0"})


# ------------------------------------------------------------------ address
def test_public_address_is_normalized_and_validated():
    assert normalize_public_url("asistencia.empresa.com/") == "https://asistencia.empresa.com"
    assert normalize_public_url("https://Asistencia.Empresa.com:443") == "https://asistencia.empresa.com"
    assert normalize_public_url("https://200.1.2.3:8443") == "https://200.1.2.3:8443"
    assert normalize_public_url("") == ""
    for bad in ("http://empresa.com", "https://empresa.com/panel", "https://empresa.com/?x=1", "https://u:p@empresa.com"):
        with pytest.raises(ValueError):
            normalize_public_url(bad)


def test_invitation_requires_public_address(client, monkeypatch, outbox):
    admin = _admin(client)
    monkeypatch.setattr(settings, "mobile_public_url", "")
    created, _ = _employee(client, admin)
    assert created["invitation"] is None and "dirección para la app" in created["invitation_skipped"]
    response = client.post(f"/api/admin/mobile/users/{created['id']}/invitation", headers=admin, json={})
    assert response.status_code == 409
    assert outbox == []


# ------------------------------------------------------------------ invitation and e-mail
def test_account_without_password_gets_qr_email(client, outbox):
    admin = _admin(client)
    created, _ = _employee(client, admin)
    inv = created["invitation"]
    assert inv["invitation"]["status"] == "pending" and inv["invitation"]["email_status"] == "sent"
    assert inv["link"].startswith(PUBLIC + "/activar#c=") and "&k=" not in inv["link"]  # tunnel: no pin
    assert inv["qr_svg"].startswith("<svg")
    expires = datetime.fromisoformat(inv["invitation"]["expires_at"])
    assert timedelta(hours=23) < expires - datetime.now(timezone.utc) <= timedelta(hours=24)  # 0.9.1: 24 h by default
    mail = outbox[0]
    assert mail["to"] == "persona@ejemplo.mx"
    assert inv["code"] in mail["text"] and "asistencia.ejemplo.mx" in mail["text"]
    assert 'src="cid:qr-activacion"' in mail["html"] and "Activar en este teléfono" in mail["html"]
    # A real PNG, not SVG: Gmail and Outlook do not show SVG images.
    png = mail["png"]
    assert png.startswith(b"\x89PNG\r\n\x1a\n")
    width, height = struct.unpack(">II", png[16:24])
    assert width == height and width >= 200
    zlib.decompress(png[png.index(b"IDAT") + 4:png.index(b"IEND") - 8])
    # Only the hash is stored.
    with SessionLocal() as db:
        row = db.query(MobileEnrollment).filter(MobileEnrollment.app_user_id == created["id"]).one()
        assert row.code_hash != inv["code"] and inv["code"].replace("-", "") not in row.code_hash
    # The account has no usable password: the phone signs in only with the QR (0.9.1: password sign-in is off).
    with SessionLocal() as db:
        user = db.get(AppUser, created["id"])
        assert client.post("/api/mobile/v1/auth/login", json={"username": user.username, "password": "x" * 12,
                                                               "device_id": "phone-x-12345678"}).status_code == 403


def test_email_problems_are_reported_not_hidden(client, monkeypatch, outbox):
    admin = _admin(client)
    created, _ = _employee(client, admin, email=None)
    assert created["invitation"]["invitation"]["email_status"] == "no_email"
    monkeypatch.setattr(settings, "smtp_host", "")
    again = client.post(f"/api/admin/mobile/users/{created['id']}/invitation", headers=admin, json={"email": "otra@ejemplo.mx"}).json()
    assert again["invitation"]["email_status"] == "smtp_not_configured"

    def boom(*_):
        raise OSError("connection refused")
    monkeypatch.setattr(settings, "smtp_host", "smtp.ejemplo.mx")
    monkeypatch.setattr(mobile_enroll, "SEND", boom)
    failed = client.post(f"/api/admin/mobile/users/{created['id']}/invitation", headers=admin, json={"email": "otra@ejemplo.mx"}).json()
    assert failed["invitation"]["email_status"] == "failed" and "connection refused" in failed["invitation"]["email_error"]
    # The code shown on screen still works even if the e-mail failed.
    assert _activate(client, failed["code"]).status_code == 200


# ------------------------------------------------------------------ activation
def test_preview_activate_once_and_profile(client, outbox):
    admin = _admin(client)
    created, fence = _employee(client, admin)
    code = _code_from(created)
    preview = client.post("/api/mobile/v1/enroll/preview", json={"code": code.lower().replace("-", " ")})
    assert preview.status_code == 200 and preview.json()["full_name"] == "María Pérez Soto"
    activated = _activate(client, code)
    assert activated.status_code == 200, activated.text
    body = activated.json()
    profile = body["profile"]
    assert profile["server"]["url"] == PUBLIC and profile["server"]["tls_pins"] == []
    assert profile["next_allowed"] == ["entry"] and profile["geofences"][0]["id"] == fence["id"]
    assert profile["require_device_auth"] is False  # tests run with it off (conftest); on in production (config default)
    # The same code never works on another phone.
    second = _activate(client, code, device="phone-9999-zzzzzzzz")
    assert second.status_code == 410 and "ya se usó" in second.json()["detail"]
    assert client.post("/api/mobile/v1/enroll/preview", json={"code": code}).status_code == 410
    status = client.get(f"/api/admin/mobile/users/{created['id']}/invitation", headers=admin).json()
    assert status["invitation"]["status"] == "used" and status["devices"][0]["device_name"] == "Moto G"
    # Punch with the activated session; after it, the next allowed action is exit.
    auth = _h(body["access_token"])
    punch = client.post("/api/mobile/v1/punches", headers=auth, json={
        "punch_type": "entry", "latitude": 28.70, "longitude": -106.10, "accuracy_m": 6, "mock_location": False,
        "idempotency_key": f"k-{uuid4().hex}", "device_auth": "biometric"})
    assert punch.status_code == 200, punch.text
    # 0.9.2: the word "biometric" alone proves nothing; without the phone's signature the punch is marked.
    assert "device_auth_missing" in punch.json()["flags"]
    assert client.get("/api/mobile/v1/me", headers=auth).json()["next_allowed"] == ["exit"]
    unconfirmed = client.post("/api/mobile/v1/punches", headers=auth, json={
        "punch_type": "exit", "latitude": 28.70, "longitude": -106.10, "accuracy_m": 6, "mock_location": False,
        "idempotency_key": f"k-{uuid4().hex}", "device_auth": "unavailable"})
    assert unconfirmed.status_code == 200 and "device_auth_missing" in unconfirmed.json()["flags"]


def test_lost_activation_answer_can_be_retried_by_the_same_phone_only(client, outbox):
    admin = _admin(client)
    created, _ = _employee(client, admin)
    code = _code_from(created)
    first = _activate(client, code).json()
    retry = _activate(client, code)
    assert retry.status_code == 200
    assert client.get("/api/mobile/v1/me", headers=_h(first["access_token"])).status_code == 401  # first session closed
    assert client.get("/api/mobile/v1/me", headers=_h(retry.json()["access_token"])).status_code == 200
    with SessionLocal() as db:
        row = db.query(MobileEnrollment).filter(MobileEnrollment.app_user_id == created["id"]).one()
        row.used_at = datetime.now(timezone.utc) - timedelta(minutes=16)
        db.commit()
    assert _activate(client, code).status_code == 410  # the retry window is over


def test_new_code_replaces_old_and_new_phone_replaces_old_phone(client, outbox):
    admin = _admin(client)
    created, _ = _employee(client, admin)
    old_code = _code_from(created)
    phone_a = _activate(client, old_code, device="phone-AAAA-11111111").json()
    new = client.post(f"/api/admin/mobile/users/{created['id']}/invitation", headers=admin, json={"send_email": False}).json()
    newer = client.post(f"/api/admin/mobile/users/{created['id']}/invitation", headers=admin, json={"send_email": False}).json()
    replaced = _activate(client, new["code"], device="phone-BBBB-22222222")
    assert replaced.status_code == 410 and "reemplazado" in replaced.json()["detail"]
    phone_b = _activate(client, newer["code"], device="phone-BBBB-22222222")
    assert phone_b.status_code == 200
    assert client.get("/api/mobile/v1/me", headers=_h(phone_a["access_token"])).status_code == 401
    assert client.post("/api/mobile/v1/auth/refresh", json={"refresh_token": phone_a["refresh_token"],
                                                            "device_id": "phone-AAAA-11111111"}).status_code == 401


def test_expired_cancelled_suspended_and_wrong_codes(client, outbox):
    admin = _admin(client)
    created, _ = _employee(client, admin)
    code = _code_from(created)
    with SessionLocal() as db:
        row = db.query(MobileEnrollment).filter(MobileEnrollment.app_user_id == created["id"]).one()
        row.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        db.commit()
    expired = _activate(client, code)
    assert expired.status_code == 410 and "venció" in expired.json()["detail"]

    fresh = client.post(f"/api/admin/mobile/users/{created['id']}/invitation", headers=admin, json={"send_email": False}).json()
    assert client.delete(f"/api/admin/mobile/users/{created['id']}/invitation", headers=admin).json()["cancelled"] == 1
    assert _activate(client, fresh["code"]).status_code == 410

    fresh = client.post(f"/api/admin/mobile/users/{created['id']}/invitation", headers=admin, json={"send_email": False}).json()
    client.patch(f"/api/admin/users/{created['id']}/active?active=false", headers=admin)
    assert _activate(client, fresh["code"]).status_code == 403
    # The code was not burned by the refused attempt: reactivated, it works.
    client.patch(f"/api/admin/users/{created['id']}/active?active=true", headers=admin)
    assert _activate(client, fresh["code"]).status_code == 200

    for _ in range(mobile_enroll.FAIL_LIMIT_PER_IP):
        assert client.post("/api/mobile/v1/enroll/preview", json={"code": "ZZZZ-ZZZZ-ZZZZ-ZZZZ-ZZZZ"}).status_code == 404
    assert client.post("/api/mobile/v1/enroll/preview", json={"code": "ZZZZ-ZZZZ-ZZZZ-ZZZZ-ZZZZ"}).status_code == 429


def test_suspended_employee_cannot_be_invited(client, outbox):
    admin = _admin(client)
    created, _ = _employee(client, admin, send_invitation=False)
    client.patch(f"/api/admin/users/{created['id']}/active?active=false", headers=admin)
    assert client.post(f"/api/admin/mobile/users/{created['id']}/invitation", headers=admin, json={}).status_code == 409


# ------------------------------------------------------------------ refresh tolerant to lost answers
def test_refresh_survives_a_lost_answer_but_not_a_copied_token(client, outbox):
    admin = _admin(client)
    created, _ = _employee(client, admin)
    first = _activate(client, _code_from(created)).json()
    device = "phone-0001-abcdefgh"
    lost = client.post("/api/mobile/v1/auth/refresh", json={"refresh_token": first["refresh_token"], "device_id": device})
    assert lost.status_code == 200
    # The phone never got `lost`: it comes back with the token it has. It works, more than once.
    again = client.post("/api/mobile/v1/auth/refresh", json={"refresh_token": first["refresh_token"], "device_id": device})
    assert again.status_code == 200
    again2 = client.post("/api/mobile/v1/auth/refresh", json={"refresh_token": first["refresh_token"], "device_id": device})
    assert again2.status_code == 200
    # Wrong device id never works.
    assert client.post("/api/mobile/v1/auth/refresh", json={"refresh_token": again2.json()["refresh_token"],
                                                            "device_id": "phone-other-0000"}).status_code == 401
    # The phone uses the newest pair: from now on the old token is a copy and closes the session.
    assert client.get("/api/mobile/v1/me", headers=_h(again2.json()["access_token"])).status_code == 200
    newest = client.post("/api/mobile/v1/auth/refresh", json={"refresh_token": again2.json()["refresh_token"], "device_id": device})
    assert newest.status_code == 200
    assert client.get("/api/mobile/v1/me", headers=_h(newest.json()["access_token"])).status_code == 200
    stolen = client.post("/api/mobile/v1/auth/refresh", json={"refresh_token": first["refresh_token"], "device_id": device})
    assert stolen.status_code == 401
    reused = client.post("/api/mobile/v1/auth/refresh", json={"refresh_token": again2.json()["refresh_token"], "device_id": device})
    assert reused.status_code == 401 and "seguridad" in reused.json()["detail"]
    assert client.get("/api/mobile/v1/me", headers=_h(newest.json()["access_token"])).status_code == 401


# ------------------------------------------------------------------ certificate pin
def test_pin_travels_only_with_the_servers_own_certificate(client, monkeypatch, outbox):
    from app import tls
    admin = _admin(client)
    monkeypatch.setattr(settings, "mobile_connection_mode", "direct")
    created, _ = _employee(client, admin)
    pin = tls.spki_pin()
    assert created["invitation"]["link"].endswith("&k=" + pin.replace("+", "%2B").replace("/", "%2F").replace("=", "%3D"))
    body = _activate(client, _code_from(created)).json()
    assert body["profile"]["server"]["tls_pins"] == [pin]
    # Renewing the self-signed certificate keeps the key, so phones keep trusting it.
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    cert_path, key_path = tls.ensure_self_signed()
    before = tls.spki_pin(cert_path)
    key = serialization.load_pem_private_key(key_path.read_bytes(), password=None)
    now = datetime.now(timezone.utc)
    name = x509.Name([x509.NameAttribute(x509.oid.NameOID.COMMON_NAME, "localhost")])
    expiring = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
                .serial_number(x509.random_serial_number()).not_valid_before(now - timedelta(days=800))
                .not_valid_after(now + timedelta(days=5)).sign(key, hashes.SHA256()))
    cert_path.write_bytes(expiring.public_bytes(serialization.Encoding.PEM))
    renewed, _ = tls.ensure_self_signed()
    fresh = x509.load_pem_x509_certificate(renewed.read_bytes())
    assert fresh.not_valid_after_utc - now > timedelta(days=700)
    assert tls.spki_pin(renewed) == before


# ------------------------------------------------------------------ public pages and tunnel exposure
def test_hello_probe_and_activation_page(client):
    hello = client.get("/api/mobile/v1/hello", params={"probe": "abcdefgh1234"}).json()
    assert hello["service"] == "caneit-attendance-hub" and len(hello["probe"]) == 32
    page = client.get("/activar")
    assert page.status_code == 200 and "activar.js" in page.text and page.headers["referrer-policy"] == "no-referrer"
    links = client.get("/api/mobile/v1/download-links").json()
    assert links["scheme"] == "caneitasistencia" and links["android_package"] == "mx.caneit.asistencia"


def test_tunnel_app_only_blocks_the_panel(monkeypatch):
    monkeypatch.setattr(settings, "mobile_tunnel_app_only", True)
    with TestClient(main.app, client=("127.0.0.1", 50000)) as tunnel:
        cf = {"cf-ray": "8abc-QRO", "cf-connecting-ip": "201.0.0.9", "cf-visitor": '{"scheme":"https"}'}
        assert tunnel.get("/api/admin/users", headers=cf).status_code == 404
        assert tunnel.get("/setup", headers=cf).status_code == 404
        assert tunnel.get("/api/mobile/v1/hello", headers=cf).status_code == 200
        assert tunnel.get("/activar", headers=cf).status_code == 200
        # The tray and local tools use the same loopback port without Cloudflare headers: unaffected.
        assert tunnel.get("/api/admin/users").status_code in (401, 403)
    monkeypatch.setattr(settings, "mobile_tunnel_app_only", False)
    with TestClient(main.app, client=("127.0.0.1", 50000)) as tunnel:
        # 0.9.1: the panel still needs «Permitir el panel desde internet» on purpose.
        assert tunnel.get("/api/admin/users", headers={"cf-ray": "x"}).status_code == 404
        monkeypatch.setattr(settings, "panel_allow_internet", True)
        assert tunnel.get("/api/admin/users", headers={"cf-ray": "x"}).status_code in (401, 403)


def test_directory_shows_invitation_and_phone(client, outbox):
    admin = _admin(client)
    created, _ = _employee(client, admin)
    _activate(client, _code_from(created))
    rows = client.get("/api/admin/biostar/employees", headers=admin).json()
    row = next(r for r in rows if r["mobile_account"] and r["mobile_account"]["id"] == created["id"])
    assert row["mobile_account"]["invitation"]["status"] == "used"
    assert row["mobile_account"]["device"]["name"] == "Moto G" and row["mobile_account"]["device"]["app_version"] == "1.0.0"


def test_migration_0005_adds_columns_to_old_databases(tmp_path):
    from sqlalchemy import create_engine, inspect, text
    from app.migrations import run_migrations
    engine = create_engine(f"sqlite:///{tmp_path/'old.db'}")
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE mobile_sessions (id INTEGER PRIMARY KEY, app_user_id INTEGER, device_id VARCHAR(160), "
                          "refresh_token_hash VARCHAR(64), expires_at DATETIME, revoked_at DATETIME, token_version INTEGER NOT NULL DEFAULT 0, "
                          "revoked_reason VARCHAR(80))"))
        conn.execute(text("INSERT INTO mobile_sessions (id, app_user_id, device_id, refresh_token_hash) VALUES (1, 1, 'p', 'h')"))
        conn.execute(text("CREATE TABLE schema_migrations (version VARCHAR(40) PRIMARY KEY, description VARCHAR(200), applied_at DATETIME, app_version VARCHAR(20))"))
        for v in ("0001", "0002", "0003", "0004"):
            conn.execute(text("INSERT INTO schema_migrations VALUES (:v, 'x', '2026-01-01', '0.8.3')"), {"v": v})
    result = run_migrations(engine)
    assert result["applied"] == ["0005", "0006", "0007", "0008", "0009", "0010", "0011", "0012", "0013"]
    columns = {c["name"] for c in inspect(engine).get_columns("mobile_sessions")}
    assert {"refresh_generation", "prev_refresh_hash", "latest_seen", "app_version", "enrollment_id"} <= columns
    with engine.connect() as conn:
        assert conn.execute(text("SELECT latest_seen, refresh_generation FROM mobile_sessions")).one() == (1, 0)

"""0.9.2 · punches signed by the phone's hardware key (external audit, finding 2.4).

The attack: a modified app sends device_auth="biometric" without asking anybody, and 0.9.0 accepted the punch (it
only added a flag afterwards). Now the Hub checks an ECDSA P-256 signature made by a key that the phone keeps in
secure hardware and only unlocks with huella, rostro or PIN, and it rejects the punch BEFORE processing it.
"""
from __future__ import annotations

import base64
from uuid import uuid4

import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient

from app import licensing, main, mobile_enroll
from app.config import settings
from app.db import SessionLocal
from app.device_keys import punch_message
from app.models import AppUser, AttendanceAttempt, BioStarEmployee, Punch, Role
from app.security import hash_password

ADMIN_PASS = "Admin-Seguro-2026!"


def _h(token):
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture()
def client(monkeypatch):
    monkeypatch.setattr(licensing, "DEMO_SEATS", 10_000)
    monkeypatch.setattr(settings, "privacy_acceptance_required", False)
    monkeypatch.setattr(settings, "mobile_public_url", "https://asistencia.ejemplo.mx")
    monkeypatch.setattr(settings, "mobile_connection_mode", "tunnel")
    monkeypatch.setattr(settings, "mobile_require_device_auth", True)
    monkeypatch.setattr(mobile_enroll, "SEND", lambda *a: None)

    async def quiet(*a):
        return None
    monkeypatch.setattr(mobile_enroll, "notify_activation", quiet)
    mobile_enroll._FAILURES.clear()
    from app import mobile_api
    mobile_api.RATE.clear()
    with TestClient(main.app) as c:
        yield c


def _spki(key):
    return base64.b64encode(key.public_key().public_bytes(serialization.Encoding.DER,
                                                          serialization.PublicFormat.SubjectPublicKeyInfo)).decode()


def _phone(client, key=None, kind="android-keystore"):
    name = f"jefa{uuid4().hex[:6]}"
    with SessionLocal() as db:
        db.add(AppUser(username=name, full_name="Administradora Prueba", password_hash=hash_password(ADMIN_PASS),
                       role=Role.ADMIN, active=True))
        db.commit()
    admin = _h(client.post("/api/auth/login", json={"username": name, "password": ADMIN_PASS}).json()["access_token"])
    fence = client.post("/api/admin/geofences", headers=admin, json={"name": f"Planta {uuid4().hex[:4]}", "latitude": 28.70,
                                                                     "longitude": -106.10, "radius_m": 100}).json()
    bid = f"K{uuid4().hex[:8]}"
    with SessionLocal() as db:
        db.add(BioStarEmployee(biostar_user_id=bid, name="Luis Ramírez", email="luis@ejemplo.mx", department="Planta"))
        db.commit()
    created = client.post(f"/api/admin/biostar/employees/{bid}/mobile-account", headers=admin, json={
        "username": f"luis.{uuid4().hex[:6]}", "enabled": True, "allowed_punch_types": ["entry", "exit"],
        "allowed_geofence_ids": [fence["id"]], "send_invitation": True}).json()
    body = {"code": created["invitation"]["code"], "device_id": f"phone-{uuid4().hex}", "device_name": "Pixel 8",
            "platform": "android", "app_version": "1.1.0"}
    if key is not None:
        body.update(device_key=_spki(key), device_key_kind=kind)
    activated = client.post("/api/mobile/v1/enroll/activate", json=body)
    assert activated.status_code == 200, activated.text
    return activated.json(), created


def _sid(access_token):
    import jwt
    return jwt.decode(access_token, settings.secret_key, algorithms=["HS256"])["sid"]


def _punch(client, tokens, key=None, *, punch_type="entry", lat=28.70001, lon=-106.10001, tamper=None, **extra):
    idem = f"k-{uuid4().hex}"
    body = {"punch_type": punch_type, "latitude": lat, "longitude": lon, "accuracy_m": 6, "mock_location": False,
            "idempotency_key": idem, "device_auth": "biometric", **extra}
    if key is not None:
        message = punch_message(_sid(tokens["access_token"]), idem, punch_type, lat, lon)
        body["device_signature"] = base64.b64encode(key.sign(message, ec.ECDSA(hashes.SHA256()))).decode()
    if tamper:
        tamper(body)
    return client.post("/api/mobile/v1/punches", headers=_h(tokens["access_token"]), json=body)


def test_signed_punch_is_accepted_without_review_flag(client):
    key = ec.generate_private_key(ec.SECP256R1())
    tokens, _ = _phone(client, key)
    assert tokens["profile"]["device_key_registered"] is True
    assert tokens["profile"]["min_app_version"] == "1.1.0"
    response = _punch(client, tokens, key)
    assert response.status_code == 200, response.text
    assert "device_auth_missing" not in response.json()["flags"]


def test_claim_without_signature_is_rejected_before_processing(client):
    """The exact attack of the audit: a modified app says "biometric" but nobody unlocked the key."""
    key = ec.generate_private_key(ec.SECP256R1())
    tokens, _ = _phone(client, key)
    with SessionLocal() as db:
        before = db.query(Punch).count()
    response = _punch(client, tokens)  # no signature
    assert response.status_code == 403
    with SessionLocal() as db:
        assert db.query(Punch).count() == before  # nothing was processed
        assert db.query(AttendanceAttempt).filter(AttendanceAttempt.reason.like("Sin confirmación%")).count() >= 1


def test_signature_from_another_key_or_for_other_data_is_rejected(client):
    key = ec.generate_private_key(ec.SECP256R1())
    tokens, _ = _phone(client, key)
    stranger = ec.generate_private_key(ec.SECP256R1())
    assert _punch(client, tokens, stranger).status_code == 403
    # Signed for one place, sent with another (moving the punch into the geofence).
    assert _punch(client, tokens, key, tamper=lambda b: b.update(latitude=28.7002)).status_code == 403
    # Signed as an exit, sent as an entry.
    assert _punch(client, tokens, key, tamper=lambda b: b.update(punch_type="exit")).status_code in (403, 422)
    # Garbage.
    assert _punch(client, tokens, tamper=lambda b: b.update(device_signature="AAAA")).status_code == 403


def test_phone_without_screen_lock_gets_a_clear_message(client):
    key = ec.generate_private_key(ec.SECP256R1())
    tokens, _ = _phone(client, key)
    response = _punch(client, tokens, device_auth="unavailable")
    assert response.status_code == 403 and "bloqueo de pantalla" in response.json()["detail"]


def test_app_100_without_key_must_update_then_registers_once(client):
    tokens, _ = _phone(client)  # activated with 1.0.0: no key
    assert tokens["profile"]["device_key_registered"] is False
    response = _punch(client, tokens)
    assert response.status_code == 426 and "1.1.0" in response.json()["detail"]
    # After updating, the app registers its key for the same session (once).
    key = ec.generate_private_key(ec.SECP256R1())
    auth = _h(tokens["access_token"])
    ok = client.post("/api/mobile/v1/device-key", headers=auth, json={"device_key": _spki(key), "device_key_kind": "android-keystore"})
    assert ok.status_code == 200, ok.text
    assert _punch(client, tokens, key).status_code == 200
    # Nobody can swap it afterwards (a copied session can't take over the signing).
    other = ec.generate_private_key(ec.SECP256R1())
    again = client.post("/api/mobile/v1/device-key", headers=auth, json={"device_key": _spki(other), "device_key_kind": "android-keystore"})
    assert again.status_code == 409


def test_only_p256_keys_are_accepted(client):
    from cryptography.hazmat.primitives.asymmetric import rsa
    weak = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    tokens, _ = _phone(client)
    spki = base64.b64encode(weak.public_key().public_bytes(serialization.Encoding.DER,
                                                           serialization.PublicFormat.SubjectPublicKeyInfo)).decode()
    response = client.post("/api/mobile/v1/device-key", headers=_h(tokens["access_token"]),
                           json={"device_key": spki, "device_key_kind": "android-keystore"})
    assert response.status_code == 422


def test_when_not_required_unsigned_punch_passes_but_is_marked(client, monkeypatch):
    monkeypatch.setattr(settings, "mobile_require_device_auth", False)
    tokens, _ = _phone(client)
    response = _punch(client, tokens)
    assert response.status_code == 200 and "device_auth_missing" in response.json()["flags"]


def test_two_taps_arriving_at_once_save_one_punch(client):
    """Punches now run in parallel threads: the second copy of a key that wins the race returns the first punch."""
    from datetime import datetime, timezone
    from sqlalchemy import event
    from sqlalchemy.orm import Session
    from app.models import PunchType
    key = ec.generate_private_key(ec.SECP256R1())
    tokens, _ = _phone(client, key)
    idem = f"k-{uuid4().hex}"
    raced = []

    def other_tap_first(session, *_):  # the twin request commits between our duplicate check and our insert
        if raced or not any(isinstance(o, Punch) for o in session.new):
            return
        raced.append(True)
        with SessionLocal() as other:
            other.add(Punch(employee_id=tokens["profile"]["id"], geofence_id=tokens["profile"]["geofences"][0]["id"],
                            punch_type=PunchType.ENTRY, recorded_at=datetime.now(timezone.utc), latitude=28.70001,
                            longitude=-106.10001, accuracy_m=6, distance_m=1, idempotency_key=idem))
            other.commit()

    event.listen(Session, "before_flush", other_tap_first)
    try:
        def same_key(body):
            body["idempotency_key"] = idem
            message = punch_message(_sid(tokens["access_token"]), idem, "entry", 28.70001, -106.10001)
            body["device_signature"] = base64.b64encode(key.sign(message, ec.ECDSA(hashes.SHA256()))).decode()
        response = _punch(client, tokens, key, tamper=same_key)
    finally:
        event.remove(Session, "before_flush", other_tap_first)
    assert raced and response.status_code == 200, response.text
    with SessionLocal() as db:
        saved = db.query(Punch).filter(Punch.idempotency_key == idem).all()
    assert len(saved) == 1 and response.json()["id"] == saved[0].id

"""0.9.3 · Selfie de evidencia en las checadas de la app.

The app (1.2.0) takes a front-camera photo when the punch is confirmed and signs ``caneit-punch-v2``, which carries
the photo's SHA-256. The Hub checks the photo, the signature and the company rule (off / optional / required),
keeps the photo encrypted, shows it only to roles with «Ver foto de evidencia» (every view is logged) and erases
it after the retention period. BioStar X receives the punch exactly as before.
"""
from __future__ import annotations

import base64
import hashlib
import os
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient

from app import evidence, licensing, main, mobile_enroll, privacy, settings_store
from app.config import settings
from app.db import SessionLocal
from app.device_keys import punch_message, punch_message_v2
from app.models import AccessRole, AppSetting, AppUser, AttendanceAttempt, AuditLog, BioStarEmployee, Punch, PunchPhoto, Role
from app.security import hash_password

ADMIN_PASS = "Admin-Seguro-2026!"


def _h(token):
    return {"Authorization": f"Bearer {token}"}


def fake_jpeg(width=480, height=640, size=50_000, seed=None) -> bytes:
    """A structurally valid baseline JPEG header + scan data (the Hub reads markers, it doesn't render)."""
    rnd = (seed or os.urandom(8))
    app0 = b"\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
    sof = b"\xff\xc0\x00\x11\x08" + height.to_bytes(2, "big") + width.to_bytes(2, "big") + b"\x03\x01\x22\x00\x02\x11\x01\x03\x11\x01"
    sos = b"\xff\xda\x00\x0c\x03\x01\x00\x02\x11\x03\x11\x00\x3f\x00"
    body = hashlib.shake_256(rnd).digest(max(0, size - len(app0) - len(sof) - len(sos) - 4)).replace(b"\xff", b"\x00")
    return b"\xff\xd8" + app0 + sof + sos + body + b"\xff\xd9"


@pytest.fixture()
def client(monkeypatch):
    monkeypatch.setattr(licensing, "DEMO_SEATS", 10_000)
    monkeypatch.setattr(settings, "privacy_acceptance_required", False)
    monkeypatch.setattr(settings, "mobile_public_url", "https://asistencia.ejemplo.mx")
    monkeypatch.setattr(settings, "mobile_connection_mode", "tunnel")
    monkeypatch.setattr(settings, "mobile_require_device_auth", True)
    monkeypatch.setattr(settings, "photo_evidence_mode", "required")
    monkeypatch.setattr(settings, "photo_evidence_retention_days", 90)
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


def _admin(client):
    name = f"jefa{uuid4().hex[:6]}"
    with SessionLocal() as db:
        db.add(AppUser(username=name, full_name="Administradora Prueba", password_hash=hash_password(ADMIN_PASS),
                       role=Role.ADMIN, active=True))
        db.commit()
    return _h(client.post("/api/auth/login", json={"username": name, "password": ADMIN_PASS}).json()["access_token"])


def _phone(client, key, *, password=None):
    admin = _admin(client)
    fence = client.post("/api/admin/geofences", headers=admin, json={"name": f"Planta {uuid4().hex[:4]}", "latitude": 28.70,
                                                                     "longitude": -106.10, "radius_m": 100}).json()
    bid = f"F{uuid4().hex[:8]}"
    with SessionLocal() as db:
        db.add(BioStarEmployee(biostar_user_id=bid, name="Ana Torres", email="ana@ejemplo.mx", department="Planta"))
        db.commit()
    account = {"username": f"ana.{uuid4().hex[:6]}", "enabled": True, "allowed_punch_types": ["entry", "exit"],
               "allowed_geofence_ids": [fence["id"]], "send_invitation": True}
    if password:
        account["password"] = password
    created = client.post(f"/api/admin/biostar/employees/{bid}/mobile-account", headers=admin, json=account).json()
    activated = client.post("/api/mobile/v1/enroll/activate", json={
        "code": created["invitation"]["code"], "device_id": f"phone-{uuid4().hex}", "device_name": "Pixel 8",
        "platform": "android", "app_version": "1.2.0", "device_key": _spki(key), "device_key_kind": "android-keystore"})
    assert activated.status_code == 200, activated.text
    return activated.json(), admin, account


def _sid(access_token):
    import jwt
    return jwt.decode(access_token, settings.secret_key, algorithms=["HS256"])["sid"]


def _punch(client, tokens, key, *, photo: bytes | None = None, version=2, signed_photo: bytes | None = None,
           punch_type="entry", idem=None, lat=28.70001, lon=-106.10001):
    idem = idem or f"k-{uuid4().hex}"
    body = {"punch_type": punch_type, "latitude": lat, "longitude": lon, "accuracy_m": 6, "mock_location": False,
            "idempotency_key": idem, "device_auth": "biometric", "signature_version": version}
    sid = _sid(tokens["access_token"])
    if version == 2:
        signed = signed_photo if signed_photo is not None else photo
        message = punch_message_v2(sid, idem, punch_type, lat, lon, hashlib.sha256(signed).hexdigest() if signed else "")
    else:
        message = punch_message(sid, idem, punch_type, lat, lon)
    body["device_signature"] = base64.b64encode(key.sign(message, ec.ECDSA(hashes.SHA256()))).decode()
    if photo is not None:
        body["photo_jpeg"] = base64.b64encode(photo).decode()
    return client.post("/api/mobile/v1/punches", headers=_h(tokens["access_token"]), json=body), body


def _evidence_files():
    root = evidence.root()
    return sorted(p for p in root.rglob("*.cie")) if root.exists() else []


# ------------------------------------------------------------------ the happy path
def test_signed_selfie_is_stored_encrypted_and_viewable_with_audit(client):
    key = ec.generate_private_key(ec.SECP256R1())
    tokens, admin, _ = _phone(client, key)
    assert tokens["profile"]["photo_evidence"]["mode"] == "required"
    assert tokens["profile"]["min_app_version"] == "1.2.0"
    photo = fake_jpeg()
    response, _ = _punch(client, tokens, key, photo=photo)
    assert response.status_code == 200, response.text
    punch = response.json()
    assert punch["photo"] == {"status": "ok", "signed": True, "deleted_reason": None, "size_bytes": len(photo)}
    assert "device_auth_missing" not in punch["flags"]

    with SessionLocal() as db:
        row = db.query(PunchPhoto).filter(PunchPhoto.punch_id == punch["id"]).one()
        assert row.sha256 == hashlib.sha256(photo).hexdigest() and row.signed and (row.width, row.height) == (480, 640)
        stored = evidence._resolve(row.file_name).read_bytes()
    assert stored.startswith(evidence.FILE_MAGIC) and photo[:64] not in stored and b"JFIF" not in stored  # encrypted

    seen = client.get(f"/api/admin/punches/{punch['id']}/photo", headers=admin)
    assert seen.status_code == 200 and seen.content == photo
    assert seen.headers["content-type"] == "image/jpeg" and "no-store" in seen.headers["cache-control"]
    assert seen.headers["x-evidence-signed"] == "1"
    with SessionLocal() as db:
        assert db.query(AuditLog).filter(AuditLog.action == "punch.photo_viewed", AuditLog.entity_id == str(punch["id"])).count() == 1

    listed = [p for p in client.get("/api/admin/punches", headers=admin).json() if p["id"] == punch["id"]][0]
    assert listed["photo"]["status"] == "ok"
    csv = client.get("/api/admin/export.csv", headers=admin).text
    assert "Foto de evidencia" in csv.splitlines()[0] and "firmada" in csv


def test_retry_of_the_same_punch_keeps_one_photo(client):
    key = ec.generate_private_key(ec.SECP256R1())
    tokens, _, _ = _phone(client, key)
    photo = fake_jpeg()
    before = len(_evidence_files())
    first, body = _punch(client, tokens, key, photo=photo)
    again, _ = _punch(client, tokens, key, photo=photo, idem=body["idempotency_key"])
    assert first.status_code == again.status_code == 200 and first.json()["id"] == again.json()["id"]
    with SessionLocal() as db:
        assert db.query(PunchPhoto).filter(PunchPhoto.punch_id == first.json()["id"]).count() == 1
    assert len(_evidence_files()) == before + 1


# ------------------------------------------------------------------ the rule: required
def test_required_mode_rejects_punch_without_photo(client):
    key = ec.generate_private_key(ec.SECP256R1())
    tokens, _, _ = _phone(client, key)
    with SessionLocal() as db:
        before = db.query(Punch).count()
    old_app, _ = _punch(client, tokens, key, version=1)          # app 1.1.0: no camera
    assert old_app.status_code == 426 and "1.2.0" in old_app.json()["detail"]
    new_app, _ = _punch(client, tokens, key, photo=None)          # app 1.2.0 that couldn't take it
    assert new_app.status_code == 422 and "foto de evidencia" in new_app.json()["detail"]
    with SessionLocal() as db:
        assert db.query(Punch).count() == before
        assert db.query(AttendanceAttempt).filter(AttendanceAttempt.reason.like("Sin foto de evidencia%")).count() >= 2


def test_required_mode_blocks_the_browser_flow(client):
    key = ec.generate_private_key(ec.SECP256R1())
    _, _, account = _phone(client, key, password="Empleada-Segura-2026!")
    login = client.post("/api/auth/login", json={"username": account["username"], "password": "Empleada-Segura-2026!"})
    assert login.status_code == 200, login.text
    web = client.post("/api/mobile/punch", headers=_h(login.json()["access_token"]), json={
        "punch_type": "entry", "latitude": 28.70001, "longitude": -106.10001, "accuracy_m": 6,
        "idempotency_key": f"w-{uuid4().hex}"})
    assert web.status_code == 403 and "app CANE-IT Asistencia" in web.json()["detail"]


# ------------------------------------------------------------------ the photo is bound to the signature
def test_swapped_photo_breaks_the_signature_and_leaves_nothing(client):
    key = ec.generate_private_key(ec.SECP256R1())
    tokens, _, _ = _phone(client, key)
    before_files = len(_evidence_files())
    with SessionLocal() as db:
        before = db.query(Punch).count()
    swapped, _ = _punch(client, tokens, key, photo=fake_jpeg(), signed_photo=fake_jpeg())
    assert swapped.status_code == 403
    v1_with_photo, _ = _punch(client, tokens, key, photo=fake_jpeg(), version=1)
    assert v1_with_photo.status_code == 422
    with SessionLocal() as db:
        assert db.query(Punch).count() == before
    assert len(_evidence_files()) == before_files


def test_rejected_punch_discards_its_photo(client):
    key = ec.generate_private_key(ec.SECP256R1())
    tokens, _, _ = _phone(client, key)
    before_files = len(_evidence_files())
    outside, _ = _punch(client, tokens, key, photo=fake_jpeg(), lat=28.80, lon=-106.20)  # outside the geofence
    assert outside.status_code == 403
    assert len(_evidence_files()) == before_files


@pytest.mark.parametrize("bad", [
    b"not a jpeg at all" * 400,
    fake_jpeg(size=500_000),            # too big
    fake_jpeg(width=100, height=100),   # too small to be a usable face photo
    fake_jpeg()[:-2],                   # cut file
])
def test_invalid_photos_are_refused(client, bad):
    key = ec.generate_private_key(ec.SECP256R1())
    tokens, _, _ = _phone(client, key)
    response, _ = _punch(client, tokens, key, photo=bad)
    assert response.status_code == 422


# ------------------------------------------------------------------ optional / off
def test_optional_mode_accepts_with_or_without_photo(client, monkeypatch):
    monkeypatch.setattr(settings, "photo_evidence_mode", "optional")
    key = ec.generate_private_key(ec.SECP256R1())
    tokens, _, _ = _phone(client, key)
    assert tokens["profile"]["min_app_version"] == "1.1.0"
    without, _ = _punch(client, tokens, key, photo=None)
    assert without.status_code == 200 and without.json()["photo"] is None
    with_photo, _ = _punch(client, tokens, key, photo=fake_jpeg(), punch_type="exit")
    assert with_photo.status_code == 200 and with_photo.json()["photo"]["status"] == "ok"
    old_app, _ = _punch(client, tokens, key, version=1, punch_type="entry")
    assert old_app.status_code == 200


def test_off_mode_keeps_no_photo(client, monkeypatch):
    monkeypatch.setattr(settings, "photo_evidence_mode", "off")
    key = ec.generate_private_key(ec.SECP256R1())
    tokens, _, _ = _phone(client, key)
    before_files = len(_evidence_files())
    response, _ = _punch(client, tokens, key, photo=fake_jpeg())
    assert response.status_code == 200 and response.json()["photo"] is None
    assert len(_evidence_files()) == before_files


# ------------------------------------------------------------------ who can see it
def test_roles_without_photo_permission_cannot_open_it(client):
    key = ec.generate_private_key(ec.SECP256R1())
    tokens, admin, _ = _phone(client, key)
    punch = _punch(client, tokens, key, photo=fake_jpeg())[0].json()
    name = f"auditor{uuid4().hex[:6]}"
    with SessionLocal() as db:
        auditor = db.query(AccessRole).filter(AccessRole.key == "auditor").one()
        assert "punches.photo" not in auditor.permissions
        rh = db.query(AccessRole).filter(AccessRole.key == "rh").one()
        db.add(AppUser(username=name, full_name="Auditor", password_hash=hash_password(ADMIN_PASS), role=Role.SUPERVISOR,
                       access_role_id=auditor.id, active=True))
        db.commit()
    token = client.post("/api/auth/login", json={"username": name, "password": ADMIN_PASS}).json()["access_token"]
    assert client.get(f"/api/admin/punches/{punch['id']}/photo", headers=_h(token)).status_code == 403
    assert client.get(f"/api/admin/punches/{punch['id']}/photo", headers=_h(tokens["access_token"])).status_code == 401
    from app.permissions import BUILTIN_ROLES
    assert "punches.photo" in next(r for r in BUILTIN_ROLES if r["key"] == "rh")["permissions"]


# ------------------------------------------------------------------ retention, privacy, settings
def test_retention_erases_the_file_and_keeps_the_record(client, monkeypatch):
    key = ec.generate_private_key(ec.SECP256R1())
    tokens, admin, _ = _phone(client, key)
    punch = _punch(client, tokens, key, photo=fake_jpeg())[0].json()
    with SessionLocal() as db:
        row = db.query(PunchPhoto).filter(PunchPhoto.punch_id == punch["id"]).one()
        path = evidence._resolve(row.file_name)
        row.created_at = datetime.now(timezone.utc) - timedelta(days=91)
        db.commit()
        result = privacy.apply_retention(db)
    assert result["photos_deleted"] >= 1 and not path.exists()
    with SessionLocal() as db:
        row = db.query(PunchPhoto).filter(PunchPhoto.punch_id == punch["id"]).one()
        assert row.deleted_at is not None and row.deleted_reason == "retention" and row.file_name is None
    gone = client.get(f"/api/admin/punches/{punch['id']}/photo", headers=admin)
    assert gone.status_code == 410
    listed = [p for p in client.get("/api/admin/punches", headers=admin).json() if p["id"] == punch["id"]][0]
    assert listed["photo"]["status"] == "deleted"


def test_zero_days_keeps_photos(client, monkeypatch):
    monkeypatch.setattr(settings, "photo_evidence_retention_days", 0)
    with SessionLocal() as db:
        assert evidence.apply_retention(db, datetime.now(timezone.utc) + timedelta(days=5000)) == 0


def test_turning_photos_on_changes_the_template_notice(client, monkeypatch):
    with SessionLocal() as db:
        db.query(AppSetting).filter(AppSetting.key.in_(["privacy_notice_text", "privacy_notice_version"])).delete()
        db.commit()
        monkeypatch.setattr(settings, "photo_evidence_mode", "off")
        off = privacy.current_notice(db)
        monkeypatch.setattr(settings, "photo_evidence_mode", "optional")
        on = privacy.current_notice(db)
    assert "fotografía" not in off["text"] and "fotografía de tu rostro" in on["text"]
    assert "90 días" in on["text"] and on["version"] != off["version"]  # employees accept it again


def test_custom_notice_without_photo_gets_a_warning(client, monkeypatch):
    with SessionLocal() as db:
        privacy.update_notice(db, "Aviso propio de la empresa sin mencionar imágenes. " * 6, actor_id=None)
        warned = privacy.current_notice(db)
        privacy.update_notice(db, "Aviso propio. Tomamos una fotografía de evidencia al checar. " * 6, actor_id=None)
        fine = privacy.current_notice(db)
        db.query(AppSetting).filter(AppSetting.key.in_(["privacy_notice_text", "privacy_notice_version"])).delete()
        db.commit()
    assert warned["photo_warning"] and fine["photo_warning"] is None


def test_settings_validate_mode_and_days(client):
    with SessionLocal() as db:
        with pytest.raises(settings_store.SettingsError):
            settings_store.save(db, {"photo_evidence_mode": "siempre"}, actor_id=None)
        with pytest.raises(settings_store.SettingsError):
            settings_store.save(db, {"photo_evidence_retention_days": 5000}, actor_id=None)
    assert "photo_evidence_mode" in settings_store.GROUPS["rules"]
    assert "photo_evidence_retention_days" in settings_store.GROUPS["rules"]


def test_arco_export_lists_photos(client):
    key = ec.generate_private_key(ec.SECP256R1())
    tokens, admin, _ = _phone(client, key)
    _punch(client, tokens, key, photo=fake_jpeg())
    with SessionLocal() as db:
        user = db.get(AppUser, tokens["profile"]["id"])
        data = privacy.export_employee(db, user)
    assert len(data["evidence_photos"]) == 1 and data["evidence_photos"][0]["signed_by_phone"] is True


def test_jpeg_parser():
    assert evidence.jpeg_size(fake_jpeg(width=600, height=800)) == (600, 800)
    for bad in (b"", b"\xff\xd8\xff\xd9", b"GIF89a" + b"\x00" * 10):
        with pytest.raises(evidence.EvidenceError):
            evidence.jpeg_size(bad)


def test_evidence_summary(client):
    admin = _admin(client)
    summary = client.get("/api/admin/evidence/summary", headers=admin).json()
    assert summary["mode"] == "required" and summary["retention_days"] == 90 and "evidence" in summary["folder"]

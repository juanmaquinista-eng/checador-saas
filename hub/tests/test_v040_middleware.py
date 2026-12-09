import asyncio
from datetime import date, datetime, timedelta, timezone
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from app import license_key, licensing
from app.biostar import BioStarClient
from app.biostar_events import attendance_codes, normalize_event, synchronize_events
from app.biostar_sync import synchronize_directory
from app.config import settings
from app.db import Base, SessionLocal
from app.migrations import apply_schema_upgrades
from app.models import (AppUser, BioStarEmployee, BioStarEvent, Geofence, LicenseState, MobileAccessPolicy, Punch,
                        PunchType, Role, SyncStatus)
from app.reports import attendance_report, summarize_day



def memory_session():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    return engine, sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


# ------------------------------------------------------------- usuarios
def test_biostar_user_can_only_be_linked_once():
    engine, Session = memory_session()
    assert apply_schema_upgrades(engine)["unique_biostar_link"] is True
    with Session() as db:
        db.add(AppUser(username="a1", full_name="A", password_hash="x", biostar_user_id="E-1"))
        db.commit()
        db.add(AppUser(username="a2", full_name="B", password_hash="x", biostar_user_id="E-1"))
        with pytest.raises(IntegrityError):
            db.commit()


def test_upgrade_reports_existing_duplicates_without_deleting_data():
    engine = create_engine("sqlite://")
    with engine.begin() as conn:  # schema of v0.3.9: no unique constraint
        conn.execute(text("CREATE TABLE app_users (id INTEGER PRIMARY KEY, biostar_user_id VARCHAR(80))"))
        conn.execute(text("CREATE TABLE punches (id INTEGER PRIMARY KEY, employee_id INTEGER, recorded_at TIMESTAMP)"))
        conn.execute(text("INSERT INTO app_users (biostar_user_id) VALUES ('E-9'), ('E-9'), (NULL), (NULL)"))
    result = apply_schema_upgrades(engine)
    assert result["unique_biostar_link"] is False
    assert result["duplicates"] == [{"biostar_user_id": "E-9", "accounts": 2}]
    with engine.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM app_users")).scalar() == 4


def test_sync_revokes_mobile_access_for_disabled_or_removed_employees(monkeypatch):
    engine, Session = memory_session()
    rows = [{"user_id": "E-1", "name": "Activa"}, {"user_id": "E-2", "name": "Baja", "disabled": True}]

    async def fake_list_users(self, **kwargs):
        return rows

    monkeypatch.setattr(BioStarClient, "list_users", fake_list_users)
    with Session() as db:
        for uid in ("E-1", "E-2", "E-3"):
            db.add(BioStarEmployee(biostar_user_id=uid, name=uid, disabled=False, expired=False,
                                   synced_at=datetime.now(timezone.utc)))
            user = AppUser(username=f"u{uid}", full_name=uid, password_hash="x", role=Role.EMPLOYEE, biostar_user_id=uid)
            db.add(user)
            db.flush()
            db.add(MobileAccessPolicy(app_user_id=user.id, enabled=True, allowed_geofence_ids=[1]))
        db.commit()
        result = asyncio.run(synchronize_directory(db, actor_id=None))
        assert result["removed"] == 1           # E-3 ya no existe en BioStar X
        assert result["mobile_access_revoked"] == 2
        enabled = {p.app_user_id for p in db.query(MobileAccessPolicy).filter(MobileAccessPolicy.enabled.is_(True))}
        assert enabled == {db.query(AppUser).filter_by(biostar_user_id="E-1").one().id}


# ------------------------------------------------------------- licencias
# Online license tests were replaced in 0.8.0 by tests/test_v080_licenses.py (perpetual, offline licenses).


def _admin_headers(client):
    r = client.post("/api/auth/login", json={"username": settings.bootstrap_admin_username, "password": settings.bootstrap_admin_password})
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def _mirror(uid, name="Empleado"):
    with SessionLocal() as db:
        db.add(BioStarEmployee(biostar_user_id=uid, name=name, disabled=False, expired=False, synced_at=datetime.now(timezone.utc)))
        db.commit()


def test_seat_limit_blocks_enabling_more_employees(monkeypatch):
    with TestClient(__import__("app.main", fromlist=["app"]).app) as client:
        headers = _admin_headers(client)
        fence = client.post("/api/admin/geofences", headers=headers, json={"name": "Planta", "latitude": 28.6, "longitude": -106.0, "radius_m": 100}).json()
        with SessionLocal() as db:
            used = licensing.seats_used(db)
        monkeypatch.setattr(licensing, "DEMO_SEATS", used + 1)
        results = []
        for _ in range(2):
            uid = f"S{uuid4().hex[:8]}"
            _mirror(uid)
            results.append(client.post(f"/api/admin/biostar/employees/{uid}/mobile-account", headers=headers, json={
                "username": f"s_{uuid4().hex[:8]}", "password": "Clave-Segura-2026!", "enabled": True,
                "allowed_punch_types": ["entry", "exit"], "allowed_geofence_ids": [fence["id"]]}))
        assert results[0].status_code == 201
        assert results[1].status_code == 409 and "Límite de licencia" in results[1].json()["detail"]
        status = client.get("/api/admin/license", headers=headers).json()
        assert status["state"] == "demo" and status["seats_available"] == 0


# ------------------------------------------------------------- eventos y reportes
def test_event_normalizer_keeps_only_attendance_codes(monkeypatch):
    monkeypatch.setattr(settings, "biostar_virtual_device_id", 100001)
    codes = attendance_codes("4096-4111,4864-4879,4088")
    ok = normalize_event({"id": "9", "datetime": "2026-11-20T15:00:00.000Z", "user_id": {"user_id": "E-1", "name": "Ana"},
                          "device_id": {"id": "541", "name": "Recepción"}, "event_type_id": {"code": "4867"}, "tna_key": "1"}, codes)
    assert ok["device_name"] == "Recepción" and ok["is_mobile"] is False and ok["tna_key"] == "1"
    mobile = normalize_event({"id": "10", "datetime": "2026-11-20T15:00:00Z", "user_id": {"user_id": "E-1"},
                              "device_id": {"id": "100001"}, "event_type_id": {"code": "4088"}}, codes)
    assert mobile["is_mobile"] is True
    door_alarm = normalize_event({"id": "11", "datetime": "2026-11-20T15:00:00Z", "user_id": {"user_id": "E-1"},
                                  "device_id": {"id": "541"}, "event_type_id": {"code": "20480"}}, codes)
    assert door_alarm is None


def test_event_sync_pages_and_is_idempotent():
    engine, Session = memory_session()
    base = datetime(2026, 11, 20, 14, 0, tzinfo=timezone.utc)
    source = [{"id": str(i), "datetime": (base + timedelta(minutes=i)).isoformat().replace("+00:00", "Z"),
               "user_id": {"user_id": "E-1"}, "device_id": {"id": "541"}, "event_type_id": {"code": "4867"}} for i in range(7)]

    class FakeClient:
        calls = 0

        async def search_events(self, *, start, end, limit):
            FakeClient.calls += 1
            rows = [r for r in source if start <= datetime.fromisoformat(r["datetime"].replace("Z", "+00:00")) <= end]
            return rows[:limit]

    original = settings.biostar_event_page_size
    settings.biostar_event_page_size = 3
    try:
        with Session() as db:
            first = asyncio.run(synchronize_events(db, client=FakeClient(), start=base, end=base + timedelta(hours=1)))
            again = asyncio.run(synchronize_events(db, client=FakeClient(), start=base, end=base + timedelta(hours=1)))
            assert first["stored"] == 7 and again["stored"] == 0
            assert db.query(BioStarEvent).count() == 7
    finally:
        settings.biostar_event_page_size = original


def test_day_summary_pairs_entries_exits_and_breaks():
    t = lambda h, m: datetime(2026, 11, 20, h, m, tzinfo=timezone.utc)
    item = lambda at, d: {"at": at, "local": at, "direction": d, "source": "device"}
    day = summarize_day([item(t(8, 0), "entry"), item(t(12, 0), "break_start"), item(t(12, 30), "break_end"), item(t(17, 0), "exit")])
    assert day["worked_minutes"] == 9 * 60 - 30 and day["break_minutes"] == 30 and not day["incomplete"]
    assert day["first_in"] == "08:00" and day["last_out"] == "17:00"
    lonely = summarize_day([item(t(8, 0), None)])
    assert lonely["incomplete"] and lonely["worked_minutes"] == 0


def test_report_merges_readers_and_mobile_without_double_counting(monkeypatch):
    monkeypatch.setattr(settings, "app_timezone", "UTC")
    monkeypatch.setattr(settings, "biostar_tna_keys_json", '{"entry": "1", "exit": "2"}')
    engine, Session = memory_session()
    day = datetime(2026, 11, 20, tzinfo=timezone.utc)
    with Session() as db:
        db.add(BioStarEmployee(biostar_user_id="E-1", name="Ana", department="Ventas", synced_at=day))
        user = AppUser(username="ana", full_name="Ana", password_hash="x", role=Role.EMPLOYEE, biostar_user_id="E-1")
        fence = Geofence(name="Sucursal", latitude=0, longitude=0, radius_m=100)
        db.add_all([user, fence])
        db.flush()
        # Entrada en checador físico.
        db.add(BioStarEvent(event_id="1", occurred_at=day.replace(hour=8), biostar_user_id="E-1", device_id="541", device_name="Recepción", event_code="4867", tna_key="1"))
        # Salida móvil ya importada en BioStar X (dispositivo virtual) + su checada local: debe contarse una vez.
        exit_at = day.replace(hour=17)
        db.add(BioStarEvent(event_id="2", occurred_at=exit_at, biostar_user_id="E-1", device_id="100001", event_code="4088", is_mobile=True))
        db.add(Punch(employee_id=user.id, geofence_id=fence.id, punch_type=PunchType.EXIT, recorded_at=exit_at + timedelta(seconds=1),
                     latitude=0, longitude=0, accuracy_m=5, distance_m=1, idempotency_key="k-exit-000001", sync_status=SyncStatus.SYNCED))
        # Checada móvil de otro día aún no llegó a BioStar X: aparece como pendiente.
        db.add(Punch(employee_id=user.id, geofence_id=fence.id, punch_type=PunchType.ENTRY, recorded_at=day.replace(day=21, hour=9),
                     latitude=0, longitude=0, accuracy_m=5, distance_m=1, idempotency_key="k-entry-00002", sync_status=SyncStatus.PENDING))
        db.commit()
        report = attendance_report(db, date(2026, 11, 20), date(2026, 11, 21))
    first, second = report["rows"]
    assert first["events"] == 2 and first["worked_hours"] == 9.0 and first["sources"] == ["device", "mobile"]
    assert second["pending_in_biostar"] == 1 and second["incomplete"]
    assert report["totals"]["pending_in_biostar"] == 1


# ------------------------------------------------------------- API móvil v1
def test_mobile_v1_login_single_device_refresh_and_punch(monkeypatch, legal_ready):
    monkeypatch.setattr(licensing, "DEMO_SEATS", 10_000)
    monkeypatch.setattr(settings, "mobile_password_login", True)  # 0.9.1: off by default
    from app.main import app
    with TestClient(app) as client:
        headers = _admin_headers(client)
        fence = client.post("/api/admin/geofences", headers=headers, json={"name": "Campo", "latitude": 28.70, "longitude": -106.10, "radius_m": 100}).json()
        uid, username = f"M{uuid4().hex[:8]}", f"m_{uuid4().hex[:8]}"
        _mirror(uid, "Empleado Móvil")
        account = client.post(f"/api/admin/biostar/employees/{uid}/mobile-account", headers=headers, json={
            "username": username, "password": "Clave-Pino-2026!", "enabled": True,
            "allowed_punch_types": ["entry", "exit"], "allowed_geofence_ids": [fence["id"]]})
        assert account.status_code == 201, account.text

        login = client.post("/api/mobile/v1/auth/login", json={"username": username, "password": "Clave-Pino-2026!",
                                                               "device_id": "phone-A-123456", "platform": "android"})
        assert login.status_code == 200, login.text
        tokens = login.json()
        assert tokens["profile"]["geofences"][0]["id"] == fence["id"]
        other = client.post("/api/mobile/v1/auth/login", json={"username": username, "password": "Clave-Pino-2026!",
                                                               "device_id": "phone-B-654321", "platform": "ios"})
        assert other.status_code == 409

        auth = {"Authorization": f"Bearer {tokens['access_token']}"}
        assert tokens["profile"]["privacy"]["accepted"] is False
        assert client.post("/api/mobile/v1/privacy/accept", headers=auth, json={"terms": True, "privacy": True}).status_code == 200
        punch = client.post("/api/mobile/v1/punches", headers=auth, json={"punch_type": "entry", "latitude": 28.70, "longitude": -106.10,
                                                                          "accuracy_m": 5, "idempotency_key": f"v1-{uuid4().hex}"})
        assert punch.status_code == 200, punch.text
        assert client.get("/api/mobile/v1/punches", headers=auth).json()[0]["id"] == punch.json()["id"]

        refreshed = client.post("/api/mobile/v1/auth/refresh", json={"refresh_token": tokens["refresh_token"], "device_id": "phone-A-123456"})
        assert refreshed.status_code == 200
        # 0.9.0: until the phone uses the new pair, the previous refresh token still works (lost response on bad signal).
        assert client.get("/api/mobile/v1/me", headers={"Authorization": f"Bearer {refreshed.json()['access_token']}"}).status_code == 200
        reused = client.post("/api/mobile/v1/auth/refresh", json={"refresh_token": tokens["refresh_token"], "device_id": "phone-A-123456"})
        assert reused.status_code == 401  # rotated and the phone already has the new pair: reuse closes the session
        refreshed = client.post("/api/mobile/v1/auth/login", json={"username": username, "password": "Clave-Pino-2026!",
                                                                   "device_id": "phone-A-123456", "platform": "android"})
        assert refreshed.status_code == 200

        account_id = account.json()["id"]
        assert client.post(f"/api/admin/mobile/users/{account_id}/release-devices", headers=headers).json()["released"] == 1
        assert client.get("/api/mobile/v1/me", headers={"Authorization": f"Bearer {refreshed.json()['access_token']}"}).status_code == 401
        assert client.post("/api/mobile/v1/auth/login", json={"username": username, "password": "Clave-Pino-2026!",
                                                              "device_id": "phone-B-654321", "platform": "ios"}).status_code == 200


def test_reports_endpoints_respond_and_export_csv():
    from app.main import app
    with TestClient(app) as client:
        headers = _admin_headers(client)
        r = client.get("/api/admin/reports/attendance?date_from=2026-11-01&date_to=2026-11-30", headers=headers)
        assert r.status_code == 200 and "totals" in r.json()
        csv_r = client.get("/api/admin/reports/attendance.csv?date_from=2026-11-01&date_to=2026-11-30", headers=headers)
        assert csv_r.status_code == 200 and "Horas trabajadas" in csv_r.text
        assert client.get("/api/admin/reports/attendance?date_from=2026-01-01&date_to=2026-12-31", headers=headers).status_code == 422
        assert client.get("/api/admin/reports/events/status", headers=headers).status_code == 200

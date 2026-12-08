import asyncio
import sqlite3
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text

from app import backups, licensing, observability, privacy
from app.config import settings
from app.db import SessionLocal
from app.migrations import MIGRATIONS, run_migrations
from app.models import AppUser, AttendanceAttempt, BioStarEmployee, Geofence, Punch, PunchType, Role
from app.services import check_sequence, detect_anomalies

NOW = datetime(2026, 11, 20, 15, 0, tzinfo=timezone.utc)


def _p(kind, minutes_ago=30, lat=28.6, lon=-106.0, device="phone-1"):
    return SimpleNamespace(punch_type=PunchType(kind), recorded_at=NOW - timedelta(minutes=minutes_ago),
                           latitude=lat, longitude=lon, device_id=device)


# ------------------------------------------------------------- orden de checadas
@pytest.mark.parametrize("last,new,ok", [
    (None, "entry", True), (None, "exit", False), (None, "break_end", False),
    ("entry", "exit", True), ("entry", "break_start", True), ("entry", "entry", False), ("entry", "break_end", False),
    ("break_start", "break_end", True), ("break_start", "exit", False),
    ("break_end", "exit", True), ("break_end", "break_start", True),
    ("exit", "entry", True), ("exit", "exit", False),
])
def test_punch_sequence(last, new, ok):
    previous = _p(last) if last else None
    assert (check_sequence(previous, PunchType(new), NOW) is None) is ok


def test_forgotten_exit_allows_new_entry_after_shift_limit():
    assert check_sequence(_p("entry", minutes_ago=settings.shift_max_hours * 60 + 5), PunchType.ENTRY, NOW) is None


# ------------------------------------------------------------- anomalías
def test_impossible_travel_and_device_change_are_flagged():
    previous = _p("entry", minutes_ago=10, lat=28.63, lon=-106.08, device="phone-1")
    current = SimpleNamespace(recorded_at=NOW, latitude=31.69, longitude=-106.42, device_id="phone-2")  # ~340 km
    kinds = {k for k, _ in detect_anomalies(previous, current)}
    assert kinds == {"impossible_travel", "device_changed"}
    calm = SimpleNamespace(recorded_at=NOW, latitude=28.6301, longitude=-106.0801, device_id="phone-1")
    assert detect_anomalies(previous, calm) == []


# ------------------------------------------------------------- respaldos y migraciones
def test_sqlite_backup_list_and_prune(tmp_path, monkeypatch):
    db_file = tmp_path / "live.db"
    with sqlite3.connect(db_file) as conn:
        conn.execute("CREATE TABLE t (x INTEGER)")
        conn.execute("INSERT INTO t VALUES (42)")
    monkeypatch.setattr(settings, "backup_dir", str(tmp_path / "bk"))
    info = backups.create_backup("prueba", database_url=f"sqlite:///{db_file.as_posix()}")
    with sqlite3.connect(info["path"]) as copy:
        assert copy.execute("SELECT x FROM t").fetchone() == (42,)
    assert backups.list_backups()[0]["file"] == info["file"]
    assert backups.prune_backups(datetime.now(timezone.utc) + timedelta(days=365)) == 0  # keeps the latest 3


def test_migrations_take_backup_and_record_versions():
    engine = create_engine("sqlite://")
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE app_users (id INTEGER PRIMARY KEY, biostar_user_id VARCHAR(80))"))
        conn.execute(text("CREATE TABLE punches (id INTEGER PRIMARY KEY, employee_id INTEGER, recorded_at TIMESTAMP)"))
        conn.execute(text("CREATE TABLE schema_migrations (version VARCHAR(40) PRIMARY KEY, description VARCHAR(200), applied_at TIMESTAMP, app_version VARCHAR(20))"))
        conn.execute(text("INSERT INTO app_users (biostar_user_id) VALUES ('E-1')"))
    calls = []
    result = run_migrations(engine, backup=lambda: calls.append(1) or {"file": "x"}, app_version="0.5.0")
    assert calls == [1] and result["applied"] == [m[0] for m in MIGRATIONS]
    assert run_migrations(engine, backup=lambda: calls.append(1))["applied"] == []  # idempotent, no new backup
    assert calls == [1]


def test_failed_migration_stops_with_clear_message(monkeypatch):
    engine = create_engine("sqlite://")
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE schema_migrations (version VARCHAR(40) PRIMARY KEY, description VARCHAR(200), applied_at TIMESTAMP, app_version VARCHAR(20))"))

    def broken(conn):
        conn.execute(text("CREATE TABLE half_done (x INTEGER)"))
        raise ValueError("boom")
    monkeypatch.setattr("app.migrations.MIGRATIONS", [("9999", "rota", broken)])
    with pytest.raises(RuntimeError, match="9999"):
        run_migrations(engine)
    with engine.connect() as conn:  # rolled back
        assert conn.execute(text("SELECT name FROM sqlite_master WHERE name='half_done'")).first() is None


# ------------------------------------------------------------- observabilidad
def test_logs_redact_secrets():
    line = observability.redact('login password="Secreta-123" token=abc.def Authorization: Bearer xyz')
    assert "Secreta-123" not in line and "abc.def" not in line


def test_alerts_fire_on_change_only(monkeypatch):
    monkeypatch.setattr(settings, "alert_webhook_url", "https://hooks.example.com/x")
    observability._last_alert_state.clear()
    sent = []
    transport = httpx.MockTransport(lambda req: sent.append(req.content) or httpx.Response(200))
    failing = {"checks": [{"layer": "BioStar X", "status": "fail", "detail": "sin conexión"}]}
    ok = {"checks": [{"layer": "BioStar X", "status": "ok", "detail": "bien"}]}
    assert asyncio.run(observability.send_alerts(failing, transport=transport))
    assert asyncio.run(observability.send_alerts(failing, transport=transport)) == []
    assert asyncio.run(observability.send_alerts(ok, transport=transport))
    assert len(sent) == 2


def _login(client, username, password):
    r = client.post("/api/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def test_request_id_and_health_endpoint():
    from app.main import app
    with TestClient(app) as client:
        admin = _login(client, settings.bootstrap_admin_username, settings.bootstrap_admin_password)
        r = client.get("/api/admin/system/health", headers={**admin, "X-Request-ID": "prueba-12345678"})
        assert r.status_code == 200 and r.headers["X-Request-ID"] == "prueba-12345678"
        layers = {c["layer"] for c in r.json()["checks"]}
        assert {"Base de datos", "Cola hacia BioStar X", "Respaldos", "Licencia", "BioStar X"} <= layers
        assert client.get("/api/admin/system/migrations", headers=admin).json()[0]["applied"] is True


# ------------------------------------------------------------- supervisores
def test_supervisor_only_sees_and_manages_assigned_people(monkeypatch):
    monkeypatch.setattr(licensing, "DEMO_SEATS", 10_000)
    from app.main import app
    sales, warehouse = f"V{uuid4().hex[:8]}", f"A{uuid4().hex[:8]}"
    dept = f"Ventas-{uuid4().hex[:4]}"
    with SessionLocal() as db:
        db.add_all([BioStarEmployee(biostar_user_id=sales, name="Vendedora", department=dept, synced_at=NOW),
                    BioStarEmployee(biostar_user_id=warehouse, name="Almacenista", department="Almacén", synced_at=NOW)])
        db.commit()
    with TestClient(app) as client:
        admin = _login(client, settings.bootstrap_admin_username, settings.bootstrap_admin_password)
        fence = client.post("/api/admin/geofences", headers=admin, json={"name": "Tienda", "latitude": 28.6, "longitude": -106.0, "radius_m": 100}).json()
        for bid in (sales, warehouse):
            assert client.post(f"/api/admin/biostar/employees/{bid}/mobile-account", headers=admin, json={
                "username": f"e_{uuid4().hex[:8]}", "password": "Clave-Empleado-2026!", "enabled": False,
                "allowed_punch_types": ["entry"], "allowed_geofence_ids": []}).status_code == 201
        sup_name = f"sup_{uuid4().hex[:6]}"
        created = client.post("/api/admin/supervisors", headers=admin, json={
            "username": sup_name, "full_name": "Supervisora Ventas", "password": "Lince-Rojo-2026!", "departments": [dept]})
        assert created.status_code == 201, created.text
        assert created.json()["employees_in_scope"] == 1

        sup = _login(client, sup_name, "Lince-Rojo-2026!")
        ids = {row["biostar_user_id"] for row in client.get("/api/admin/biostar/employees", headers=sup).json()}
        assert ids == {sales}
        policy = {"enabled": True, "allowed_punch_types": ["entry", "exit"], "allowed_geofence_ids": [fence["id"]]}
        assert client.put(f"/api/admin/biostar/employees/{sales}/mobile-access", headers=sup, json=policy).status_code == 200
        assert client.put(f"/api/admin/biostar/employees/{warehouse}/mobile-access", headers=sup, json=policy).status_code == 403
        # Configuración global y licencias siguen siendo solo del administrador.
        for path in ("/api/admin/license", "/api/admin/integrations/biostar/status", "/api/admin/supervisors", "/api/admin/system/health"):
            assert client.get(path, headers=sup).status_code == 403
        assert client.get("/api/admin/reports/attendance?date_from=2026-11-01&date_to=2026-11-30", headers=sup).status_code == 200

        # Perfil de solo consulta.
        client.put(f"/api/admin/supervisors/{created.json()['id']}", headers=admin, json={"departments": [dept], "can_manage_access": False})
        assert client.put(f"/api/admin/biostar/employees/{sales}/mobile-access", headers=sup, json=policy).status_code == 403


# ------------------------------------------------------------- privacidad
def test_retention_removes_old_coordinates_and_attempts(monkeypatch):
    monkeypatch.setattr(settings, "location_retention_days", 30)
    monkeypatch.setattr(settings, "rejected_attempt_retention_days", 30)
    with SessionLocal() as db:
        user = AppUser(username=f"r_{uuid4().hex[:8]}", full_name="R", password_hash="x", role=Role.EMPLOYEE, biostar_user_id=f"R{uuid4().hex[:8]}")
        fence = Geofence(name="Sitio", latitude=1, longitude=1, radius_m=100)
        db.add_all([user, fence])
        db.flush()
        old = Punch(employee_id=user.id, geofence_id=fence.id, punch_type=PunchType.ENTRY, recorded_at=NOW - timedelta(days=90),
                    latitude=28.6, longitude=-106.0, accuracy_m=5, distance_m=3, idempotency_key=f"ret-{uuid4().hex}")
        new = Punch(employee_id=user.id, geofence_id=fence.id, punch_type=PunchType.EXIT, recorded_at=NOW,
                    latitude=28.6, longitude=-106.0, accuracy_m=5, distance_m=3, idempotency_key=f"ret-{uuid4().hex}")
        db.add_all([old, new, AttendanceAttempt(employee_id=user.id, attempted_at=NOW - timedelta(days=90), reason="fuera")])
        db.commit()
        result = privacy.apply_retention(db, now=NOW)
        assert result["locations_removed"] >= 1 and result["attempts_deleted"] >= 1
        db.refresh(old)
        db.refresh(new)
        assert (old.latitude, old.longitude) == (0.0, 0.0) and old.distance_m == 3   # attendance record kept
        assert new.latitude == 28.6
        export = privacy.export_employee(db, user)
        assert len(export["punches"]) == 2 and export["account"]["biostar_user_id"] == user.biostar_user_id

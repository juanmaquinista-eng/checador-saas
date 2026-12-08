"""0.7.2: findings of the 0.7.0 technical review, each with negative tests.

1. Delegated administration never widens anyone's reach (role scope, departments, account takeover).
2. A new password, a suspension or a deactivation ends every phone session at once (token and refresh).
3. A two-step code can't be replayed, even after a restart (stored in the database).
4. Complete encrypted backups restore on another server; wrong password / tampering / truncation are caught.
5. Reports reconcile local punches and BioStar X events one to one.
6. Location risk signals, same-second event paging and per-session rate limits.
7. No external services required: Leaflet ships with CANE-IT, online maps can be switched off.
"""
import asyncio
import json
import sqlite3
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pyotp
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import sessionmaker

from app import account, licensing, main
from app.config import settings
from app.db import Base, SessionLocal
from app.models import (AccessRole, AppUser, BioStarEmployee, BioStarEvent, Geofence, MobileAccessPolicy, MobileSession,
                        Punch, PunchFlag, PunchType, Role, SupervisorScope, SyncStatus)
from app.security import hash_password

ADMIN_PASS = "Admin-Seguro-2026!"
GOOD = "Tigre-Azul-Montaña-77"


def _h(token):
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture()
def client(monkeypatch):
    monkeypatch.setattr(licensing, "DEMO_SEATS", 10_000)
    monkeypatch.setattr(settings, "privacy_acceptance_required", False)
    main.FAILED_LOGINS.clear()
    account.forget_totp_steps()
    with TestClient(main.app) as c:
        yield c
    main.FAILED_LOGINS.clear()


def _admin(client):
    name = f"jefa{uuid4().hex[:6]}"
    with SessionLocal() as db:
        db.add(AppUser(username=name, full_name="Administradora Prueba", password_hash=hash_password(ADMIN_PASS), role=Role.ADMIN, active=True))
        db.commit()
    return _h(client.post("/api/auth/login", json={"username": name, "password": ADMIN_PASS}).json()["access_token"])


def _full_token(client, username, password):
    """Sign in a panel user created with a temporary password and change it, returning a full session."""
    first = client.post("/api/auth/login", json={"username": username, "password": password}).json()
    if first.get("session_scope") == "password":
        first = client.post("/api/account/password", headers=_h(first["access_token"]),
                            json={"current_password": password, "new_password": "Cedro-Alto-2026!"}).json()
    return _h(first["access_token"])


# ------------------------------------------------------------------ 1. delegated administration
@pytest.fixture()
def delegated(client):
    """A branch manager: manages users and roles, but only sees department «Sucursal Norte»."""
    admin = _admin(client)
    tag = uuid4().hex[:5]
    north, south = f"Norte-{tag}", f"Sur-{tag}"
    with SessionLocal() as db:
        db.add_all([BioStarEmployee(biostar_user_id=f"N{tag}", name="Persona Norte", department=north),
                    BioStarEmployee(biostar_user_id=f"S{tag}", name="Persona Sur", department=south)])
        db.commit()
    perms = ["employees.view", "users.view", "users.create", "users.edit", "roles.view", "roles.create", "roles.edit",
             "roles.delete", "requests.view", "requests.approve"]
    role = client.post("/api/admin/access/roles", headers=admin, json={"name": f"Gerente sucursal {tag}", "scope_mode": "assigned",
                       "permissions": perms}).json()
    username = f"gerente{tag}"
    client.post("/api/admin/access/users", headers=admin, json={"username": username, "full_name": "Gerente Norte",
                "role_id": role["id"], "password": "Lince-Rojo-2026!", "departments": [north]})
    manager = _full_token(client, username, "Lince-Rojo-2026!")
    roles = {r["key"]: r for r in client.get("/api/admin/access/roles", headers=admin).json()}
    return SimpleNamespace(admin=admin, manager=manager, north=north, south=south, role=role, roles=roles, perms=perms, tag=tag)


def test_delegated_user_cannot_create_or_duplicate_roles_that_see_everyone(client, delegated):
    m = delegated.manager
    r = client.post("/api/admin/access/roles", headers=m, json={"name": f"Todo {delegated.tag}", "scope_mode": "all", "permissions": ["employees.view"]})
    assert r.status_code == 403 and "todo el personal" in r.json()["detail"]
    ok = client.post("/api/admin/access/roles", headers=m, json={"name": f"Asignado {delegated.tag}", "scope_mode": "assigned", "permissions": ["employees.view"]})
    assert ok.status_code == 201
    # Turning an «assigned» role into «all» is just as forbidden.
    up = client.put(f"/api/admin/access/roles/{ok.json()['id']}", headers=m, json={"name": f"Asignado {delegated.tag}", "scope_mode": "all", "permissions": ["employees.view"]})
    assert up.status_code == 403
    # Duplicating a role that sees everyone (Recursos Humanos) would be the same escalation.
    assert client.post(f"/api/admin/access/roles/{delegated.roles['rh']['id']}/duplicate", headers=m).status_code == 403
    # Built-in roles affect the whole company.
    sup = delegated.roles["supervisor"]
    assert client.put(f"/api/admin/access/roles/{sup['id']}", headers=m, json={"name": sup["name"], "scope_mode": "assigned",
                      "permissions": ["employees.view"]}).status_code == 403
    listed = {r["id"]: r for r in client.get("/api/admin/access/roles", headers=m).json()}
    assert listed[sup["id"]]["editable"] is False and listed[delegated.roles["rh"]["id"]]["assignable"] is False
    # The administrator still can.
    assert client.post("/api/admin/access/roles", headers=delegated.admin, json={"name": f"Todo admin {delegated.tag}", "scope_mode": "all",
                       "permissions": ["employees.view"]}).status_code == 201


def test_delegated_user_only_assigns_their_own_departments(client, delegated):
    m, role = delegated.manager, delegated.role
    options = client.get("/api/admin/access/scope-options", headers=m).json()
    assert options["departments"] == [delegated.north]
    base = {"full_name": "Persona Nueva", "role_id": role["id"], "password": GOOD}
    outside = client.post("/api/admin/access/users", headers=m, json={**base, "username": f"pn{uuid4().hex[:6]}", "departments": [delegated.south]})
    assert outside.status_code == 403 and delegated.south in outside.json()["detail"]
    rh = client.post("/api/admin/access/users", headers=m, json={**base, "username": f"pn{uuid4().hex[:6]}", "role_id": delegated.roles["rh"]["id"]})
    assert rh.status_code == 403
    inside = client.post("/api/admin/access/users", headers=m, json={**base, "username": f"pn{uuid4().hex[:6]}", "departments": [delegated.north]})
    assert inside.status_code == 201, inside.text
    # Nor can they widen their own scope.
    me = client.get("/api/auth/me", headers=m).json()
    mine = client.put(f"/api/admin/access/users/{me['id']}", headers=m, json={"full_name": "Gerente Norte", "role_id": role["id"],
                      "departments": [delegated.north, delegated.south], "active": True})
    assert mine.status_code == 403


def test_delegated_user_cannot_take_over_more_powerful_accounts(client, delegated):
    m, admin = delegated.manager, delegated.admin
    rh = client.post("/api/admin/access/users", headers=admin, json={"username": f"rh{uuid4().hex[:6]}", "full_name": "Recursos Humanos",
                     "role_id": delegated.roles["rh"]["id"], "password": GOOD}).json()
    south = client.post("/api/admin/access/users", headers=admin, json={"username": f"sur{uuid4().hex[:6]}", "full_name": "Jefe Sur",
                        "role_id": delegated.role["id"], "password": GOOD, "departments": [delegated.south]}).json()
    north = client.post("/api/admin/access/users", headers=admin, json={"username": f"nor{uuid4().hex[:6]}", "full_name": "Jefe Norte",
                        "role_id": delegated.role["id"], "password": GOOD, "departments": [delegated.north]}).json()
    # A temporary password would let the manager sign in as someone who sees more.
    assert client.post(f"/api/admin/access/users/{rh['id']}/reset-password", headers=m).status_code == 403
    assert client.post(f"/api/admin/access/users/{south['id']}/reset-password", headers=m).status_code == 403
    assert client.post(f"/api/admin/access/users/{north['id']}/reset-password", headers=m).status_code == 200
    rows = {u["id"]: u for u in client.get("/api/admin/access/users", headers=m).json()}
    assert rows[rh["id"]]["manageable"] is False and rows[north["id"]]["manageable"] is True
    # A role used by accounts outside their reach can't be edited by them either.
    assert client.put(f"/api/admin/access/roles/{delegated.role['id']}", headers=m, json={"name": delegated.role["name"],
                      "scope_mode": "assigned", "permissions": ["employees.view"]}).status_code == 403


# ------------------------------------------------------------------ 2. phone sessions
@pytest.fixture()
def phone(client, monkeypatch):
    monkeypatch.setattr(settings, "mobile_password_login", True)  # 0.9.1: off by default
    admin = _admin(client)
    tag = uuid4().hex[:6]
    with SessionLocal() as db:
        fence = Geofence(name=f"Planta {tag}", latitude=28.6353, longitude=-106.0889, radius_m=300, active=True,
                         allowed_user_ids=[], allowed_weekdays=[0, 1, 2, 3, 4, 5, 6])
        db.add(fence)
        db.add(BioStarEmployee(biostar_user_id=f"M{tag}", name="Rosa Martínez", department="Planta", disabled=False, expired=False))
        db.commit()
        fence_id = fence.id
    url = f"/api/admin/biostar/employees/M{tag}/mobile-account"
    username = f"rmartinez{tag}"
    r = client.post(url, headers=admin, json={"username": username, "password": GOOD, "enabled": True, "allowed_geofence_ids": [fence_id]})
    assert r.status_code == 201, r.text
    login = client.post("/api/mobile/v1/auth/login", json={"username": username, "password": GOOD, "device_id": f"tel-{tag}-0001", "platform": "android"})
    assert login.status_code == 200, login.text
    return SimpleNamespace(admin=admin, access=login.json()["access_token"], refresh=login.json()["refresh_token"], device=f"tel-{tag}-0001",
                           access_url=f"/api/admin/biostar/employees/M{tag}/mobile-access", fence_id=fence_id, username=username, tag=tag)


def _phone_dead(client, phone):
    me = client.get("/api/mobile/v1/me", headers=_h(phone.access))
    refresh = client.post("/api/mobile/v1/auth/refresh", json={"refresh_token": phone.refresh, "device_id": phone.device})
    return me.status_code == 401 and refresh.status_code == 401


def test_password_change_ends_phone_sessions_immediately(client, phone):
    assert client.get("/api/mobile/v1/me", headers=_h(phone.access)).status_code == 200
    r = client.put(phone.access_url, headers=phone.admin, json={"enabled": True, "allowed_geofence_ids": [phone.fence_id], "new_password": "Bosque-Claro-2026!"})
    assert r.status_code == 200 and r.json()["sessions_closed"] == 1
    assert _phone_dead(client, phone)
    with SessionLocal() as db:
        assert db.query(MobileSession).filter(MobileSession.device_id == phone.device).one().revoked_reason == "password_changed"
    again = client.post("/api/mobile/v1/auth/login", json={"username": phone.username, "password": "Bosque-Claro-2026!", "device_id": phone.device})
    assert again.status_code == 200


def test_suspending_mobile_access_ends_phone_sessions(client, phone):
    r = client.put(phone.access_url, headers=phone.admin, json={"enabled": False, "allowed_geofence_ids": [phone.fence_id]})
    assert r.status_code == 200 and r.json()["sessions_closed"] == 1
    assert _phone_dead(client, phone)


def test_session_that_escaped_revocation_still_dies_on_version_check(client, phone):
    """Defence in depth: even if a session row is not marked revoked, the account version no longer matches."""
    with SessionLocal() as db:
        user = db.query(AppUser).filter(AppUser.username == phone.username).one()
        user.token_version = int(user.token_version or 0) + 1  # e.g. changed by another process
        db.commit()
    assert _phone_dead(client, phone)


def test_biostar_deactivation_ends_phone_sessions(client, phone):
    from app.biostar_sync import revoke_inactive_mobile_access
    with SessionLocal() as db:
        emp = db.get(BioStarEmployee, (1, f"M{phone.tag}"))
        emp.disabled = True
        revoke_inactive_mobile_access(db)
        db.commit()
    assert _phone_dead(client, phone)


# ------------------------------------------------------------------ 3. two-step replay
def test_two_step_code_cannot_be_replayed_even_after_restart(client):
    name = f"jefa{uuid4().hex[:6]}"
    secret = pyotp.random_base32()
    with SessionLocal() as db:
        user = AppUser(username=name, full_name="Administradora", password_hash=hash_password(ADMIN_PASS), role=Role.ADMIN, active=True,
                       totp_enabled=True, totp_secret=account._encrypt(secret))
        db.add(user)
        db.commit()
    code = pyotp.TOTP(secret).now()
    first = client.post("/api/auth/login", json={"username": name, "password": ADMIN_PASS}).json()
    ok = client.post("/api/auth/login/mfa", json={"mfa_token": first["mfa_token"], "code": code})
    assert ok.status_code == 200
    # «Restart»: nothing in memory survives; the guard is in the database.
    with SessionLocal() as db:
        assert db.query(AppUser).filter(AppUser.username == name).one().totp_last_step is not None
    second = client.post("/api/auth/login", json={"username": name, "password": ADMIN_PASS}).json()
    replay = client.post("/api/auth/login/mfa", json={"mfa_token": second["mfa_token"], "code": code})
    assert replay.status_code in (401, 422)


# ------------------------------------------------------------------ 4. complete backups
def _installation(root: Path, marker: str) -> tuple[Path, str]:
    data = root / "data"
    (data / "security" / "tls").mkdir(parents=True)
    (data / "config").mkdir()
    (data / "branding").mkdir()
    (data / "security" / "settings.key").write_text(f"fernet-{marker}")
    (data / "security" / "secret.key").write_text(f"jwt-{marker}")
    (data / "security" / "tls" / "caneit.crt").write_text(f"cert-{marker}")
    (data / "security" / "tls" / "caneit.key").write_text(f"key-{marker}")
    (data / "config" / "caneit.env").write_text(f"HTTPS_PORT=8443\nMARCA={marker}\n", encoding="utf-8")
    (data / "branding" / "logo.png").write_bytes(b"\x89PNG\r\n\x1a\n" + marker.encode())
    (data / "logs").mkdir()
    (data / "logs" / "caneit.log").write_text("no viaja en el respaldo")
    db = data / "attendance.db"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE checadas (id INTEGER PRIMARY KEY, quien TEXT)")
    con.execute("INSERT INTO checadas (quien) VALUES (?)", (marker,))
    con.commit()
    con.close()
    return data, f"sqlite:///{db.as_posix()}"


def test_full_backup_restores_on_another_server(tmp_path):
    from app import full_backup
    src, src_url = _installation(tmp_path / "servidor-a", "A")
    dst, dst_url = _installation(tmp_path / "servidor-b", "B")
    info = full_backup.create_full_backup(GOOD, "prueba", database_url=src_url, data_dir=src, out_dir=tmp_path / "respaldos")
    path = tmp_path / "respaldos" / info["file"]
    assert path.suffix == ".caneitbk" and info["files"] >= 7
    raw = path.read_bytes()
    assert b"fernet-A" not in raw and b"CREATE TABLE" not in raw  # encrypted, not just zipped
    assert full_backup.read_header(path)["app_version"] == licensing.APP_VERSION
    with pytest.raises(full_backup.FullBackupError, match="Contraseña incorrecta"):
        full_backup.stage_restore(path, "Otra-Clave-Distinta-99", data_dir=dst)
    manifest = full_backup.stage_restore(path, GOOD, data_dir=dst)
    assert manifest["database"]["kind"] == "sqlite"
    assert (dst / "security" / "settings.key").read_text() == "fernet-B"  # nothing touched before apply
    result = full_backup.apply_staged_restore(data_dir=dst, database_url=dst_url)
    for name, value in (("security/settings.key", "fernet-A"), ("security/secret.key", "jwt-A"), ("security/tls/caneit.key", "key-A")):
        assert (dst / name).read_text() == value
    assert "MARCA=A" in (dst / "config" / "caneit.env").read_text(encoding="utf-8")
    con = sqlite3.connect(dst / "attendance.db")
    assert con.execute("SELECT quien FROM checadas").fetchall() == [("A",)]
    con.close()
    previous = Path(result["previous"])
    assert (previous / "security" / "settings.key").read_text() == "fernet-B" and (previous / "attendance.db").exists()
    assert (dst / "logs" / "caneit.log").exists() and not (dst / "restore" / "staging").exists()


def test_full_backup_detects_tampering_and_truncation(tmp_path):
    from app import full_backup
    src, src_url = _installation(tmp_path / "a", "A")
    dst, _ = _installation(tmp_path / "b", "B")
    path = Path(full_backup.create_full_backup(GOOD, database_url=src_url, data_dir=src, out_dir=tmp_path / "r")["path"])
    data = bytearray(path.read_bytes())
    tampered = tmp_path / "alterado.caneitbk"
    data[-40] ^= 0x01
    tampered.write_bytes(bytes(data))
    with pytest.raises(full_backup.FullBackupError):
        full_backup.stage_restore(tampered, GOOD, data_dir=dst)
    cut = tmp_path / "cortado.caneitbk"
    cut.write_bytes(path.read_bytes()[:-100])
    with pytest.raises(full_backup.FullBackupError):
        full_backup.stage_restore(cut, GOOD, data_dir=dst)
    with pytest.raises(full_backup.FullBackupError, match="no es un respaldo"):
        other = tmp_path / "otro.caneitbk"
        other.write_bytes(b"PK\x03\x04 cualquier cosa")
        full_backup.stage_restore(other, GOOD, data_dir=dst)
    assert not (dst / "restore" / "staging").exists()
    with pytest.raises(full_backup.FullBackupError):
        full_backup.create_full_backup("corta", database_url=src_url, data_dir=src, out_dir=tmp_path / "r")


def test_full_backup_from_a_newer_version_is_refused(tmp_path, monkeypatch):
    from app import full_backup
    src, src_url = _installation(tmp_path / "a", "A")
    dst, _ = _installation(tmp_path / "b", "B")
    monkeypatch.setattr(licensing, "APP_VERSION", "9.9.9")
    path = Path(full_backup.create_full_backup(GOOD, database_url=src_url, data_dir=src, out_dir=tmp_path / "r")["path"])
    monkeypatch.setattr(licensing, "APP_VERSION", "0.7.2")
    with pytest.raises(full_backup.FullBackupError, match="más nueva"):
        full_backup.stage_restore(path, GOOD, data_dir=dst)


def test_panel_creates_and_downloads_complete_backups_only(client, tmp_path, monkeypatch):
    admin = _admin(client)
    monkeypatch.setattr(settings, "backup_copy_dir", str(tmp_path / "externa"))
    r = client.post("/api/admin/system/backups/full", headers=admin, json={"password": GOOD})
    assert r.status_code == 200, r.text
    assert r.json()["external_copy"] and Path(r.json()["external_copy"]).exists()
    assert client.post("/api/admin/system/backups/full", headers=admin, json={"password": "corta"}).status_code == 422
    listing = client.get("/api/admin/system/backups", headers=admin).json()
    assert any(b["file"] == r.json()["file"] and b["kind"] == "full" for b in listing["backups"])
    dl = client.get(f"/api/admin/system/backups/{r.json()['file']}/download", headers=admin)
    assert dl.status_code == 200 and dl.content.startswith(b"CANEITBK")
    # 0.9.2: «Respaldar ahora» needs the backup password and always makes the encrypted full backup.
    monkeypatch.setattr(settings, "backup_password", "")
    assert client.post("/api/admin/system/backups", headers=admin).status_code == 409
    monkeypatch.setattr(settings, "backup_password", GOOD)
    now = client.post("/api/admin/system/backups", headers=admin)
    assert now.status_code == 200 and now.json()["file"].endswith(".caneitbk")


def test_wizard_restores_only_on_an_empty_local_installation(client, tmp_path):
    from app import full_backup
    src, src_url = _installation(tmp_path / "a", "A")
    path = Path(full_backup.create_full_backup(GOOD, database_url=src_url, data_dir=src, out_dir=tmp_path / "r")["path"])
    # This test database already has an administrator: the wizard refuses.
    r = client.post("/api/setup/restore", files={"file": ("r.caneitbk", path.read_bytes())}, data={"password": GOOD})
    assert r.status_code == 409


# ------------------------------------------------------------------ 5. one-to-one reconciliation
def test_report_matches_each_biostar_event_to_one_punch(client):
    from app.reports import collect_events
    tag = uuid4().hex[:6]
    uid = f"R{tag}"
    with SessionLocal() as db:
        fence = Geofence(name=f"Sitio {tag}", latitude=1, longitude=1, radius_m=100, active=True, allowed_user_ids=[], allowed_weekdays=[0, 1, 2, 3, 4, 5, 6])
        user = AppUser(username=f"r{tag}", full_name="Empleado Reporte", password_hash="x", role=Role.EMPLOYEE, active=True, biostar_user_id=uid)
        db.add_all([fence, user, BioStarEmployee(biostar_user_id=uid, name="Empleado Reporte")])
        db.flush()
        at = datetime(2026, 11, 20, 15, 0, 0, tzinfo=timezone.utc)
        # Two punches two seconds apart (double tap with different keys), only one reached BioStar X.
        for i, offset in enumerate((0, 2)):
            db.add(Punch(employee_id=user.id, geofence_id=fence.id, punch_type=PunchType.ENTRY, recorded_at=at + timedelta(seconds=offset),
                         latitude=1, longitude=1, accuracy_m=10, distance_m=0, idempotency_key=f"rep-{tag}-{i}", sync_status=SyncStatus.PENDING))
        db.add(BioStarEvent(event_id=f"ev-{tag}", occurred_at=at + timedelta(seconds=1), biostar_user_id=uid, is_mobile=True))
        # Another employee's punch with an exact reference.
        db.commit()
        events = collect_events(db, date(2026, 11, 20), date(2026, 11, 20), biostar_user_id=uid)
    sources = sorted(e["source"] for e in events)
    assert sources == ["mobile", "mobile_pending"], events  # before 0.7.2 both punches were hidden by the same event


def test_exact_event_reference_wins_over_time_proximity(client):
    from app.reports import collect_events
    tag = uuid4().hex[:6]
    uid = f"X{tag}"
    with SessionLocal() as db:
        fence = Geofence(name=f"Sitio {tag}", latitude=1, longitude=1, radius_m=100, active=True, allowed_user_ids=[], allowed_weekdays=[0, 1, 2, 3, 4, 5, 6])
        user = AppUser(username=f"x{tag}", full_name="Empleado Exacto", password_hash="x", role=Role.EMPLOYEE, active=True, biostar_user_id=uid)
        db.add_all([fence, user])
        db.flush()
        at = datetime(2026, 11, 21, 15, 0, 0, tzinfo=timezone.utc)
        db.add(Punch(employee_id=user.id, geofence_id=fence.id, punch_type=PunchType.ENTRY, recorded_at=at, latitude=1, longitude=1,
                     accuracy_m=10, distance_m=0, idempotency_key=f"ex-{tag}", sync_status=SyncStatus.SYNCED, biostar_event_ref=f"lejano-{tag}"))
        db.add_all([BioStarEvent(event_id=f"cercano-{tag}", occurred_at=at, biostar_user_id=uid, is_mobile=True),
                    BioStarEvent(event_id=f"lejano-{tag}", occurred_at=at + timedelta(seconds=2), biostar_user_id=uid, is_mobile=True)])
        db.commit()
        events = collect_events(db, date(2026, 11, 21), date(2026, 11, 21), biostar_user_id=uid)
    claimed = [e for e in events if e.get("punch_id")]
    assert len(claimed) == 1 and claimed[0]["ref"] == f"biostar:lejano-{tag}"
    assert len(events) == 2  # the other BioStar X event stays visible


# ------------------------------------------------------------------ 6. location risk, paging, rate limits
def test_location_risk_flags(client, phone):
    def punch(kind, lat, lon, acc, mock=False, key=None):
        body = {"punch_type": kind, "latitude": lat, "longitude": lon, "accuracy_m": acc, "idempotency_key": key or uuid4().hex}
        if mock is not None:
            body["mock_location"] = mock
        return client.post("/api/mobile/v1/punches", headers=_h(phone.access), json=body)
    first = punch("entry", 28.63531, -106.08891, 1.0, mock=None)
    assert first.status_code == 200, first.text
    with SessionLocal() as db:
        kinds = {f.kind for f in db.query(PunchFlag).filter(PunchFlag.punch_id == first.json()["id"])}
        assert {"location_unverified", "accuracy_suspicious"} <= kinds
        p = db.get(Punch, first.json()["id"])
        assert p.channel == "app"
        p.recorded_at = p.recorded_at - timedelta(minutes=10)
        db.commit()
    second = punch("exit", 28.63531, -106.08891, 12.0)
    with SessionLocal() as db:
        assert "same_coordinates" in {f.kind for f in db.query(PunchFlag).filter(PunchFlag.punch_id == second.json()["id"])}


def test_event_paging_reads_a_saturated_second_completely(monkeypatch):
    from app import biostar_events
    monkeypatch.setattr(settings, "biostar_event_page_size", 3)
    second = datetime(2026, 11, 22, 8, 0, 0, tzinfo=timezone.utc)
    rows = [{"id": str(9000 + i), "datetime": second.isoformat().replace("+00:00", "Z"), "user_id": {"user_id": "E1"},
             "device_id": {"id": "1"}, "event_type_id": {"code": "4865"}} for i in range(7)]
    calls = []

    class Fake:
        async def search_events(self, *, start, end, limit):
            calls.append((start, end, limit))
            return rows[:limit] if limit < len(rows) else rows

    stored = []
    monkeypatch.setattr(biostar_events, "_store", lambda db, page, codes: (stored.extend(r["id"] for r in page) or len(page), second if page else None))
    asyncio.run(biostar_events.read_range(None, Fake(), second, second + timedelta(minutes=5)))
    assert any(limit == biostar_events.SAME_SECOND_LIMIT for _, _, limit in calls)
    assert set(stored) == {r["id"] for r in rows}  # before 0.7.2, 4 of the 7 events of that second were skipped


def test_mobile_rate_limit_is_per_session_not_per_ip(monkeypatch):
    from fastapi import HTTPException
    from app import mobile_api
    mobile_api.RATE.clear()

    def req(token):
        return SimpleNamespace(headers={"authorization": f"Bearer {token}"} if token else {}, client=SimpleNamespace(host="127.0.0.1"))
    # 500 phones behind Cloudflare Tunnel: all requests arrive from 127.0.0.1.
    for i in range(500):
        mobile_api.rate_limit(req(f"token-de-prueba-numero-{i:04d}"))
    for _ in range(mobile_api.RATE_LIMIT_PER_MINUTE):
        mobile_api.rate_limit(req("token-de-un-solo-telefono-x"))
    with pytest.raises(HTTPException):
        mobile_api.rate_limit(req("token-de-un-solo-telefono-x"))
    mobile_api.RATE.clear()


# ------------------------------------------------------------------ 7. no external services required
def test_panel_does_not_depend_on_cdns_and_maps_can_be_switched_off(client, monkeypatch):
    page = client.get("/")
    csp = page.headers["content-security-policy"]
    assert "unpkg" not in csp and "unpkg" not in client.get("/static/index.html").text
    assert client.get("/static/vendor/leaflet-1.9.4/leaflet.js").status_code == 200
    assert "tile.openstreetmap.org" in csp
    monkeypatch.setattr(settings, "gis_online_maps", False)
    csp = client.get("/").headers["content-security-policy"]
    assert "openstreetmap" not in csp
    admin = _admin(client)
    assert client.get("/api/gis/config", headers=admin).json()["tile_url"] is None


def test_privacy_template_names_external_providers(client, monkeypatch):
    from app import privacy
    monkeypatch.setattr(settings, "gis_online_maps", True)
    with SessionLocal() as db:
        text_on = privacy.current_notice(db)["text"]
    monkeypatch.setattr(settings, "gis_online_maps", False)
    monkeypatch.setattr(settings, "gis_geocoding_enabled", False)
    with SessionLocal() as db:
        text_off = privacy.current_notice(db)["text"]
    assert "OpenStreetMap" in text_on and "OpenStreetMap" not in text_off
    assert "permanecen en los servidores del empleador" not in text_on


# ------------------------------------------------------------------ migration
def test_migration_0004_adds_columns_to_an_old_database(tmp_path):
    from app.migrations import run_migrations
    engine = create_engine(f"sqlite:///{tmp_path / 'vieja.db'}")
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE schema_migrations (version VARCHAR(40) PRIMARY KEY, description VARCHAR(200), applied_at TIMESTAMP, app_version VARCHAR(20))"))
        conn.execute(text("CREATE TABLE app_users (id INTEGER PRIMARY KEY, biostar_user_id VARCHAR(80), token_version INTEGER NOT NULL DEFAULT 0)"))
        conn.execute(text("CREATE TABLE mobile_sessions (id INTEGER PRIMARY KEY, app_user_id INTEGER, revoked_at DATETIME)"))
        conn.execute(text("CREATE TABLE punches (id INTEGER PRIMARY KEY, employee_id INTEGER, recorded_at TIMESTAMP, biostar_event_ref VARCHAR(120))"))
        conn.execute(text("INSERT INTO app_users (id, token_version) VALUES (1, 3)"))
        conn.execute(text("INSERT INTO mobile_sessions (app_user_id) VALUES (1)"))
    run_migrations(engine)
    cols = lambda t: {c["name"] for c in inspect(engine).get_columns(t)}
    assert "totp_last_step" in cols("app_users") and "channel" in cols("punches") and {"token_version", "revoked_reason"} <= cols("mobile_sessions")
    with engine.connect() as conn:  # existing phones keep working after the update
        assert conn.execute(text("SELECT token_version FROM mobile_sessions")).scalar() == 3

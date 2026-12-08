"""0.7.0: verificación en dos pasos, recuperación de contraseña, roles personalizados y bitácora de seguridad."""
from uuid import uuid4

import pyotp
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect, text

from app import account, licensing, main
from app.config import settings
from app.db import SessionLocal
from app.models import AccessRole, AppUser, BioStarEmployee, Role
from app.permissions import ALL_PERMISSIONS, BUILTIN_ROLES
from app.security import hash_password

ADMIN_PASS = "Admin-Seguro-2026!"


@pytest.fixture()
def client(monkeypatch):
    monkeypatch.setattr(licensing, "DEMO_SEATS", 10_000)
    main.FAILED_LOGINS.clear()
    account.forget_totp_steps()
    with TestClient(main.app) as c:
        yield c
    main.FAILED_LOGINS.clear()


def _h(token):
    return {"Authorization": f"Bearer {token}"}


def _new_admin(totp_secret=None):
    name = f"adm_{uuid4().hex[:8]}"
    with SessionLocal() as db:
        user = AppUser(username=name, full_name="Administradora Prueba", password_hash=hash_password(ADMIN_PASS), role=Role.ADMIN, active=True)
        db.add(user)
        db.commit()
        return name, user.id


def _code(secret):
    account.forget_totp_steps()  # each test step uses a fresh 30 s window
    return pyotp.TOTP(secret).now()


def _full_admin(client, monkeypatch):
    """An administrator with two-step verification enabled and a full session."""
    monkeypatch.setattr(settings, "require_admin_2fa", True)
    name, uid = _new_admin()
    first = client.post("/api/auth/login", json={"username": name, "password": ADMIN_PASS}).json()
    assert first["session_scope"] == "enroll"
    setup = client.post("/api/account/2fa/setup", headers=_h(first["access_token"]), json={"current_password": ADMIN_PASS}).json()
    enabled = client.post("/api/account/2fa/enable", headers=_h(first["access_token"]), json={"code": _code(setup["secret"])}).json()
    assert enabled["session_scope"] == "full"
    return name, uid, setup["secret"], enabled["access_token"], enabled["recovery_codes"]


def test_builtin_roles_exist_and_admin_role_has_everything(client):
    with SessionLocal() as db:
        roles = {r.key: r for r in db.query(AccessRole).all()}
    for spec in BUILTIN_ROLES:
        assert spec["key"] in roles and roles[spec["key"]].builtin
    assert sorted(roles["admin"].permissions) == sorted(ALL_PERMISSIONS)
    assert roles["admin"].require_2fa


def test_admin_must_enroll_and_then_signs_in_with_code(client, monkeypatch):
    monkeypatch.setattr(settings, "require_admin_2fa", True)
    name, _ = _new_admin()
    first = client.post("/api/auth/login", json={"username": name, "password": ADMIN_PASS}).json()
    token = first["access_token"]
    assert first["session_scope"] == "enroll"
    # Until two-step verification is active the session only reaches «Mi cuenta».
    assert client.get("/api/dashboard", headers=_h(token)).status_code == 403
    assert client.get("/api/auth/me", headers=_h(token)).json()["session_scope"] == "enroll"
    assert client.post("/api/account/2fa/setup", headers=_h(token), json={"current_password": "mala"}).status_code == 422
    setup = client.post("/api/account/2fa/setup", headers=_h(token), json={"current_password": ADMIN_PASS})
    assert setup.status_code == 200 and setup.json()["qr_svg"].lstrip().startswith("<")
    secret = setup.json()["secret"]
    assert client.post("/api/account/2fa/enable", headers=_h(token), json={"code": "000000"}).status_code == 422
    enabled = client.post("/api/account/2fa/enable", headers=_h(token), json={"code": _code(secret)}).json()
    assert len(enabled["recovery_codes"]) == 10 and enabled["session_scope"] == "full"
    # Enabling closes the old session.
    assert client.get("/api/dashboard", headers=_h(token)).status_code == 401
    assert client.get("/api/dashboard", headers=_h(enabled["access_token"])).status_code == 200

    step1 = client.post("/api/auth/login", json={"username": name, "password": ADMIN_PASS}).json()
    assert step1["mfa_required"] and "access_token" not in step1
    assert client.get("/api/dashboard", headers=_h(step1["mfa_token"])).status_code == 401
    assert client.post("/api/auth/login/mfa", json={"mfa_token": step1["mfa_token"], "code": "123456"}).status_code == 401
    ok = client.post("/api/auth/login/mfa", json={"mfa_token": step1["mfa_token"], "code": _code(secret)})
    assert ok.status_code == 200 and ok.json()["session_scope"] == "full"

    # A recovery code works exactly once.
    recovery = enabled["recovery_codes"][0]
    step = client.post("/api/auth/login", json={"username": name, "password": ADMIN_PASS}).json()
    assert client.post("/api/auth/login/mfa", json={"mfa_token": step["mfa_token"], "code": recovery}).status_code == 200
    step = client.post("/api/auth/login", json={"username": name, "password": ADMIN_PASS}).json()
    assert client.post("/api/auth/login/mfa", json={"mfa_token": step["mfa_token"], "code": recovery}).status_code == 401
    # Administrators cannot switch it off.
    assert client.post("/api/account/2fa/disable", headers=_h(ok.json()["access_token"]),
                       json={"current_password": ADMIN_PASS, "code": _code(secret)}).status_code == 409


def test_admin_resets_forgotten_password_with_authenticator(client, monkeypatch):
    name, uid, secret, token, codes = _full_admin(client, monkeypatch)
    bad = client.post("/api/auth/reset/totp", json={"username": name, "code": "111111", "new_password": "Nueva-Clave-2026!"})
    assert bad.status_code == 401
    weak = client.post("/api/auth/reset/totp", json={"username": name, "code": _code(secret), "new_password": "corta"})
    assert weak.status_code == 422
    ok = client.post("/api/auth/reset/totp", json={"username": name, "code": _code(secret), "new_password": "Nueva-Clave-2026!"})
    assert ok.status_code == 200
    assert client.get("/api/dashboard", headers=_h(token)).status_code == 401  # every session closed
    assert client.post("/api/auth/login", json={"username": name, "password": ADMIN_PASS}).status_code == 401
    assert client.post("/api/auth/login", json={"username": name, "password": "Nueva-Clave-2026!"}).json()["mfa_required"]
    # With a recovery code too.
    ok = client.post("/api/auth/reset/totp", json={"username": name, "code": codes[3], "new_password": "Otra-Clave-2026!"})
    assert ok.status_code == 200


def test_account_locks_after_repeated_failures(client, monkeypatch):
    monkeypatch.setattr(settings, "login_max_attempts", 5)
    name, uid = _new_admin()
    for _ in range(5):
        assert client.post("/api/auth/login", json={"username": name, "password": "Incorrecta-1!"}).status_code == 401
    locked = client.post("/api/auth/login", json={"username": name, "password": ADMIN_PASS})
    assert locked.status_code == 423 and "bloqueada" in locked.json()["detail"]
    with SessionLocal() as db:
        actions = [a for (a,) in db.execute(text("SELECT action FROM audit_logs WHERE entity_id = :i"), {"i": str(uid)})]
    # 0.9.1: the lock applies to the address the failures came from (auth.locked_ip), not to the whole account.
    assert "auth.locked_ip" in actions and actions.count("auth.login_failed") == 5


def _admin_token(client):
    name, _ = _new_admin()
    return client.post("/api/auth/login", json={"username": name, "password": ADMIN_PASS}).json()["access_token"]


def test_custom_role_permissions_are_enforced(client):
    admin = _h(_admin_token(client))
    role = client.post("/api/admin/access/roles", headers=admin, json={
        "name": f"Nómina {uuid4().hex[:4]}", "description": "Solo reportes", "scope_mode": "all",
        "permissions": ["reports.view", "reports.export", "inventado.x"]})
    assert role.status_code == 201, role.text
    assert role.json()["permissions"] == ["reports.view", "reports.export"]
    username = f"nom_{uuid4().hex[:6]}"
    created = client.post("/api/admin/access/users", headers=admin, json={
        "username": username, "full_name": "Persona de Nómina", "email": "nomina@example.com", "role_id": role.json()["id"]}).json()
    temp = created["temporary_password"]
    first = client.post("/api/auth/login", json={"username": username, "password": temp}).json()
    assert first["session_scope"] == "password"
    assert client.get("/api/admin/reports/attendance?date_from=2026-11-01&date_to=2026-11-30", headers=_h(first["access_token"])).status_code == 403
    changed = client.post("/api/account/password", headers=_h(first["access_token"]),
                          json={"current_password": temp, "new_password": "Cedro-Alto-2026!"}).json()
    user = _h(changed["access_token"])
    me = client.get("/api/auth/me", headers=user).json()
    assert me["permissions"] == ["reports.export", "reports.view"] and me["role_name"].startswith("Nómina")
    assert client.get("/api/admin/reports/attendance?date_from=2026-11-01&date_to=2026-11-30", headers=user).status_code == 200
    for path in ("/api/admin/access/users", "/api/admin/license", "/api/admin/system/health", "/api/admin/anomalies", "/api/admin/punches"):
        assert client.get(path, headers=user).status_code == 403, path
    assert client.post("/api/admin/geofences", headers=user, json={"name": "X", "latitude": 1, "longitude": 1}).status_code == 403

    # Changing the role closes the user's sessions so the new permissions apply right away.
    edit = client.put(f"/api/admin/access/roles/{role.json()['id']}", headers=admin, json={
        "name": role.json()["name"], "scope_mode": "all", "permissions": ["reports.view", "anomalies.view"]})
    assert edit.status_code == 200
    assert client.get("/api/auth/me", headers=user).status_code == 401
    # In use: cannot delete.
    assert client.delete(f"/api/admin/access/roles/{role.json()['id']}", headers=admin).status_code == 409


def test_no_privilege_escalation_and_locked_admin_role(client):
    admin = _h(_admin_token(client))
    roles = {r["key"]: r for r in client.get("/api/admin/access/roles", headers=admin).json()}
    assert client.put(f"/api/admin/access/roles/{roles['admin']['id']}", headers=admin, json={
        "name": "Administrador", "scope_mode": "all", "permissions": []}).status_code == 409
    assert client.delete(f"/api/admin/access/roles/{roles['rh']['id']}", headers=admin).status_code == 409
    manager_role = client.post("/api/admin/access/roles", headers=admin, json={
        "name": f"Jefe de usuarios {uuid4().hex[:4]}", "scope_mode": "all",
        "permissions": ["users.view", "users.create", "users.edit", "roles.view", "roles.create"]}).json()
    username = f"jefe_{uuid4().hex[:6]}"
    client.post("/api/admin/access/users", headers=admin, json={
        "username": username, "full_name": "Jefe", "role_id": manager_role["id"], "password": "Faro-Norte-2026!"})
    login = client.post("/api/auth/login", json={"username": username, "password": "Faro-Norte-2026!"}).json()
    token = client.post("/api/account/password", headers=_h(login["access_token"]), json={
        "current_password": "Faro-Norte-2026!", "new_password": "Faro-Norte-2027!"}).json()["access_token"]
    jefe = _h(token)
    # Cannot create a role with permissions it does not hold, nor hand out the Administrador role.
    assert client.post("/api/admin/access/roles", headers=jefe, json={"name": f"Super {uuid4().hex[:4]}", "scope_mode": "all",
                       "permissions": ["license.edit"]}).status_code == 403
    assert client.post("/api/admin/access/users", headers=jefe, json={"username": f"x_{uuid4().hex[:6]}", "full_name": "Equis",
                       "role_id": roles["admin"]["id"]}).status_code == 403
    assert client.post("/api/admin/access/users", headers=jefe, json={"username": f"x_{uuid4().hex[:6]}", "full_name": "Equis",
                       "role_id": roles["rh"]["id"]}).status_code == 403
    # Cannot touch administrator accounts.
    admins = [u for u in client.get("/api/admin/access/users", headers=jefe).json() if u["is_admin"]]
    assert client.post(f"/api/admin/access/users/{admins[0]['id']}/reset-password", headers=jefe).status_code == 403


def test_request_to_admin_flow(client):
    admin = _h(_admin_token(client))
    roles = {r["key"]: r for r in client.get("/api/admin/access/roles", headers=admin).json()}
    username = f"sup_{uuid4().hex[:6]}"
    client.post("/api/admin/access/users", headers=admin, json={"username": username, "full_name": "Supervisora",
                "role_id": roles["supervisor"]["id"], "departments": ["Ventas"]})
    generic = client.post("/api/auth/reset/request", json={"username": "no-existe"}).json()
    sent = client.post("/api/auth/reset/request", json={"username": username, "note": "Olvidé la contraseña"}).json()
    assert generic["message"] == sent["message"]  # no account enumeration
    pending = [r for r in client.get("/api/admin/access/requests", headers=admin).json() if r["username"] == username]
    assert len(pending) == 1 and pending[0]["note"] == "Olvidé la contraseña"
    approved = client.post(f"/api/admin/access/requests/{pending[0]['id']}/approve", headers=admin).json()
    session = client.post("/api/auth/login", json={"username": username, "password": approved["temporary_password"]}).json()
    assert session["session_scope"] == "password"
    assert client.post(f"/api/admin/access/requests/{pending[0]['id']}/approve", headers=admin).status_code == 404


def test_email_reset_link_is_single_use(client, monkeypatch):
    sent = {}

    async def fake_send(subject, body, to=None):
        sent.update(subject=subject, body=body, to=to)
    monkeypatch.setattr(settings, "smtp_host", "smtp.example.com")
    monkeypatch.setattr(settings, "smtp_from", "asistencia@example.com")
    monkeypatch.setattr(settings, "panel_public_url", "https://asistencia.example.com")
    monkeypatch.setattr("app.notify.send_email", fake_send)
    admin = _h(_admin_token(client))
    roles = {r["key"]: r for r in client.get("/api/admin/access/roles", headers=admin).json()}
    username = f"rh_{uuid4().hex[:6]}"
    client.post("/api/admin/access/users", headers=admin, json={"username": username, "full_name": "Recursos Humanos",
                "email": f"{username}@example.com", "role_id": roles["rh"]["id"]})
    assert client.get("/api/auth/reset/options").json()["email"] is True
    r = client.post("/api/auth/reset/email", json={"username": username})
    assert r.status_code == 200 and sent["to"] == f"{username}@example.com"
    token = sent["body"].split("?reset=")[1].split()[0]
    assert "https://asistencia.example.com/?reset=" in sent["body"]
    ok = client.post("/api/auth/reset/email/confirm", json={"token": token, "new_password": "Correo-Nueva-2026!"})
    assert ok.status_code == 200
    again = client.post("/api/auth/reset/email/confirm", json={"token": token, "new_password": "Correo-Otra-2026!"})
    assert again.status_code == 410
    assert client.post("/api/auth/login", json={"username": username, "password": "Correo-Nueva-2026!"}).status_code == 200


def test_security_log_and_csv(client):
    admin = _h(_admin_token(client))
    client.post("/api/auth/login", json={"username": "fantasma", "password": "Nada-1234!"})
    rows = client.get("/api/admin/security-log?outcome=failed", headers=admin).json()
    assert rows and all(r["failed"] for r in rows)
    assert any(r["action"] == "auth.login_failed" and r["ip"] for r in rows)
    logins = client.get("/api/admin/security-log?category=login&outcome=ok", headers=admin).json()
    assert logins and all(r["action"].startswith("auth.") for r in logins)
    csv_text = client.get("/api/admin/security-log/export.csv", headers=admin).text
    assert csv_text.startswith("﻿Fecha y hora,Evento,Resultado")


def test_roles_with_assigned_scope_only_see_their_people(client):
    admin = _h(_admin_token(client))
    dept = f"Planta-{uuid4().hex[:4]}"
    mine, other = f"P{uuid4().hex[:7]}", f"Q{uuid4().hex[:7]}"
    with SessionLocal() as db:
        db.add_all([BioStarEmployee(biostar_user_id=mine, name="Operaria", department=dept),
                    BioStarEmployee(biostar_user_id=other, name="Chofer", department="Logística")])
        db.commit()
    role = client.post("/api/admin/access/roles", headers=admin, json={"name": f"Jefe de planta {uuid4().hex[:4]}",
                       "scope_mode": "assigned", "permissions": ["employees.view"]}).json()
    username = f"jp_{uuid4().hex[:6]}"
    client.post("/api/admin/access/users", headers=admin, json={"username": username, "full_name": "Jefe Planta",
                "role_id": role["id"], "password": "Rio-Bravo-2026!", "departments": [dept]})
    login = client.post("/api/auth/login", json={"username": username, "password": "Rio-Bravo-2026!"}).json()
    token = client.post("/api/account/password", headers=_h(login["access_token"]), json={
        "current_password": "Rio-Bravo-2026!", "new_password": "Rio-Bravo-2027!"}).json()["access_token"]
    ids = {e["biostar_user_id"] for e in client.get("/api/admin/biostar/employees", headers=_h(token)).json()}
    assert mine in ids and other not in ids
    # Scope «all» sees everyone.
    client.put(f"/api/admin/access/roles/{role['id']}", headers=admin, json={"name": role["name"], "scope_mode": "all",
               "permissions": ["employees.view"]})
    login = client.post("/api/auth/login", json={"username": username, "password": "Rio-Bravo-2027!"}).json()
    ids = {e["biostar_user_id"] for e in client.get("/api/admin/biostar/employees", headers=_h(login["access_token"])).json()}
    assert {mine, other} <= ids


def test_last_admin_cannot_be_demoted(client):
    # Leave exactly one active administrator (a fresh one), restoring the others afterwards.
    keep_name, keep = _new_admin()
    with SessionLocal() as db:
        others = [a.id for a in db.query(AppUser).filter(AppUser.role == Role.ADMIN, AppUser.active.is_(True), AppUser.id != keep).all()]
        for uid in others:
            db.get(AppUser, uid).active = False
        db.commit()
    try:
        _last_admin_checks(client, keep_name, keep)
    finally:
        with SessionLocal() as db:
            for uid in others:
                db.get(AppUser, uid).active = True
            db.commit()


def _last_admin_checks(client, username, keep):
    token = client.post("/api/auth/login", json={"username": username, "password": ADMIN_PASS}).json()["access_token"]
    other_name, other_id = _new_admin()
    other = client.post("/api/auth/login", json={"username": other_name, "password": ADMIN_PASS}).json()["access_token"]
    roles = {r["key"]: r for r in client.get("/api/admin/access/roles", headers=_h(token)).json()}
    # Two admins: demoting one is allowed; then the remaining one is protected.
    ok = client.put(f"/api/admin/access/users/{other_id}", headers=_h(token), json={"full_name": "Ex admin", "role_id": roles["rh"]["id"], "active": True})
    assert ok.status_code == 200, ok.text
    blocked = client.put(f"/api/admin/access/users/{keep}", headers=_h(token), json={"full_name": "Yo", "role_id": roles["rh"]["id"], "active": True})
    assert blocked.status_code == 409
    assert other  # silence


def test_service_manager_local_reset_writes_audit(client, monkeypatch):
    from app import manager
    name, uid, secret, token, _ = _full_admin(client, monkeypatch)
    monkeypatch.setattr(manager, "_log", lambda *_: None)
    result = manager._local_reset(uid, True, True)
    assert result["temporary_password"]
    with SessionLocal() as db:
        user = db.get(AppUser, uid)
        assert user.must_change_password and not user.totp_enabled and user.totp_secret is None
        actions = {a for (a,) in db.execute(text("SELECT action FROM audit_logs WHERE entity_id = :i"), {"i": str(uid)})}
    assert {"manager.reset_password", "manager.reset_2fa"} <= actions
    assert client.get("/api/dashboard", headers=_h(token)).status_code == 401
    session = client.post("/api/auth/login", json={"username": name, "password": result["temporary_password"]}).json()
    assert session["session_scope"] == "password"


def test_migration_0003_adds_columns_to_old_tables(tmp_path):
    from app.migrations import _m0003_security_columns
    engine = create_engine(f"sqlite:///{(tmp_path / 'old.db').as_posix()}")
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE app_users (id INTEGER PRIMARY KEY, username VARCHAR(80), role VARCHAR(20))"))
        conn.execute(text("CREATE TABLE audit_logs (id INTEGER PRIMARY KEY, action VARCHAR(80))"))
        conn.execute(text("INSERT INTO app_users (username, role) VALUES ('viejo', 'ADMIN')"))
        _m0003_security_columns(conn)
        _m0003_security_columns(conn)  # idempotent
    columns = {c["name"] for c in inspect(engine).get_columns("app_users")}
    assert {"access_role_id", "totp_enabled", "token_version", "must_change_password", "locked_until"} <= columns
    assert "ip" in {c["name"] for c in inspect(engine).get_columns("audit_logs")}
    with engine.connect() as conn:
        assert conn.execute(text("SELECT totp_enabled, token_version FROM app_users")).one() == (0, 0)


def test_panel_loads_access_script_with_version():
    from pathlib import Path
    html = (Path(main.__file__).parent / "static" / "index.html").read_text(encoding="utf-8")
    assert f"/static/access.js?v={licensing.APP_VERSION}" in html
    assert 'data-view="access"' in html and 'data-view="security"' in html and "admin-only" not in html

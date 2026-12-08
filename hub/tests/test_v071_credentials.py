"""0.7.1: usuarios y contraseñas predecibles bloqueados; dos pasos obligatorio desde el asistente inicial."""
from uuid import uuid4

import pyotp
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app import account, licensing, main
from app.config import settings
from app.credential_policy import common_passwords, password_problems, username_problems
from app.db import Base, SessionLocal, get_db
from app.models import AppUser, BioStarEmployee, Role
from app.security import hash_password

ADMIN_PASS = "Admin-Seguro-2026!"
GOOD_PASS = "Tigre-Azul-Montaña-77"


def _h(token):
    return {"Authorization": f"Bearer {token}"}


def _code(secret):
    account.forget_totp_steps()
    return pyotp.TOTP(secret).now()


@pytest.fixture()
def client(monkeypatch):
    monkeypatch.setattr(licensing, "DEMO_SEATS", 10_000)
    main.FAILED_LOGINS.clear()
    account.forget_totp_steps()
    with TestClient(main.app) as c:
        yield c
    main.FAILED_LOGINS.clear()


@pytest.fixture()
def fresh(tmp_path, monkeypatch):
    """An installation with no administrator yet (first run)."""
    monkeypatch.setattr(settings, "require_admin_2fa", True)
    account.forget_totp_steps()
    engine = create_engine(f"sqlite:///{tmp_path / 'fresh.db'}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    from app.migrations import run_migrations
    run_migrations(engine)  # as at startup: creates the principal company
    Fresh = sessionmaker(bind=engine)

    def override():
        db = Fresh()
        try:
            yield db
        finally:
            db.close()
    main.app.dependency_overrides[get_db] = override
    yield TestClient(main.app, base_url="https://testserver")
    main.app.dependency_overrides.clear()


def _admin_token(username=None, name="Administradora Prueba"):
    username = username or f"jefa{uuid4().hex[:6]}"
    with SessionLocal() as db:
        db.add(AppUser(username=username, full_name=name, password_hash=hash_password(ADMIN_PASS), role=Role.ADMIN, active=True))
        db.commit()
    return username


# ------------------------------------------------------------------ policy
@pytest.mark.parametrize("name", ["admin", "Admin", "ADMIN1", "adm1n", "administrador", "Administrator", "superadmin",
                                  "admin_empresa", "jadmin", "root", "r00t", "sysroot", "sa", "test1", "guest_2",
                                  "usuario01", "soporte-ti", "demo", "operador", "sysadmin", "biostar", "caneit"])
def test_reserved_usernames_are_refused(name):
    assert username_problems(name), name


@pytest.mark.parametrize("name", ["jperez", "maria.lopez", "rh-norte", "director", "lgarcia2"])
def test_personal_usernames_are_accepted(name):
    assert username_problems(name) == [], name


def test_leaked_list_is_bundled_and_loaded():
    words = common_passwords()
    assert len(words) > 29_000
    assert {"password", "123456", "qwerty", "contrasena", "mexico"} <= words


@pytest.mark.parametrize("pw", ["Password2026!", "P@ssw0rd!", "Mexico123#", "Qwerty2026!", "Contraseña2026!",
                                "Dragon-2026!!", "Abcdef-12345!", "Aaaa-Bbbb-2026!"])
def test_common_or_leaked_passwords_are_refused(pw):
    assert password_problems(pw), pw


def test_password_must_not_contain_user_name_or_person_name_or_product():
    assert password_problems("Jperez-Lago-2026!", username="jperez")
    assert password_problems("Gonzalez-Lago-93!", full_name="María González")
    assert password_problems("Biostar-Lago-93!")
    assert password_problems(GOOD_PASS, username="jperez", full_name="Juan Pérez") == []


# ------------------------------------------------------------------ first-run wizard
def test_wizard_refuses_admin_username_and_leaked_password(fresh):
    body = {"username": "admin", "full_name": "Directora General", "password": GOOD_PASS}
    r = fresh.post("/api/setup/admin", json=body)
    assert r.status_code == 422 and "admin" in r.json()["detail"]
    r = fresh.post("/api/setup/admin", json={**body, "username": "director", "password": "Password2026!"})
    assert r.status_code == 422 and "común" in r.json()["detail"]
    assert fresh.get("/api/setup/status").json()["admin_exists"] is False


def test_live_credential_check(fresh):
    r = fresh.post("/api/setup/check-credentials", json={"username": "Administrador", "full_name": "Ana Ruiz", "password": "P@ssw0rd!"}).json()
    assert r["username"] and r["password"]
    ok = fresh.post("/api/setup/check-credentials", json={"username": "aruiz", "full_name": "Ana Ruiz", "password": GOOD_PASS}).json()
    assert ok == {"username": [], "password": []}
    remote = fresh.post("/api/setup/check-credentials", json={"username": "x", "password": "y"}, headers={"CF-Connecting-IP": "200.1.1.1"})
    assert remote.status_code == 403
    fresh.post("/api/setup/admin", json={"username": "aruiz", "full_name": "Ana Ruiz", "password": GOOD_PASS})
    assert fresh.post("/api/setup/check-credentials", json={"username": "aruiz", "password": GOOD_PASS}).status_code in (403, 409)


def test_wizard_admin_must_enable_two_step_before_continuing(fresh):
    created = fresh.post("/api/setup/admin", json={"username": "director", "full_name": "Directora General", "password": GOOD_PASS})
    assert created.status_code == 201, created.text
    data = created.json()
    assert data["session_scope"] == "enroll"
    enroll = _h(data["access_token"])
    # Nothing else in the wizard or the panel works until 2FA is on.
    assert fresh.post("/api/setup/complete", headers=enroll).status_code == 403
    assert fresh.get("/api/admin/license", headers=enroll).status_code == 403
    setup = fresh.post("/api/account/2fa/setup", headers=enroll, json={"current_password": GOOD_PASS}).json()
    assert setup["qr_svg"].startswith("<svg") or "<svg" in setup["qr_svg"]
    enabled = fresh.post("/api/account/2fa/enable", headers=enroll, json={"code": _code(setup["secret"])}).json()
    assert enabled["session_scope"] == "full" and len(enabled["recovery_codes"]) >= 8
    full = _h(enabled["access_token"])
    from app.config import settings as _settings
    _old = _settings.backup_password
    _settings.backup_password = "Respaldo-Seguro-2026"
    try:
        assert fresh.post("/api/setup/complete", headers=full).status_code == 200
    finally:
        _settings.backup_password = _old
    # Next login asks for the code.
    login = fresh.post("/api/auth/login", json={"username": "director", "password": GOOD_PASS}).json()
    assert login.get("mfa_required") is True


# ------------------------------------------------------------------ users created later
def test_panel_users_follow_the_same_rules(client):
    name = _admin_token()
    token = client.post("/api/auth/login", json={"username": name, "password": ADMIN_PASS}).json()["access_token"]
    admin = _h(token)
    roles = client.get("/api/admin/access/roles", headers=admin).json()
    role_id = next(r["id"] for r in roles if r.get("key") == "supervisor" or r["name"].lower().startswith("supervisor"))
    bad_user = client.post("/api/admin/access/users", headers=admin, json={"username": "administrador2", "full_name": "Persona Nueva",
                           "role_id": role_id, "password": GOOD_PASS})
    assert bad_user.status_code == 422
    bad_pass = client.post("/api/admin/access/users", headers=admin, json={"username": f"pn{uuid4().hex[:6]}", "full_name": "Persona Nueva",
                           "role_id": role_id, "password": "Welcome2026!"})
    assert bad_pass.status_code == 422
    # A temporary password generated by the system passes its own policy.
    temp = client.post("/api/admin/access/users", headers=admin, json={"username": f"pn{uuid4().hex[:6]}", "full_name": "Persona Nueva",
                       "role_id": role_id}).json()["temporary_password"]
    assert password_problems(temp) == []
    # Changing your own password: leaked ones are refused too.
    r = client.post("/api/account/password", headers=admin, json={"current_password": ADMIN_PASS, "new_password": "Iloveyou2026!"})
    assert r.status_code == 422


def test_mobile_accounts_follow_the_same_rules(client):
    name = _admin_token()
    admin = _h(client.post("/api/auth/login", json={"username": name, "password": ADMIN_PASS}).json()["access_token"])
    emp = f"M{uuid4().hex[:7]}"
    with SessionLocal() as db:
        db.add(BioStarEmployee(biostar_user_id=emp, name="Rosa Martínez", disabled=False, expired=False))
        db.commit()
    url = f"/api/admin/biostar/employees/{emp}/mobile-account"
    assert client.post(url, headers=admin, json={"username": "test01", "password": GOOD_PASS}).status_code == 422
    assert client.post(url, headers=admin, json={"username": f"rmartinez{uuid4().hex[:4]}", "password": "Martinez-Lago-93!"}).status_code == 422
    ok = client.post(url, headers=admin, json={"username": f"rmartinez{uuid4().hex[:4]}", "password": GOOD_PASS})
    assert ok.status_code == 201, ok.text


def test_old_admin_username_is_flagged_and_can_be_changed(client):
    old = f"admin{uuid4().hex[:4]}"
    _admin_token(old)
    token = client.post("/api/auth/login", json={"username": old, "password": ADMIN_PASS}).json()["access_token"]
    me = client.get("/api/auth/me", headers=_h(token)).json()
    assert me["weak_username"] is True
    assert client.post("/api/account/username", headers=_h(token), json={"new_username": "root", "current_password": ADMIN_PASS}).status_code == 422
    assert client.post("/api/account/username", headers=_h(token), json={"new_username": "jlopez", "current_password": "mala"}).status_code == 422
    new = f"jlopez{uuid4().hex[:4]}"
    r = client.post("/api/account/username", headers=_h(token), json={"new_username": new, "current_password": ADMIN_PASS})
    assert r.status_code == 200 and r.json()["username"] == new and r.json()["weak_username"] is False
    # Same session keeps working; the new name logs in, the old one no longer exists.
    assert client.get("/api/auth/me", headers=_h(token)).json()["username"] == new
    assert client.post("/api/auth/login", json={"username": new, "password": ADMIN_PASS}).status_code == 200
    assert client.post("/api/auth/login", json={"username": old, "password": ADMIN_PASS}).status_code == 401

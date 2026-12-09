"""Audit findings 4 to 8: company rules on the phone's public endpoints, supervisors kept to their area, one license
for the whole service, several servers sharing the work, and the panel e-mail kept unique by the database."""
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from sqlalchemy import create_engine
from sqlalchemy.exc import IntegrityError

from app import leader, licensing, settings_store
from app.config import settings
from app.db import SessionLocal
from app.models import AccessRole, AppSetting, AppUser, BioStarEmployee, MobileAccessPolicy, Role, SupervisorScope, Tenant
from app.security import hash_password
from app.tenancy import DEFAULT_TENANT_ID, set_tenant
from tests.test_v100_tenancy import PASSWORD, _login, _other_company
from tests.test_v090_mobile_app import _activate, _code_from, client, outbox  # noqa: F401  (fixtures)


# ------------------------------------------------------------------ 4
def test_activation_and_refresh_follow_the_company_rules(client, outbox):
    tid, admin, fence = _other_company()
    with SessionLocal() as db:
        set_tenant(db, tid)
        settings_store.save(db, {"mobile_refresh_token_days": 7}, actor_id=None)
    assert settings.mobile_refresh_token_days != 7  # the platform keeps its own
    h = _login(client, admin, PASSWORD)
    employee = client.post("/api/admin/directory/employees", headers=h, json={"name": "Eva Sol"}).json()
    created = client.post(f"/api/admin/biostar/employees/{employee['id']}/mobile-account", headers=h, json={
        "username": f"eva.{uuid4().hex[:6]}", "enabled": True, "allowed_punch_types": ["entry", "exit"],
        "allowed_geofence_ids": [fence], "send_invitation": True}).json()
    device = f"phone-eva-{uuid4().hex[:8]}"
    activated = _activate(client, _code_from(created), device=device)
    assert activated.status_code == 200, activated.text

    def days_left(tokens):
        return (datetime.fromisoformat(tokens["refresh_expires_at"]) - datetime.now(timezone.utc)).days

    assert days_left(activated.json()) == 6  # 7 days minus a few seconds
    renewed = client.post("/api/mobile/v1/auth/refresh", json={"refresh_token": activated.json()["refresh_token"], "device_id": device})
    assert renewed.status_code == 200 and days_left(renewed.json()) == 6


# ------------------------------------------------------------------ 5
def test_a_supervisor_only_edits_employees_of_their_area(client):
    tid, admin, _ = _other_company()
    h = _login(client, admin, PASSWORD)
    mine = client.post("/api/admin/directory/employees", headers=h, json={"name": "Ana Almacén", "department": "Almacén"}).json()
    other = client.post("/api/admin/directory/employees", headers=h, json={"name": "Beto Ventas", "department": "Ventas"}).json()
    email = f"super-{uuid4().hex[:6]}@otra.mx"
    with SessionLocal() as db:
        set_tenant(db, tid)
        role = AccessRole(key=f"almacen-{uuid4().hex[:6]}", name="Jefe de almacén", scope_mode="assigned",
                          permissions=["employees.view", "employees.edit"])
        db.add(role)
        db.flush()
        boss = AppUser(username=f"super{uuid4().hex[:6]}", full_name="Jefe Almacén", email=email, role=Role.SUPERVISOR,
                       password_hash=hash_password(PASSWORD), access_role_id=role.id)
        db.add(boss)
        db.flush()
        db.add(SupervisorScope(app_user_id=boss.id, departments=["Almacén"]))
        db.commit()
    s = _login(client, email, PASSWORD)
    ok = client.put(f"/api/admin/directory/employees/{mine['id']}", headers=s, json={"name": "Ana Almacén", "department": "Almacén"})
    assert ok.status_code == 200, ok.text
    denied = client.put(f"/api/admin/directory/employees/{other['id']}", headers=s, json={"name": "Beto", "disabled": True})
    assert denied.status_code == 403
    with SessionLocal() as db:
        set_tenant(db, tid)
        assert not db.query(BioStarEmployee).filter(BioStarEmployee.biostar_user_id == other["id"]).one().disabled


# ------------------------------------------------------------------ 6
def test_the_license_counts_every_company(monkeypatch):
    companies = [_other_company()[0] for _ in range(2)]
    with SessionLocal() as db:
        before = licensing.seats_used(db)
    users = []
    for tid in companies:
        with SessionLocal() as db:
            set_tenant(db, tid)
            for _ in range(2):
                user = AppUser(username=f"e{uuid4().hex[:8]}", full_name="Empleado", password_hash="x", role=Role.EMPLOYEE)
                db.add(user)
                db.flush()
                db.add(MobileAccessPolicy(app_user_id=user.id, enabled=True))
                users.append(user.id)
            db.commit()
    with SessionLocal() as db:
        set_tenant(db, companies[0])  # a punch is evaluated inside the employee's company
        assert licensing.seats_used(db) == before + 4
        status = licensing.evaluate(db)
        monkeypatch.setattr(status, "seats_allowed", before + 3)
        assert licensing.within_seats(db, users[0], status)
    with SessionLocal() as db:
        set_tenant(db, companies[1])
        assert not licensing.within_seats(db, users[-1], status)  # the last one enabled, in another company


# ------------------------------------------------------------------ 7
@pytest.fixture()
def lease(monkeypatch):
    with SessionLocal() as db:
        db.query(AppSetting).filter(AppSetting.key == leader.KEY).delete()
        db.commit()
    monkeypatch.setitem(leader._state, "checked", 0.0)
    yield
    with SessionLocal() as db:
        db.query(AppSetting).filter(AppSetting.key == leader.KEY).delete()
        db.commit()


def test_only_one_server_runs_the_scheduled_jobs(monkeypatch, lease):
    now = datetime.now(timezone.utc).timestamp()
    monkeypatch.setattr(leader, "ME", "servidor-a")
    assert leader._claim(now) is True and leader._claim(now + 10) is True  # it renews its own lease
    monkeypatch.setattr(leader, "ME", "servidor-b")
    assert leader._claim(now + 20) is False  # A is alive: B waits
    assert leader._claim(now + 10 + leader.TTL + 1) is True  # A stopped without letting go: B takes over
    monkeypatch.setattr(leader, "ME", "servidor-a")
    assert leader._claim(now + leader.TTL + 20) is False
    monkeypatch.setattr(leader, "ME", "servidor-b")
    leader.release()
    monkeypatch.setattr(leader, "ME", "servidor-a")
    assert leader._claim(now + leader.TTL + 30) is True  # a clean stop hands over at once


def test_a_server_picks_up_settings_saved_by_another(monkeypatch):
    tid, _, _ = _other_company()
    with SessionLocal() as db:
        settings_store.load_overrides(db)
    assert settings_store.refresh_if_changed() is False
    with SessionLocal() as db:  # what another server's save leaves in the database
        db.add(AppSetting(key=f"t{tid}:cfg:max_gps_accuracy_m", value="77.0"))
        db.merge(AppSetting(key=settings_store.VERSION_KEY, value=uuid4().hex))
        db.commit()
    assert settings_store.refresh_if_changed() is True
    from app.config import TENANT_OVERRIDES
    assert TENANT_OVERRIDES[tid]["max_gps_accuracy_m"] == 77.0


def test_the_settings_key_can_come_from_the_environment(monkeypatch):
    from cryptography.fernet import Fernet
    key = Fernet.generate_key().decode()
    monkeypatch.setenv("CANEIT_SETTINGS_KEY", key)
    sealed = settings_store.encrypt("secreto")
    assert Fernet(key.encode()).decrypt(sealed[4:].encode()) == b"secreto"  # another server with the same key reads it


# ------------------------------------------------------------------ 8
def test_the_database_keeps_panel_emails_unique():
    email = f"dup-{uuid4().hex[:6]}@ejemplo.mx"
    first, second = _other_company()[0], _other_company()[0]
    with SessionLocal() as db:
        set_tenant(db, first)
        db.add(AppUser(username="jefe", full_name="Jefe", email=email, role=Role.ADMIN, password_hash="x"))
        db.add(AppUser(username="emp1", full_name="Empleado", email=email, role=Role.EMPLOYEE, password_hash="x"))
        db.commit()
    with SessionLocal() as db:
        set_tenant(db, second)
        db.add(AppUser(username="otro", full_name="Otro", email=email.upper(), role=Role.SUPERVISOR, password_hash="x"))
        with pytest.raises(IntegrityError):
            db.commit()


def test_a_company_and_its_administrator_are_created_together(client, monkeypatch):
    from app import platform_admin
    _, taken, _ = _other_company()
    mine = _login(client, settings.bootstrap_admin_username, settings.bootstrap_admin_password)
    monkeypatch.setattr(platform_admin, "ensure_email_free", lambda *a, **k: None)  # as if both requests passed the check
    slug = f"nueva-{uuid4().hex[:6]}"
    r = client.post("/api/admin/platform/companies", headers=mine,
                    json={"name": "Nueva", "slug": slug, "admin_name": "Admin", "admin_email": taken})
    assert r.status_code == 409, r.text
    with SessionLocal() as db:
        assert db.query(Tenant).filter(Tenant.slug == slug).first() is None  # no company left without an administrator


def test_a_race_on_the_same_email_gets_a_clear_answer(client, monkeypatch):
    from app import account
    _, taken, _ = _other_company()
    tid, admin, _ = _other_company()
    h = _login(client, admin, PASSWORD)
    monkeypatch.setattr(account, "ensure_email_free", lambda *a, **k: None)
    r = client.put("/api/account/profile", headers=h, json={"email": taken})
    assert r.status_code == 409 and "correo" in r.json()["detail"]


def test_migration_0013_waits_while_two_panel_accounts_share_an_email(tmp_path):
    from app.db import Base
    from app.migrations import MigrationDeferred, _m0013_unique_panel_email
    engine = create_engine(f"sqlite:///{tmp_path / 'vieja.db'}")
    Base.metadata.create_all(engine)
    from sqlalchemy.orm import Session
    with Session(engine) as db:
        db.add(Tenant(id=1, slug="p", name="P"))
        db.add_all([AppUser(tenant_id=1, username=n, full_name="X", email="Mismo@correo.mx", role=Role.ADMIN, password_hash="x")
                    for n in ("a", "b")])
        db.commit()
    with engine.begin() as conn, pytest.raises(MigrationDeferred, match="mismo@correo.mx"):
        _m0013_unique_panel_email(conn)

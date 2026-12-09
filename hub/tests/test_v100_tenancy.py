"""1.0.0 (SaaS): each company only sees and changes its own data."""
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.config import settings
from app.db import SessionLocal
from app.models import AppUser, Geofence, Punch, PunchType, Role, Tenant
from app.security import hash_password
from app.tenancy import DEFAULT_TENANT_ID, set_tenant
from tests.test_v090_mobile_app import client, outbox  # noqa: F401  (fixtures)

PASSWORD = "Otra-Empresa-2026!x"


def _other_company():
    """A second company with its own administrator and geofence."""
    tag = uuid4().hex[:8]
    with SessionLocal() as db:
        tenant = Tenant(slug=f"otra-{tag}", name=f"Otra {tag}")
        db.add(tenant)
        db.flush()
        set_tenant(db, tenant.id)
        admin = AppUser(username="admin", full_name="Admin otra", email=f"admin-{tag}@otra.mx",
                        password_hash=hash_password(PASSWORD), role=Role.ADMIN)
        fence = Geofence(name=f"Planta {tag}", latitude=19.43, longitude=-99.13, radius_m=50)
        db.add_all([admin, fence])
        db.commit()
        return tenant.id, admin.email, fence.id  # a company's panel users sign in with their e-mail


def _login(client, username, password):
    r = client.post("/api/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def test_new_rows_take_the_session_company_and_reads_stay_inside_it():
    tenant_id, _, fence_id = _other_company()
    with SessionLocal() as db:
        set_tenant(db, DEFAULT_TENANT_ID)
        assert db.get(Geofence, fence_id) is None
        assert fence_id not in {f.id for f in db.query(Geofence).all()}
        assert db.query(Geofence).filter(Geofence.id == fence_id).update({"active": False}) == 0
    with SessionLocal() as db:
        set_tenant(db, tenant_id)
        assert db.get(Geofence, fence_id).active is True
        fence = Geofence(name="Nueva", latitude=1, longitude=1, radius_m=30)
        db.add(fence)
        db.commit()
        assert fence.tenant_id == tenant_id


def test_a_session_cannot_write_another_company_rows():
    tenant_id, _, _ = _other_company()
    with SessionLocal() as db:
        set_tenant(db, tenant_id)
        db.add(Geofence(name="Intrusa", latitude=1, longitude=1, radius_m=30, tenant_id=DEFAULT_TENANT_ID))
        with pytest.raises(RuntimeError, match="otra empresa"):
            db.flush()
    with SessionLocal() as db:
        set_tenant(db, tenant_id)
        with pytest.raises(RuntimeError, match="otra empresa"):
            set_tenant(db, DEFAULT_TENANT_ID)


def test_admin_panel_never_shows_or_changes_another_company():
    tenant_id, other_admin, other_fence = _other_company()
    from app.main import app
    with TestClient(app) as client:
        mine = _login(client, settings.bootstrap_admin_username, settings.bootstrap_admin_password)
        theirs = _login(client, other_admin, PASSWORD)

        assert other_fence not in {f["id"] for f in client.get("/api/admin/geofences", headers=mine).json()}
        assert other_admin not in {u["username"] for u in client.get("/api/admin/users", headers=mine).json()}
        body = {"name": "Robada", "latitude": 1, "longitude": 1, "radius_m": 50}
        assert client.put(f"/api/admin/geofences/{other_fence}", headers=mine, json=body).status_code == 404
        assert client.delete(f"/api/admin/geofences/{other_fence}", headers=mine).status_code == 404

        assert [f["id"] for f in client.get("/api/admin/geofences", headers=theirs).json()] == [other_fence]
        created = client.post("/api/admin/geofences", headers=theirs, json=body)
        assert created.status_code == 201, created.text
    with SessionLocal() as db:
        assert db.get(Geofence, created.json()["id"]).tenant_id == tenant_id
        assert db.get(Geofence, other_fence).active is True


def test_punch_list_is_per_company():
    tenant_id, other_admin, other_fence = _other_company()
    with SessionLocal() as db:
        set_tenant(db, tenant_id)
        worker = AppUser(username=f"emp-{uuid4().hex[:8]}", full_name="Empleado", password_hash="x", role=Role.EMPLOYEE)
        db.add(worker)
        db.flush()
        db.add(Punch(employee_id=worker.id, geofence_id=other_fence, punch_type=PunchType.ENTRY, latitude=19.43,
                     longitude=-99.13, accuracy_m=5, distance_m=1, idempotency_key=uuid4().hex))
        db.commit()
        worker_id = worker.id
    from app.main import app
    with TestClient(app) as client:
        mine = _login(client, settings.bootstrap_admin_username, settings.bootstrap_admin_password)
        theirs = _login(client, other_admin, PASSWORD)
        assert worker_id not in {p.get("employee_id") for p in _rows(client.get("/api/admin/punches", headers=mine).json())}
        assert worker_id in {p.get("employee_id") for p in _rows(client.get("/api/admin/punches", headers=theirs).json())}


def _rows(body):
    return body["items"] if isinstance(body, dict) else body



def test_login_and_phone_activation_are_recorded_in_the_user_company(client, outbox):
    from app.models import AuditLog, BioStarEmployee, MobileSession
    from tests.test_v090_mobile_app import _activate, _code_from
    tenant_id, other_admin, other_fence = _other_company()
    bid = f"T{uuid4().hex[:8]}"
    with SessionLocal() as db:
        set_tenant(db, tenant_id)
        db.add(BioStarEmployee(biostar_user_id=bid, name="Empleada Otra", email="otra@ejemplo.mx", department="Planta"))
        db.commit()
    theirs = _login(client, other_admin, PASSWORD)
    created = client.post(f"/api/admin/biostar/employees/{bid}/mobile-account", headers=theirs, json={
        "username": f"otra.{uuid4().hex[:6]}", "enabled": True, "allowed_punch_types": ["entry", "exit"],
        "allowed_geofence_ids": [other_fence], "send_invitation": True})
    assert created.status_code == 201, created.text
    device = f"phone-otra-{uuid4().hex[:8]}"
    assert _activate(client, _code_from(created.json()), device=device).status_code == 200
    with SessionLocal() as db:
        last_login = db.query(AuditLog).filter(AuditLog.action == "auth.login").order_by(AuditLog.id.desc()).first()
        assert last_login.tenant_id == tenant_id
        assert db.query(MobileSession).filter(MobileSession.device_id == device).one().tenant_id == tenant_id


def test_each_company_has_its_own_rules_and_cannot_touch_platform_settings():
    _, other_admin, _ = _other_company()
    from app.main import app
    with TestClient(app) as client:
        mine = _login(client, settings.bootstrap_admin_username, settings.bootstrap_admin_password)
        theirs = _login(client, other_admin, PASSWORD)
        shared = client.get("/api/admin/system/settings", headers=mine).json()
        before = shared["rules"]["max_gps_accuracy_m"]

        r = client.put("/api/admin/system/settings/rules", headers=theirs, json={"max_gps_accuracy_m": before + 7})
        assert r.status_code == 200, r.text
        assert r.json()["values"]["max_gps_accuracy_m"] == before + 7
        assert client.get("/api/admin/system/settings", headers=theirs).json()["rules"]["max_gps_accuracy_m"] == before + 7
        assert client.get("/api/admin/system/settings", headers=mine).json()["rules"]["max_gps_accuracy_m"] == before
        assert settings.max_gps_accuracy_m == before  # outside a request: the shared value

        r = client.put("/api/admin/system/settings/backups", headers=theirs, json={"backup_retention_days": 3})
        assert r.status_code == 422 and "proveedor" in r.text
        assert "backups" not in {g for g, v in client.get("/api/admin/system/settings", headers=theirs).json().items() if v}


def test_company_settings_survive_a_restart():
    from app import settings_store
    from app.config import TENANT_OVERRIDES
    tenant_id, _, _ = _other_company()
    with SessionLocal() as db:
        set_tenant(db, tenant_id)
        settings_store.save(db, {"shift_max_hours": 11}, actor_id=None)
    TENANT_OVERRIDES.clear()
    with SessionLocal() as db:
        settings_store.load_overrides(db)
    assert TENANT_OVERRIDES[tenant_id]["shift_max_hours"] == 11


def test_custom_roles_and_user_names_are_per_company_and_built_in_roles_are_shared():
    _, other_admin, _ = _other_company()
    from app.main import app
    with TestClient(app) as client:
        mine = _login(client, settings.bootstrap_admin_username, settings.bootstrap_admin_password)
        theirs = _login(client, other_admin, PASSWORD)
        name = f"Nómina {uuid4().hex[:4]}"
        body = {"name": name, "description": "", "permissions": ["punches.view"], "scope_mode": "all", "require_2fa": False}
        created = client.post("/api/admin/access/roles", headers=theirs, json=body)
        assert created.status_code == 201, created.text
        assert name not in {r["name"] for r in client.get("/api/admin/access/roles", headers=mine).json()}
        assert client.post("/api/admin/access/roles", headers=mine, json=body).status_code == 201  # same name, other company

        their_roles = client.get("/api/admin/access/roles", headers=theirs).json()
        built_in = next(r for r in their_roles if r["builtin"] and r["key"] != "admin")
        edit = {**body, "name": built_in["name"]}
        assert client.put(f"/api/admin/access/roles/{built_in['id']}", headers=theirs, json=edit).status_code == 403

        # "admin" is the principal company's user name too; e-mails sign in and cannot repeat across companies
        user = {"username": "admin", "full_name": "Otra persona", "role_id": created.json()["id"],
                "email": other_admin, "password": "Clave-Segura-2026!x"}
        assert client.post("/api/admin/access/users", headers=theirs, json=user).status_code == 409
        user["email"] = f"rh-{uuid4().hex[:6]}@otra.mx"
        user["username"] = "recursos"
        assert client.post("/api/admin/access/users", headers=theirs, json={**user, "email": None}).status_code == 422
        r = client.post("/api/admin/access/users", headers=theirs, json=user)
        assert r.status_code == 201, r.text


def test_server_backups_license_and_biostar_are_only_for_the_principal_company():
    _, other_admin, _ = _other_company()
    from app.main import app
    with TestClient(app) as client:
        mine = _login(client, settings.bootstrap_admin_username, settings.bootstrap_admin_password)
        theirs = _login(client, other_admin, PASSWORD)
        for path in ("/api/admin/system/overview", "/api/admin/system/logs", "/api/admin/system/backups",
                     "/api/admin/license", "/api/admin/integrations/biostar/status"):
            assert client.get(path, headers=theirs).status_code == 403, path
        assert client.post("/api/admin/biostar/sync", headers=theirs).status_code == 403
        brand = {"company_name": "Otra", "tagline": "x", "primary_color": "#123456"}
        assert client.put("/api/admin/branding", json=brand, headers=theirs).status_code == 200  # its own brand, after sign-in
        assert client.get("/api/branding").json()["primary_color"] != "#123456"  # the login page keeps the platform's
        assert client.get("/api/admin/system/settings", headers=theirs).status_code == 200
        assert client.get("/api/admin/system/health", headers=mine).status_code == 200


def test_retention_runs_for_each_company_with_its_own_days():
    from datetime import datetime, timedelta, timezone
    from app import privacy, settings_store
    from app.models import AttendanceAttempt
    tenant_id, _, _ = _other_company()
    old = datetime.now(timezone.utc) - timedelta(days=40)
    with SessionLocal() as db:
        set_tenant(db, tenant_id)
        settings_store.save(db, {"rejected_attempt_retention_days": 30}, actor_id=None)
        db.add(AttendanceAttempt(latitude=1, longitude=1, reason="prueba", attempted_at=old))
        db.commit()
    with SessionLocal() as db:
        db.add(AttendanceAttempt(latitude=1, longitude=1, reason="prueba", attempted_at=old))
        db.commit()
    assert settings.rejected_attempt_retention_days != 30
    results = privacy.apply_retention_all_companies()
    assert results[tenant_id]["attempts_deleted"] == 1
    with SessionLocal() as db:
        set_tenant(db, DEFAULT_TENANT_ID)
        assert db.query(AttendanceAttempt).filter(AttendanceAttempt.attempted_at == old).count() == 1


def test_each_company_has_its_own_privacy_notice():
    _, other_admin, _ = _other_company()
    from app.main import app
    with TestClient(app) as client:
        mine = _login(client, settings.bootstrap_admin_username, settings.bootstrap_admin_password)
        theirs = _login(client, other_admin, PASSWORD)
        before = client.get("/api/privacy/notice", headers=mine).json()
        text = "Aviso de privacidad de la otra empresa. " * 10
        assert client.put("/api/admin/privacy/notice", headers=theirs, json={"text": text}).status_code == 200
        assert client.get("/api/privacy/notice", headers=theirs).json()["text"] == text.strip()
        after = client.get("/api/privacy/notice", headers=mine).json()
        assert (after["text"], after["version"]) == (before["text"], before["version"])  # nobody here must accept again

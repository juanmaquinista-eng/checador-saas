"""1.0.0 (SaaS): employees added in the panel or from CSV, without BioStar X."""
from uuid import uuid4

from fastapi.testclient import TestClient

from app.db import SessionLocal
from app.models import BioStarEmployee, Tenant
from tests.test_v100_tenancy import PASSWORD, _login, _other_company
from tests.test_v090_mobile_app import _activate, _code_from, client, outbox  # noqa: F401  (fixtures)


def test_company_adds_an_employee_and_activates_the_phone_without_biostar(client, outbox):
    _, admin, fence = _other_company()
    h = _login(client, admin, PASSWORD)
    r = client.post("/api/admin/directory/employees", headers=h, json={"name": "Ana Ruiz", "email": "Ana@Otra.mx", "department": "Ventas"})
    assert r.status_code == 201, r.text
    employee = r.json()
    assert employee["id"].startswith("L-") and employee["source"] == "local" and employee["email"] == "ana@otra.mx"
    assert client.post("/api/admin/directory/employees", headers=h, json={"name": "Otra Ana", "email": "ana@otra.mx"}).status_code == 409

    listed = client.get("/api/admin/biostar/employees", headers=h).json()
    assert [e["biostar_user_id"] for e in (listed["items"] if isinstance(listed, dict) else listed)] == [employee["id"]]

    created = client.post(f"/api/admin/biostar/employees/{employee['id']}/mobile-account", headers=h, json={
        "username": f"ana.{uuid4().hex[:6]}", "enabled": True, "allowed_punch_types": ["entry", "exit"],
        "allowed_geofence_ids": [fence], "send_invitation": True})
    assert created.status_code == 201, created.text
    assert _activate(client, _code_from(created.json()), device=f"phone-ana-{uuid4().hex[:8]}").status_code == 200

    off = client.put(f"/api/admin/directory/employees/{employee['id']}", headers=h, json={"name": "Ana Ruiz", "disabled": True})
    assert off.status_code == 200 and off.json()["disabled"] is True


def test_csv_import_is_all_or_nothing(client):
    _, admin, _ = _other_company()
    h = _login(client, admin, PASSWORD)
    bad = "nombre;correo;departamento\nLuis Peña;luis@otra.mx;Obra\n;sin-nombre@otra.mx;Obra\n"
    r = client.post("/api/admin/directory/import", headers=h, json={"csv": bad})
    assert r.status_code == 200 and r.json()["created"] == 0 and r.json()["errors"] == [{"line": 3, "error": "Revisa el nombre (mínimo 2 letras)."}]
    good = "﻿Nombre,Correo,Teléfono,Departamento,Puesto\nLuis Peña,luis@otra.mx,555,Obra,Cabo\nMar Díaz,,,Obra,\n"
    r = client.post("/api/admin/directory/import", headers=h, json={"csv": good})
    assert r.json() == {"created": 2, "errors": []}
    again = client.post("/api/admin/directory/import", headers=h, json={"csv": good}).json()
    assert again["created"] == 0 and "luis@otra.mx" in again["errors"][0]["error"]
    assert client.post("/api/admin/directory/import", headers=h, json={"csv": "correo\nx@y.mx\n"}).status_code == 422


def test_biostar_sync_never_touches_panel_employees(monkeypatch):
    import asyncio
    from app.biostar import BioStarClient
    from app.biostar_sync import synchronize_directory
    from tests.test_v040_middleware import memory_session

    async def fake_list_users(self, **kwargs):
        return [{"user_id": "E-1", "name": "Activa"}]

    monkeypatch.setattr(BioStarClient, "list_users", fake_list_users)
    _, Session = memory_session()
    with Session() as db:
        db.add_all([BioStarEmployee(biostar_user_id="E-2", name="Baja en BioStar", expired=False),
                    BioStarEmployee(biostar_user_id="L-0000000001", source="local", name="Alta en el panel", expired=False)])
        db.commit()
        assert asyncio.run(synchronize_directory(db, actor_id=None))["removed"] == 1
        assert db.get(BioStarEmployee, (1, "E-2")).disabled is True
        assert db.get(BioStarEmployee, (1, "L-0000000001")).disabled is False


def test_companies_without_biostar_do_not_see_it_nor_the_license(client):
    tenant_id, admin, _ = _other_company()
    h = _login(client, admin, PASSWORD)
    me = client.get("/api/auth/me", headers=h).json()
    assert not {"license.view", "integration.view", "integration.edit", "employees.sync"} & set(me["permissions"])
    assert {"employees.view", "employees.create"} <= set(me["permissions"])
    with SessionLocal() as db:
        db.get(Tenant, tenant_id).biostar_enabled = True
        db.commit()
    me = client.get("/api/auth/me", headers=h).json()
    assert {"integration.view", "employees.sync"} <= set(me["permissions"]) and "integration.edit" not in me["permissions"]


def test_platform_admin_creates_suspends_and_switches_biostar_for_a_company(client):
    from app.config import settings
    theirs_id, other_admin, _ = _other_company()
    platform = _login(client, settings.bootstrap_admin_username, settings.bootstrap_admin_password)
    slug = f"acme-{uuid4().hex[:6]}"
    r = client.post("/api/admin/platform/companies", headers=platform, json={
        "name": "Acme", "slug": slug, "admin_name": "Rosa Acme", "admin_email": f"Rosa@{slug}.mx"})
    assert r.status_code == 201, r.text
    company = r.json()
    assert company["biostar_enabled"] is False and company["temporary_password"]
    assert client.post("/api/admin/platform/companies", headers=platform, json={
        "name": "Acme 2", "slug": slug, "admin_name": "Otra", "admin_email": f"otra@{slug}.mx"}).status_code == 409

    login = client.post("/api/auth/login", json={"username": f"rosa@{slug}.mx", "password": company["temporary_password"]})
    assert login.status_code == 200 and login.json()["session_scope"] == "password"  # must change it first

    assert client.get("/api/admin/platform/companies", headers=_login(client, other_admin, PASSWORD)).status_code == 403
    r = client.patch(f"/api/admin/platform/companies/{company['id']}", headers=platform, json={"biostar_enabled": True})
    assert r.status_code == 200 and r.json()["biostar_enabled"] is True

    theirs = _login(client, other_admin, PASSWORD)
    assert client.patch(f"/api/admin/platform/companies/{theirs_id}", headers=platform, json={"active": False}).status_code == 200
    assert client.get("/api/admin/geofences", headers=theirs).status_code == 403
    assert client.patch("/api/admin/platform/companies/1", headers=platform, json={"active": False}).status_code == 409

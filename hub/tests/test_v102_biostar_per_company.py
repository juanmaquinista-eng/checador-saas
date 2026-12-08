"""1.0.0 (SaaS): each company connects its own BioStar X; the platform configures it, the company sees and syncs it."""
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect, text

from app import settings_store
from app.biostar import BioStarClient
from app.config import current_tenant, settings
from app.db import SessionLocal
from app.models import BioStarEmployee, Tenant
from app.tenancy import DEFAULT_TENANT_ID, set_tenant
from tests.test_biostar_connection_config import valid_payload
from tests.test_v100_tenancy import PASSWORD, _login, _other_company


def _with_biostar(enabled=True):
    tid, admin, _ = _other_company()
    with SessionLocal() as db:
        db.get(Tenant, tid).biostar_enabled = enabled
        db.commit()
    return tid, admin


def test_a_company_never_uses_the_platform_biostar(monkeypatch):
    tid, _ = _with_biostar()
    monkeypatch.setattr(settings, "biostar_base_url", "https://plataforma.local")
    token = current_tenant.set(tid)
    try:
        assert settings.biostar_base_url == "" and settings.biostar_sync_enabled is False
        assert BioStarClient().configured is False
    finally:
        current_tenant.reset(token)
    assert settings.biostar_base_url == "https://plataforma.local"


def test_platform_configures_a_company_biostar_and_the_company_sees_and_syncs_it(monkeypatch):
    tid, client_admin = _with_biostar()
    off_tid, _ = _with_biostar(enabled=False)
    from app.main import app

    async def fake_list_users(self, **kwargs):
        assert self.base_url == "https://biostar.cliente.mx"  # the company's own server
        return [{"user_id": "1", "name": "Persona del cliente"}]

    monkeypatch.setattr(BioStarClient, "list_users", fake_list_users)
    with TestClient(app) as client:
        platform = _login(client, settings.bootstrap_admin_username, settings.bootstrap_admin_password)
        platform_url = settings.biostar_base_url
        acting = {**platform, "X-CANEIT-Company": str(tid)}
        payload = valid_payload(base_url="https://biostar.cliente.mx", user_sync_enabled=False)
        r = client.put("/api/admin/integrations/biostar/config", headers=acting, json=payload)
        assert r.status_code == 200, r.text
        assert settings.biostar_base_url == platform_url  # the platform's own connection is untouched
        assert client.get("/api/admin/integrations/biostar/status", headers=acting).json()["base_url"] == "https://biostar.cliente.mx"

        mine = _login(client, client_admin, PASSWORD)
        status = client.get("/api/admin/integrations/biostar/status", headers=mine).json()
        assert status["base_url"] == "https://biostar.cliente.mx" and status["password_configured"] is True
        assert client.put("/api/admin/integrations/biostar/config", headers=mine, json=payload).status_code == 403
        assert client.put("/api/admin/system/settings/biostar", headers=mine,
                          json={"biostar_base_url": "https://otro.mx"}).status_code == 404
        assert client.get("/api/admin/integrations/biostar/status",
                          headers={**mine, "X-CANEIT-Company": str(DEFAULT_TENANT_ID)}).status_code == 403
        assert client.get("/api/admin/integrations/biostar/status",
                          headers={**platform, "X-CANEIT-Company": str(off_tid)}).status_code == 403

        r = client.post("/api/admin/biostar/sync", headers=mine)  # the company syncs by itself
        assert r.status_code == 200, r.text
    with SessionLocal() as db:
        set_tenant(db, tid)
        with pytest.raises(settings_store.SettingsError):  # only the platform writes a company's connection
            settings_store.save(db, {"biostar_base_url": "https://otro.mx"}, actor_id=None)
        assert [e.name for e in db.query(BioStarEmployee).filter(BioStarEmployee.biostar_user_id == "1")] == ["Persona del cliente"]


def test_the_same_biostar_id_exists_once_per_company():
    first, _ = _with_biostar()
    second, _ = _with_biostar()
    for tid in (first, second):
        with SessionLocal() as db:
            set_tenant(db, tid)
            db.add(BioStarEmployee(biostar_user_id="77", name=f"Empresa {tid}", expired=False))
            db.commit()
    with SessionLocal() as db:
        set_tenant(db, second)
        assert [e.name for e in db.query(BioStarEmployee).filter(BioStarEmployee.biostar_user_id == "77")] == [f"Empresa {second}"]


def test_migration_0010_keeps_the_directory_of_old_databases(tmp_path):
    from app.migrations import run_migrations
    engine = create_engine(f"sqlite:///{tmp_path/'old.db'}")
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE biostar_employees (biostar_user_id VARCHAR(80) PRIMARY KEY, name VARCHAR(160), "
                          "disabled BOOLEAN NOT NULL DEFAULT 0, expired BOOLEAN NOT NULL DEFAULT 0, synced_at DATETIME NOT NULL)"))
        conn.execute(text("CREATE INDEX ix_biostar_employees_name ON biostar_employees (name)"))
        conn.execute(text("INSERT INTO biostar_employees (biostar_user_id, name, synced_at) VALUES ('5', 'Antigua', '2026-01-01')"))
        conn.execute(text("CREATE TABLE schema_migrations (version VARCHAR(40) PRIMARY KEY, description VARCHAR(200), applied_at DATETIME, app_version VARCHAR(20))"))
        for v in ("0001", "0002", "0003", "0004", "0005", "0006"):
            conn.execute(text("INSERT INTO schema_migrations VALUES (:v, 'x', '2026-01-01', '0.9.3')"), {"v": v})
    assert run_migrations(engine)["applied"][-1] == "0010"
    assert inspect(engine).get_pk_constraint("biostar_employees")["constrained_columns"] == ["tenant_id", "biostar_user_id"]
    with engine.connect() as conn:
        assert conn.execute(text("SELECT tenant_id, biostar_user_id, name, source FROM biostar_employees")).one() == (1, "5", "Antigua", "biostar")


def test_background_jobs_run_once_per_company_with_its_own_settings():
    import asyncio
    from app import main
    on, _ = _with_biostar()
    off, _ = _with_biostar(enabled=False)
    seen = {}

    async def work(db):
        seen[db.info["tenant_id"]] = (current_tenant.get(), settings.biostar_base_url)
        if db.info["tenant_id"] == on:
            raise RuntimeError("una empresa que falla no detiene a las demás")

    asyncio.run(main._for_each_biostar_company(work))
    assert seen[on] == (on, "") and off not in seen and DEFAULT_TENANT_ID in seen
    assert current_tenant.get() is None

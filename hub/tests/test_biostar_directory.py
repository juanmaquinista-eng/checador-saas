import asyncio
from datetime import datetime, timezone

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.biostar import BioStarClient
from app.biostar_sync import normalize_biostar_employee, source_employee_status, synchronize_directory
from app.db import Base
from app.models import BioStarEmployee, AppUser, BioStarSyncRun


def test_biostar_list_users_uses_documented_v2_search(monkeypatch):
    client = BioStarClient()
    captured = {}

    async def fake_request(method, path, **kwargs):
        captured.update(method=method, path=path, body=kwargs.get("json"))
        return {"UserCollection": {"total": 1, "rows": [{"user_id": "EMP-10", "name": "Ana Ejemplo"}]}}

    monkeypatch.setattr(client, "request", fake_request)
    rows = asyncio.run(client.list_users(user_group_id="1", limit=0))

    assert captured["method"] == "POST"
    assert captured["path"] == "v2/users/search"
    assert captured["body"] == {
        "limit": 0,
        "search_text": None,
        "user_group_id": "1",
        "order_by": "user_id:false",
    }
    assert rows[0]["user_id"] == "EMP-10"


def test_normalizer_keeps_directory_fields_and_ignores_credentials():
    employee = normalize_biostar_employee({
        "user_id": "EMP-20",
        "name": "María López",
        "email": "maria@example.test",
        "department": "Operaciones",
        "user_title": "Técnica",
        "user_group_id": {"id": "4", "name": "Sucursal Norte"},
        "disabled": "false",
        "pin": "DO_NOT_STORE",
        "fingerprint_templates": ["DO_NOT_STORE"],
        "card_data": "DO_NOT_STORE",
    })
    assert employee["biostar_user_id"] == "EMP-20"
    assert employee["name"] == "María López"
    assert employee["disabled"] is False
    assert "pin" not in employee
    assert "fingerprint_templates" not in employee
    assert "card_data" not in employee


def test_directory_sync_upserts_employees_and_updates_local_display_name(monkeypatch):
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)
    rows = [{
        "user_id": "EMP-30", "name": "Nombre Original", "department": "Ventas",
        "disabled": False, "expiry_datetime": "2099-12-31T23:59:00Z", "last_modified": 10,
    }]

    async def fake_list_users(self, *, user_group_id="1", search_text=None, limit=0):
        return rows

    monkeypatch.setattr(BioStarClient, "list_users", fake_list_users)

    with Session() as db:
        db.add(AppUser(username="empleado30", full_name="Nombre anterior", password_hash="hash", biostar_user_id="EMP-30"))
        db.commit()
        first = asyncio.run(synchronize_directory(db, actor_id=None, trigger="manual"))
        assert first["created"] == 1
        local = db.query(AppUser).filter_by(biostar_user_id="EMP-30").one()
        assert local.full_name == "Nombre Original"

        rows[0] = {**rows[0], "name": "Nombre Actualizado", "last_modified": 11}
        second = asyncio.run(synchronize_directory(db, actor_id=None, trigger="scheduled"))
        assert second["updated"] == 1
        assert db.query(BioStarEmployee).count() == 1
        assert db.query(BioStarSyncRun).count() == 2
        assert local.full_name == "Nombre Actualizado"

    Base.metadata.drop_all(engine)
    engine.dispose()


def test_source_disabled_or_expired_blocks_mobile_eligibility():
    class Source:
        disabled = True
        expired = False
        start_datetime = None
        expiry_datetime = None

    assert source_employee_status(Source()) == "disabled"

    Source.disabled = False
    Source.expired = True
    assert source_employee_status(Source()) == "expired"

    Source.expired = False
    Source.start_datetime = "2099-01-01T00:00:00Z"
    assert source_employee_status(Source()) == "not_yet_active"

    Source.start_datetime = None
    Source.expiry_datetime = "2000-01-01T00:00:00Z"
    assert source_employee_status(Source()) == "expired"



def test_list_users_rejects_unexpected_empty_envelope(monkeypatch):
    client = BioStarClient()

    async def fake_request(method, path, **kwargs):
        return {"UserCollection": {"total": 5}}

    monkeypatch.setattr(client, "request", fake_request)
    try:
        asyncio.run(client.list_users(user_group_id="1", limit=0))
    except Exception as exc:
        assert "no contiene UserCollection.rows" in str(exc)
    else:
        raise AssertionError("Una respuesta incompleta no debe interpretarse como un directorio vacío.")



def test_normalized_mobile_policy_datetimes_are_utc():
    from app.schemas import MobilePolicyFields
    policy = MobilePolicyFields(
        enabled=False,
        allowed_punch_types=["entry"],
        allowed_geofence_ids=[],
        valid_from="2026-11-11T08:00:00",
        valid_until="2026-11-11T17:00:00",
    )
    assert policy.valid_from.tzinfo == timezone.utc
    assert policy.valid_until.tzinfo == timezone.utc



def test_connection_checks_directory_read_permission(monkeypatch):
    client = BioStarClient()
    async def fake_login(force=False):
        return "session-test"
    async def fake_list_users(*, user_group_id="1", search_text=None, limit=0):
        assert user_group_id == "1"
        assert limit == 1
        return [{"user_id": "1001"}]
    monkeypatch.setattr(client, "login", fake_login)
    monkeypatch.setattr(client, "list_users", fake_list_users)
    result = asyncio.run(client.test_connection())
    assert result["connected"] is True
    assert result["directory_readable"] is True
    assert result["sample_count"] == 1

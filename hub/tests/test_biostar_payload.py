from datetime import datetime, timezone
from app.biostar import BioStarClient


def test_client_builds_utc_timestamp_for_event_import(monkeypatch):
    # The connector's public method is verified with a lightweight request stub.
    client = BioStarClient()
    captured = {}
    async def fake_request(method, path, **kwargs):
        captured.update(method=method, path=path, body=kwargs['json'])
        return {"Response": {"code": "0", "message": "Success"}}
    client.request = fake_request
    import asyncio
    asyncio.run(client.import_punch(
        device_id=100001,
        biostar_user_id="123",
        recorded_at=datetime(2026, 11, 11, 16, 0, tzinfo=timezone.utc),
        tna_key="1",
    ))
    assert captured['method'] == 'POST'
    assert captured['path'] == 'events/import'
    assert captured['body']['packet_device_id'] == 100001
    assert captured['body']['is_virtual_device'] == 'true'
    event = captured['body']['events'][0]
    assert event['evt'] == 4088
    assert event['datetime'] == '2026-11-11T16:00:00Z'
    assert event['user_id'] == '123'
    assert event['tna_key'] == '1'


def test_batch_import_payload_includes_multiple_events():
    from datetime import timedelta
    import asyncio

    client = BioStarClient()
    captured = {}

    async def fake_request(method, path, **kwargs):
        captured.update(method=method, path=path, body=kwargs["json"])
        return {"Response": {"code": "0", "message": "Success"}}

    client.request = fake_request
    base = datetime(2026, 11, 11, 16, 0, tzinfo=timezone.utc)
    asyncio.run(client.import_punches(
        device_id=100001,
        punches=[
            {"biostar_user_id": "123", "recorded_at": base, "tna_key": "1"},
            {"biostar_user_id": "456", "recorded_at": base + timedelta(minutes=1), "tna_key": "2"},
        ],
    ))

    assert captured["method"] == "POST"
    assert captured["path"] == "events/import"
    assert len(captured["body"]["events"]) == 2
    assert [row["user_id"] for row in captured["body"]["events"]] == ["123", "456"]
    assert [row["evt"] for row in captured["body"]["events"]] == [4088, 4088]


def test_search_imported_event_builds_documented_query():
    import asyncio
    client = BioStarClient()
    captured = {}

    async def fake_request(method, path, **kwargs):
        captured.update(method=method, path=path, body=kwargs["json"])
        return {"EventCollection": {"rows": [{"id": "evt-1"}]}}

    client.request = fake_request
    rows = asyncio.run(client.search_imported_event(
        device_id=100001,
        biostar_user_id="123",
        recorded_at=datetime(2026, 11, 11, 16, 0, tzinfo=timezone.utc),
        window_seconds=3,
    ))

    assert captured["method"] == "POST"
    assert captured["path"] == "events/search"
    conditions = captured["body"]["Query"]["conditions"]
    assert {condition["column"] for condition in conditions} == {"datetime", "device_id", "user_id.user_id"}
    assert rows == [{"id": "evt-1"}]


def test_login_connection_failure_is_safe_to_retry(monkeypatch):
    import asyncio
    import httpx
    import pytest
    from app.biostar import BioStarTransportError
    from app.config import settings

    monkeypatch.setattr(settings, "biostar_base_url", "https://biostar.test")
    monkeypatch.setattr(settings, "biostar_username", "service")
    monkeypatch.setattr(settings, "biostar_password", "secret")
    client = BioStarClient()

    class FailingHttpClient:
        async def post(self, *args, **kwargs):
            raise httpx.ConnectError("offline")

    client._client = FailingHttpClient()
    with pytest.raises(BioStarTransportError) as error:
        asyncio.run(client.login())
    assert error.value.retryable is True
    assert error.value.uncertain is False

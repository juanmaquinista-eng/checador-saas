from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.biostar import BioStarTransportError
from app.biostar_outbox import (
    ACCEPTED,
    QUEUED,
    UNCERTAIN,
    VERIFIED,
    process_outbox_cycle,
    requeue_item,
)
from app.db import Base
from app.models import AppUser, EventOutbox, Geofence, Punch, PunchType, Role, SyncStatus
import app.biostar_outbox as outbox_module


class FakeBioStarClient:
    import_calls = []
    search_rows = [{"id": "event-9001"}]
    import_error = None

    def __init__(self):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def import_punches(self, *, device_id, punches):
        type(self).import_calls.append((device_id, punches))
        if type(self).import_error:
            raise type(self).import_error
        return {"Response": {"code": "0", "message": "Success"}}

    async def search_imported_event(self, **kwargs):
        return type(self).search_rows


def make_store(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'outbox-test.db'}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    db = factory()
    user = AppUser(
        username="employee-outbox", full_name="Empleado Cola", password_hash="not-used",
        role=Role.EMPLOYEE, biostar_user_id="9001", active=True,
    )
    fence = Geofence(
        name="Laboratorio", latitude=28.6, longitude=-106.1, radius_m=100,
        active=True, allowed_user_ids=[], allowed_weekdays=[0, 1, 2, 3, 4, 5, 6],
    )
    db.add_all([user, fence])
    db.flush()
    punch = Punch(
        employee_id=user.id, geofence_id=fence.id, punch_type=PunchType.ENTRY,
        recorded_at=datetime.now(timezone.utc), latitude=28.6, longitude=-106.1,
        accuracy_m=5, distance_m=0, idempotency_key="outbox-test-unique",
        sync_status=SyncStatus.PENDING,
    )
    db.add(punch)
    db.flush()
    item = EventOutbox(
        punch_id=punch.id, status=QUEUED, attempts=0,
        next_attempt_at=datetime.now(timezone.utc) - timedelta(seconds=1),
        request_fingerprint="test-fingerprint",
    )
    db.add(item)
    db.commit()
    return engine, db, punch, item


def configure_outbox(monkeypatch):
    monkeypatch.setattr(outbox_module.settings, "biostar_sync_enabled", True)
    monkeypatch.setattr(outbox_module.settings, "biostar_virtual_device_id", 100001)
    monkeypatch.setattr(outbox_module.settings, "biostar_outbox_batch_size", 20)
    monkeypatch.setattr(outbox_module.settings, "biostar_timeout_seconds", 2.0)
    monkeypatch.setattr(outbox_module.settings, "biostar_outbox_verify_delay_seconds", 0)
    monkeypatch.setattr(outbox_module.settings, "biostar_outbox_verification_window_seconds", 3)
    monkeypatch.setattr(outbox_module.settings, "biostar_outbox_max_attempts", 3)
    monkeypatch.setattr(outbox_module.settings, "biostar_outbox_retry_base_seconds", 1)
    monkeypatch.setattr(outbox_module.settings, "biostar_outbox_retry_max_seconds", 5)


def reset_fake():
    FakeBioStarClient.import_calls = []
    FakeBioStarClient.search_rows = [{"id": "event-9001"}]
    FakeBioStarClient.import_error = None


def test_outbox_sends_then_verifies_without_marking_accepted_as_verified(tmp_path, monkeypatch):
    configure_outbox(monkeypatch)
    reset_fake()
    monkeypatch.setattr(outbox_module, "BioStarClient", FakeBioStarClient)
    engine, db, punch, item = make_store(tmp_path)
    try:
        import asyncio
        first = asyncio.run(process_outbox_cycle(db))
        db.refresh(item)
        db.refresh(punch)
        assert first["sent"] == 1
        assert item.status == ACCEPTED
        assert punch.sync_status == SyncStatus.PENDING
        assert len(FakeBioStarClient.import_calls) == 1

        item.next_attempt_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        db.commit()
        second = asyncio.run(process_outbox_cycle(db))
        db.refresh(item)
        db.refresh(punch)
        assert second["verified"] == 1
        assert item.status == VERIFIED
        assert item.external_event_id == "event-9001"
        assert punch.sync_status == SyncStatus.SYNCED
        assert len(FakeBioStarClient.import_calls) == 1
    finally:
        db.close()
        engine.dispose()


def test_uncertain_import_is_reconciled_and_never_blindly_resent(tmp_path, monkeypatch):
    configure_outbox(monkeypatch)
    reset_fake()
    FakeBioStarClient.import_error = BioStarTransportError(
        "timeout después del envío", retryable=False, uncertain=True
    )
    FakeBioStarClient.search_rows = []
    monkeypatch.setattr(outbox_module, "BioStarClient", FakeBioStarClient)
    engine, db, punch, item = make_store(tmp_path)
    try:
        import asyncio
        result = asyncio.run(process_outbox_cycle(db))
        db.refresh(item)
        assert result["uncertain"] == 1
        assert item.status == UNCERTAIN
        sent_calls = len(FakeBioStarClient.import_calls)

        item.next_attempt_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        db.commit()
        asyncio.run(process_outbox_cycle(db))
        db.refresh(item)
        assert item.status == UNCERTAIN
        assert len(FakeBioStarClient.import_calls) == sent_calls

        with pytest.raises(ValueError, match="Confirma expresamente"):
            requeue_item(db, item, confirm_absent=False)
        requeue_item(db, item, confirm_absent=True)
        db.refresh(item)
        assert item.status == QUEUED
        assert item.attempts == 0
    finally:
        db.close()
        engine.dispose()


def test_batch_import_failure_before_request_is_retryable(tmp_path, monkeypatch):
    configure_outbox(monkeypatch)
    reset_fake()
    FakeBioStarClient.import_error = BioStarTransportError(
        "sin conexión", retryable=True, uncertain=False
    )
    monkeypatch.setattr(outbox_module, "BioStarClient", FakeBioStarClient)
    engine, db, punch, item = make_store(tmp_path)
    try:
        import asyncio
        result = asyncio.run(process_outbox_cycle(db))
        db.refresh(item)
        assert result["retried"] == 1
        assert item.status == "retry"
        assert item.next_attempt_at is not None
    finally:
        db.close()
        engine.dispose()


def test_legacy_synced_punch_is_queued_for_readback_not_reimported(tmp_path, monkeypatch):
    from app.biostar_outbox import bootstrap_legacy_outbox

    monkeypatch.setattr(outbox_module.settings, "biostar_virtual_device_id", 100001)
    engine, db, punch, item = make_store(tmp_path)
    try:
        db.delete(item)
        punch.sync_status = SyncStatus.SYNCED
        punch.sync_message = "Enviado por versión anterior"
        db.commit()
        count = bootstrap_legacy_outbox(db)
        db.refresh(punch)
        migrated = db.query(EventOutbox).filter(EventOutbox.punch_id == punch.id).one()
        assert count == 1
        assert migrated.status == ACCEPTED
        assert punch.sync_status == SyncStatus.PENDING
        assert "pendiente de verificación" in punch.sync_message
    finally:
        db.close()
        engine.dispose()


def test_sync_disabled_still_reconciles_but_never_sends_queued_events(tmp_path, monkeypatch):
    configure_outbox(monkeypatch)
    reset_fake()
    monkeypatch.setattr(outbox_module.settings, "biostar_sync_enabled", False)
    monkeypatch.setattr(outbox_module, "BioStarClient", FakeBioStarClient)
    engine, db, punch, item = make_store(tmp_path)
    try:
        import asyncio
        result = asyncio.run(process_outbox_cycle(db))
        db.refresh(item)
        assert result["sent"] == 0
        assert item.status == QUEUED
        assert FakeBioStarClient.import_calls == []
    finally:
        db.close()
        engine.dispose()


def test_requeue_is_blocked_while_worker_holds_verification_lease(tmp_path):
    engine, db, punch, item = make_store(tmp_path)
    try:
        item.status = ACCEPTED
        item.lease_until = datetime.now(timezone.utc) + timedelta(minutes=1)
        db.commit()
        with pytest.raises(ValueError, match="está siendo verificado"):
            requeue_item(db, item, confirm_absent=True)
    finally:
        db.close()
        engine.dispose()


def test_enqueue_punch_is_transactional_with_local_punch(tmp_path, monkeypatch):
    from app.biostar_outbox import enqueue_punch

    monkeypatch.setattr(outbox_module.settings, "biostar_sync_enabled", True)
    engine, db, original_punch, original_item = make_store(tmp_path)
    try:
        db.delete(original_item)
        db.commit()
        employee = db.get(AppUser, original_punch.employee_id)
        new_punch = Punch(
            employee_id=employee.id, geofence_id=original_punch.geofence_id,
            punch_type=PunchType.EXIT, recorded_at=datetime.now(timezone.utc),
            latitude=28.6, longitude=-106.1, accuracy_m=5, distance_m=0,
            idempotency_key="transactional-outbox-punch", sync_status=SyncStatus.PENDING,
        )
        db.add(new_punch)
        db.flush()
        queued = enqueue_punch(db, new_punch)
        assert queued is not None
        db.commit()
        stored = db.query(EventOutbox).filter(EventOutbox.punch_id == new_punch.id).one()
        assert stored.status == QUEUED

        rollback_punch = Punch(
            employee_id=employee.id, geofence_id=original_punch.geofence_id,
            punch_type=PunchType.BREAK_START, recorded_at=datetime.now(timezone.utc),
            latitude=28.6, longitude=-106.1, accuracy_m=5, distance_m=0,
            idempotency_key="transactional-outbox-rollback", sync_status=SyncStatus.PENDING,
        )
        db.add(rollback_punch)
        db.flush()
        rollback_id = rollback_punch.id
        enqueue_punch(db, rollback_punch)
        db.rollback()
        assert db.get(Punch, rollback_id) is None
        assert db.query(EventOutbox).filter(EventOutbox.punch_id == rollback_id).count() == 0
    finally:
        db.close()
        engine.dispose()

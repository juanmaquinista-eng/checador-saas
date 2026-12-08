"""0.8.3: fixes from the external technical review of 0.8.2."""
import asyncio
import json
import struct
import time
from datetime import datetime, timedelta, timezone

import pytest

import app.biostar_outbox as outbox_module
from app.biostar import BioStarClient
from app.biostar_outbox import DUPLICATE_REVIEW, MISSING_ID, VERIFIED, _verify_item_result, process_outbox_cycle
from app.biostar_sync import confirm_pending_removals, discard_pending_removals, pending_removals, synchronize_directory
from app.models import AppUser, BioStarEmployee, MobileAccessPolicy, Role, SyncStatus
from tests.test_biostar_outbox import FakeBioStarClient, configure_outbox, make_store, reset_fake
from tests.test_v040_middleware import memory_session


# ---------------------------------------------------------- 3.1 verified only with a real BioStar X id
@pytest.mark.parametrize("rows,expected", [
    ([], ("not_found", None)),
    ([{"id": "ev-1"}], (VERIFIED, "ev-1")),
    ([{"event_id": 77}], (VERIFIED, "77")),
    ([{}], (MISSING_ID, None)),
    ([{"id": None, "event_id": ""}], (MISSING_ID, None)),
    ([{"id": "  "}], (MISSING_ID, None)),
    ([{"id": "a"}, {"id": "b"}], (DUPLICATE_REVIEW, None)),
])
def test_verification_outcomes(rows, expected):
    assert _verify_item_result(rows) == expected


def _run_until_verification(db, item):
    asyncio.run(process_outbox_cycle(db))
    item.next_attempt_at = datetime.now(timezone.utc) - timedelta(seconds=1)
    db.commit()
    asyncio.run(process_outbox_cycle(db))
    db.refresh(item)


def test_event_without_id_goes_to_manual_review_never_synced(tmp_path, monkeypatch):
    configure_outbox(monkeypatch)
    reset_fake()
    FakeBioStarClient.search_rows = [{"user_id": "9001", "datetime": "2026-11-30T10:00:00Z"}]  # no id at all
    monkeypatch.setattr(outbox_module, "BioStarClient", FakeBioStarClient)
    engine, db, punch, item = make_store(tmp_path)
    try:
        _run_until_verification(db, item)
        db.refresh(punch)
        assert item.status == DUPLICATE_REVIEW and item.external_event_id is None
        assert "sin identificador" in item.last_error
        assert punch.sync_status == SyncStatus.UNCERTAIN
        assert punch.biostar_event_ref != "verified-by-search"
    finally:
        db.close()
        engine.dispose()


def test_event_with_id_is_verified_and_referenced(tmp_path, monkeypatch):
    configure_outbox(monkeypatch)
    reset_fake()
    monkeypatch.setattr(outbox_module, "BioStarClient", FakeBioStarClient)
    engine, db, punch, item = make_store(tmp_path)
    try:
        _run_until_verification(db, item)
        db.refresh(punch)
        assert item.status == VERIFIED and punch.biostar_event_ref == "event-9001"
        assert punch.sync_status == SyncStatus.SYNCED
    finally:
        db.close()
        engine.dispose()


def test_no_source_code_left_marks_verified_by_search():
    from pathlib import Path
    assert "verified-by-search" not in Path("app/biostar_outbox.py").read_text(encoding="utf-8")


# ---------------------------------------------------------- 3.6 restore refuses crafted KDF parameters
@pytest.mark.parametrize("change", [{"n": 2 ** 25}, {"r": 64}, {"p": 16}, {"kdf": "pbkdf2"}, {"salt": "00"}, {"n": "x"}])
def test_restore_rejects_crafted_kdf_before_deriving(tmp_path, change):
    from app import full_backup
    header = {"kdf": "scrypt", "n": full_backup.SCRYPT_N, "r": full_backup.SCRYPT_R, "p": full_backup.SCRYPT_P,
              "salt": "11" * 16, "app_version": "0.8.3"}
    header.update(change)
    raw = json.dumps(header).encode()
    path = tmp_path / "manipulado.caneitbk"
    path.write_bytes(full_backup.MAGIC + struct.pack(">I", len(raw)) + raw + b"\0" * 64)
    started = time.monotonic()
    with pytest.raises(full_backup.FullBackupError):
        full_backup.stage_restore(path, "Tigre-Azul-Montaña-77", data_dir=tmp_path / "destino")
    assert time.monotonic() - started < 2  # refused before any expensive key derivation


def test_restore_checks_entry_count_and_free_space(tmp_path, monkeypatch):
    import io
    import zipfile
    from app import full_backup
    staging = tmp_path / "s"
    staging.mkdir()
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("manifest.json", "{}")
    with zipfile.ZipFile(io.BytesIO(buf.getvalue())) as zf:
        full_backup._check_archive(zf, staging)  # small archive: fine
        monkeypatch.setattr(full_backup, "MAX_ENTRIES", 0)
        with pytest.raises(full_backup.FullBackupError, match="demasiados archivos"):
            full_backup._check_archive(zf, staging)
        monkeypatch.setattr(full_backup, "MAX_ENTRIES", 5000)
        Usage = type("U", (), {"free": 10})
        monkeypatch.setattr(full_backup.shutil, "disk_usage", lambda _p: Usage)
        with pytest.raises(full_backup.FullBackupError, match="espacio suficiente"):
            full_backup._check_archive(zf, staging)


# ---------------------------------------------------------- 3.7 bootstrap administrator in production
def test_bootstrap_admin_uses_full_policy_in_production():
    from app.credential_policy import username_problems
    from app.security import validate_admin_password, validate_new_password
    weak = "Password123!"
    assert not validate_admin_password(weak)               # the old check let it through
    assert validate_new_password(weak, "jperez", "Juan Pérez")  # the full policy refuses it
    assert username_problems("admin")
    from pathlib import Path
    src = Path("app/main.py").read_text(encoding="utf-8")
    assert 'settings.app_env == "production"' in src and "username_problems(username) + validate_new_password(" in src


# ---------------------------------------------------------- 3.5 partial directory is held, not applied
def _seed(db, n):
    for i in range(n):
        uid = f"E-{i:03d}"
        db.add(BioStarEmployee(biostar_user_id=uid, name=f"Empleado {i}", disabled=False, expired=False,
                               synced_at=datetime.now(timezone.utc)))
        user = AppUser(username=f"u{uid}", full_name=uid, password_hash="x", role=Role.EMPLOYEE, biostar_user_id=uid)
        db.add(user)
        db.flush()
        db.add(MobileAccessPolicy(app_user_id=user.id, enabled=True, allowed_geofence_ids=[1]))
    db.commit()


def test_partial_directory_answer_holds_mass_removal(monkeypatch):
    engine, Session = memory_session()
    received = [{"user_id": f"E-{i:03d}", "name": f"Empleado {i}"} for i in range(40)]  # 60 of 100 missing

    async def fake_list_users(self, **kwargs):
        return received

    monkeypatch.setattr(BioStarClient, "list_users", fake_list_users)
    with Session() as db:
        _seed(db, 100)
        result = asyncio.run(synchronize_directory(db, actor_id=None))
        assert result["removed"] == 0 and result["removal_held"] == 60
        assert db.query(BioStarEmployee).filter(BioStarEmployee.disabled.is_(True)).count() == 0
        held = pending_removals(db)
        assert held["count"] == 60 and held["active"] == 100 and held["total_received"] == 40
        assert db.query(MobileAccessPolicy).filter(MobileAccessPolicy.enabled.is_(True)).count() == 100

        out = confirm_pending_removals(db, actor_id=None)
        assert out["removed"] == 60 and out["mobile_access_revoked"] == 60
        assert pending_removals(db) is None


def test_small_removal_still_applies_and_discard_clears(monkeypatch):
    engine, Session = memory_session()
    state = {"rows": [{"user_id": f"E-{i:03d}", "name": "x"} for i in range(97)]}

    async def fake_list_users(self, **kwargs):
        return state["rows"]

    monkeypatch.setattr(BioStarClient, "list_users", fake_list_users)
    with Session() as db:
        _seed(db, 100)
        result = asyncio.run(synchronize_directory(db, actor_id=None))
        assert result["removed"] == 3 and result["removal_held"] == 0
        state["rows"] = state["rows"][:10]
        assert asyncio.run(synchronize_directory(db, actor_id=None))["removal_held"] == 87
        discard_pending_removals(db, actor_id=None)
        assert pending_removals(db) is None
        assert db.query(BioStarEmployee).filter(BioStarEmployee.disabled.is_(True)).count() == 3

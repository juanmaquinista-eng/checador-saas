"""Safe read-only synchronization of the BioStar X user directory."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy.orm import Session

from app.biostar import BioStarClient, BioStarError
import json

from app.models import AppSetting, AppUser, AuditLog, BioStarEmployee, BioStarSyncRun, MobileAccessPolicy, Role
from app.config import settings


PENDING_REMOVALS_KEY = "directory_pending_removals"
# 0.8.3: a sync that would mark more than this share of the active staff as removed is held for confirmation.
# A partial answer from BioStar X (paging, permissions, wrong group) must not switch off half the company.
MASS_REMOVAL_SHARE = 0.20
MASS_REMOVAL_MIN = 5


def directory_entry(db: Session, user_id: str | None) -> BioStarEmployee | None:
    """The session's company entry (ids repeat across companies, so no db.get by id alone)."""
    return db.query(BioStarEmployee).filter(BioStarEmployee.biostar_user_id == user_id).first() if user_id else None


def _pending_key(db: Session) -> str:
    from app.tenancy import DEFAULT_TENANT_ID, tenant_of
    tid = tenant_of(db)
    return PENDING_REMOVALS_KEY if tid in (None, DEFAULT_TENANT_ID) else f"t{tid}:{PENDING_REMOVALS_KEY}"


def pending_removals(db: Session) -> dict[str, Any] | None:
    row = db.get(AppSetting, _pending_key(db))
    if not row or not row.value:
        return None
    try:
        data = json.loads(row.value)
    except ValueError:
        return None
    return data if isinstance(data, dict) and data.get("ids") else None


def _store_pending(db: Session, data: dict[str, Any] | None) -> None:
    row = db.get(AppSetting, _pending_key(db))
    raw = json.dumps(data, ensure_ascii=False) if data else ""
    if row is None:
        if data:
            db.add(AppSetting(key=_pending_key(db), value=raw))
    else:
        row.value = raw


def _mark_removed(db: Session, ids: list[str]) -> int:
    removed = 0
    for mirror in db.query(BioStarEmployee).filter(BioStarEmployee.biostar_user_id.in_(ids), BioStarEmployee.disabled.is_(False)).all():
        mirror.disabled = True
        mirror.synced_at = datetime.now(timezone.utc)
        removed += 1
    return removed


def confirm_pending_removals(db: Session, *, actor_id: int | None) -> dict[str, Any]:
    data = pending_removals(db)
    if not data:
        return {"removed": 0, "mobile_access_revoked": 0}
    removed = _mark_removed(db, list(data["ids"]))
    _store_pending(db, None)
    db.flush()
    revoked = revoke_inactive_mobile_access(db, actor_id=actor_id)
    db.add(AuditLog(actor_id=actor_id, action="biostar.directory_removals_confirmed", entity="biostar_directory",
                    details=f"removed={removed}; mobile_access_revoked={revoked}"))
    db.commit()
    return {"removed": removed, "mobile_access_revoked": revoked}


def discard_pending_removals(db: Session, *, actor_id: int | None) -> None:
    data = pending_removals(db)
    _store_pending(db, None)
    if data:
        db.add(AuditLog(actor_id=actor_id, action="biostar.directory_removals_discarded", entity="biostar_directory",
                        details=f"count={len(data['ids'])}"))
    db.commit()


def _text(value: Any, max_length: int = 180) -> str | None:
    if value is None:
        return None
    if isinstance(value, dict):
        value = value.get("name") or value.get("id") or ""
    value = str(value).strip()
    return value[:max_length] if value else None


def _bool(value: Any, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"true", "1", "yes", "y", "si", "sí"}


def _parse_dt(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)
    except (TypeError, ValueError):
        return None


def normalize_biostar_employee(row: dict[str, Any]) -> dict[str, Any] | None:
    """Keep only directory metadata; never persist PIN, card or biometric data."""
    nested = row.get("User") if isinstance(row.get("User"), dict) else row
    user_id = _text(nested.get("user_id") or nested.get("id"), 80)
    if not user_id:
        return None

    group = nested.get("user_group_id") or nested.get("user_group")
    if not isinstance(group, dict):
        group = {"id": group, "name": None}
    start = _text(nested.get("start_datetime"), 40)
    expiry = _text(nested.get("expiry_datetime"), 40)
    now = datetime.now(timezone.utc)
    expiry_dt = _parse_dt(expiry)
    start_dt = _parse_dt(start)
    disabled = _bool(nested.get("disabled"), False)
    expired = _bool(nested.get("expired"), False) or bool(expiry_dt and expiry_dt <= now)

    return {
        "biostar_user_id": user_id,
        "name": _text(nested.get("name") or nested.get("user_name") or user_id, 160) or user_id,
        "email": _text(nested.get("email"), 180),
        "phone": None,  # 1.0.0: not copied from BioStar X; nothing here uses it (data minimization)
        "department": _text(nested.get("department"), 120),
        "title": _text(nested.get("user_title") or nested.get("title"), 120),
        "user_group_id": _text(group.get("id"), 80),
        "user_group_name": _text(group.get("name"), 160),
        "operator_level": _text(nested.get("operator_level") or nested.get("permission"), 100),
        "disabled": disabled,
        "expired": expired,
        "start_datetime": start,
        "expiry_datetime": expiry,
        "source_last_modified": _text(nested.get("last_modified"), 80),
        "source_updated_count": _text(nested.get("updated_count"), 40),
    }


async def synchronize_directory(db: Session, *, actor_id: int | None, trigger: str = "manual") -> dict[str, Any]:
    """Fetch BioStar X users then upsert a restricted local directory mirror."""
    started = datetime.now(timezone.utc)
    try:
        async with BioStarClient() as client:
            source_rows = await client.list_users(user_group_id=settings.biostar_user_group_id, limit=0)
    except Exception as exc:
        run = BioStarSyncRun(
            trigger=trigger, status="failed", total=0,
            error_message=f"{type(exc).__name__}: {str(exc)[:900]}",
            started_at=started, finished_at=datetime.now(timezone.utc), actor_id=actor_id,
        )
        db.add(run)
        db.add(AuditLog(actor_id=actor_id, action="biostar.directory_sync_failed", entity="biostar_directory", details=run.error_message[:1000]))
        db.commit()
        if isinstance(exc, BioStarError):
            raise
        raise BioStarError(f"Falló la sincronización del directorio: {type(exc).__name__}.") from exc

    created = updated = unchanged = skipped = 0
    seen_ids: set[str] = set()
    for raw in source_rows:
        normalized = normalize_biostar_employee(raw)
        if not normalized:
            skipped += 1
            continue
        user_id = normalized["biostar_user_id"]
        if user_id in seen_ids:
            skipped += 1
            continue
        seen_ids.add(user_id)

        mirror = directory_entry(db, user_id)
        if mirror is None:
            mirror = BioStarEmployee(**normalized, synced_at=datetime.now(timezone.utc))
            db.add(mirror)
            created += 1
        else:
            changed = any(getattr(mirror, field) != value for field, value in normalized.items())
            for field, value in normalized.items():
                setattr(mirror, field, value)
            mirror.synced_at = datetime.now(timezone.utc)
            if changed:
                updated += 1
            else:
                unchanged += 1

        # BioStar X remains the master for the employee's display name.
        local_account = db.query(AppUser).filter(AppUser.biostar_user_id == user_id).first()
        if local_account and local_account.full_name != normalized["name"]:
            local_account.full_name = normalized["name"]

    # Employees removed from BioStar X (or moved out of the synchronized group)
    # are flagged as disabled in the mirror. Never do this on an empty response,
    # which is more likely a permission/configuration problem than a real purge.
    removed = held = 0
    if seen_ids:
        active = db.query(BioStarEmployee).filter(BioStarEmployee.disabled.is_(False), BioStarEmployee.source == "biostar").all()
        missing = sorted(m.biostar_user_id for m in active if m.biostar_user_id not in seen_ids)
        limit = max(MASS_REMOVAL_MIN, int(len(active) * MASS_REMOVAL_SHARE))
        if len(missing) > limit:
            # Hold: nothing is switched off until an administrator confirms in «Directorio BioStar X».
            held = len(missing)
            names = {m.biostar_user_id: m.name for m in active}
            _store_pending(db, {"ids": missing, "count": held, "active": len(active), "total_received": len(seen_ids),
                                "sample": [names.get(i) or i for i in missing[:10]],
                                "detected_at": datetime.now(timezone.utc).isoformat(), "trigger": trigger})
        else:
            removed = _mark_removed(db, missing)
            _store_pending(db, None)
    db.flush()
    revoked = revoke_inactive_mobile_access(db, actor_id=actor_id)

    finished = datetime.now(timezone.utc)
    run = BioStarSyncRun(
        trigger=trigger, status="success", total=len(source_rows),
        created_count=created, updated_count=updated, unchanged_count=unchanged,
        skipped_count=skipped, started_at=started, finished_at=finished, actor_id=actor_id,
    )
    db.add(run)
    db.flush()
    db.add(AuditLog(
        actor_id=actor_id,
        action="biostar.directory_sync_completed",
        entity="biostar_directory",
        entity_id=str(run.id),
        details=f"trigger={trigger}; total={len(source_rows)}; created={created}; updated={updated}; unchanged={unchanged}; skipped={skipped}; removed={removed}; removal_held={held}; mobile_access_revoked={revoked}",
    ))
    db.commit()
    db.refresh(run)
    return {
        "run_id": run.id,
        "status": run.status,
        "trigger": run.trigger,
        "total": run.total,
        "created": run.created_count,
        "updated": run.updated_count,
        "unchanged": run.unchanged_count,
        "skipped": run.skipped_count,
        "removed": removed,
        "removal_held": held,
        "mobile_access_revoked": revoked,
        "started_at": run.started_at,
        "finished_at": run.finished_at,
    }


def source_employee_status(employee: BioStarEmployee, now: datetime | None = None) -> str:
    now = now or datetime.now(timezone.utc)
    if employee.disabled:
        return "disabled"
    if employee.expired:
        return "expired"
    starts = _parse_dt(employee.start_datetime)
    if starts and starts > now:
        return "not_yet_active"
    expiry = _parse_dt(employee.expiry_datetime)
    if expiry and expiry <= now:
        return "expired"
    return "active"


def revoke_inactive_mobile_access(db: Session, *, actor_id: int | None = None) -> int:
    """Turn off mobile punching for employees BioStar X no longer considers active.

    BioStar X is the master record: a disabled, expired or removed employee must
    not keep consuming a mobile license seat nor be able to punch remotely.
    """
    revoked = 0
    rows = (
        db.query(MobileAccessPolicy, AppUser)
        .join(AppUser, AppUser.id == MobileAccessPolicy.app_user_id)
        .filter(MobileAccessPolicy.enabled.is_(True), AppUser.role == Role.EMPLOYEE)
        .all()
    )
    for policy, user in rows:
        source = directory_entry(db, user.biostar_user_id)
        status = source_employee_status(source) if source else "missing"
        if status in ("disabled", "expired", "missing"):
            from app.account import close_sessions
            policy.enabled = False
            close_sessions(user, "biostar_" + status)
            revoked += 1
            db.add(AuditLog(
                actor_id=actor_id, action="mobile_access.auto_revoked", entity="app_user",
                entity_id=str(user.id), details=f"biostar_user_id={user.biostar_user_id}; source_status={status}",
            ))
    return revoked

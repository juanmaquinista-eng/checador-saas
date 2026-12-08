"""Incremental, read-only copy of BioStar X attendance events for reports.

BioStar X stays the system of record. We only keep the fields needed for an
attendance report (who, when, which reader, event code, T&A key) and only for
events whose code counts as a successful authentication.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy.orm import Session

from app.biostar import BioStarClient
from app.config import settings
from app.models import BioStarEvent, BioStarEventCursor

OVERLAP = timedelta(minutes=2)
LOGGER = logging.getLogger("caneit.attendance.events")
MAX_PAGES = 200
SAME_SECOND_LIMIT = 10000


def attendance_codes(spec: str | None = None) -> set[int]:
    codes: set[int] = set()
    for part in (spec if spec is not None else settings.biostar_attendance_event_codes).split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            low, high = part.split("-", 1)
            codes.update(range(int(low), int(high) + 1))
        else:
            codes.add(int(part))
    return codes


def _ref(value: Any, *keys: str) -> str | None:
    if isinstance(value, dict):
        for key in keys:
            if value.get(key) not in (None, ""):
                return str(value[key])
        return None
    return str(value) if value not in (None, "") else None


def _dt(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed.astimezone(timezone.utc)


def normalize_event(row: dict[str, Any], codes: set[int]) -> dict[str, Any] | None:
    event_id = _ref(row.get("id")) or _ref(row.get("event_id"))
    occurred = _dt(row.get("datetime"))
    user_id = _ref(row.get("user_id"), "user_id", "id")
    code_raw = _ref(row.get("event_type_id"), "code", "id") or _ref(row.get("evt"))
    if not (event_id and occurred and user_id and code_raw):
        return None
    try:
        code = int(code_raw)
    except ValueError:
        return None
    if code not in codes:
        return None
    device = row.get("device_id")
    device_id = _ref(device, "id")
    virtual = settings.biostar_virtual_device_id
    return {
        "event_id": event_id[:80],
        "occurred_at": occurred,
        "biostar_user_id": user_id[:80],
        "device_id": device_id[:80] if device_id else None,
        "device_name": (_ref(device, "name") or "")[:160] or None,
        "event_code": str(code),
        "tna_key": (_ref(row.get("tna_key")) or "")[:20] or None,
        "is_mobile": bool(virtual and device_id == str(virtual)),
    }


def _cursor(db: Session) -> BioStarEventCursor:
    row = db.query(BioStarEventCursor).order_by(BioStarEventCursor.id).first()
    if row is None:
        row = BioStarEventCursor()
        db.add(row)
        db.flush()
    return row


def _store(db: Session, rows: list[dict[str, Any]], codes: set[int]) -> tuple[int, datetime | None]:
    stored = 0
    newest = None
    for raw in rows:
        occurred = _dt(raw.get("datetime"))
        if occurred and (newest is None or occurred > newest):
            newest = occurred
        event = normalize_event(raw, codes)
        if not event:
            continue
        existing = db.query(BioStarEvent).filter(BioStarEvent.event_id == event["event_id"]).first()  # ids repeat across companies
        if existing:
            for key, value in event.items():
                setattr(existing, key, value)
        else:
            db.add(BioStarEvent(**event))
            stored += 1
    db.flush()
    return stored, newest


async def read_range(db: Session, client: BioStarClient, start: datetime, end: datetime) -> tuple[int, datetime | None]:
    """Page through [start, end] using the datetime as cursor (oldest first)."""
    codes = attendance_codes()
    total = 0
    newest = None
    page_start = start
    for _ in range(MAX_PAGES):
        rows = await client.search_events(start=page_start, end=end, limit=settings.biostar_event_page_size)
        stored, page_newest = _store(db, rows, codes)
        total += stored
        if page_newest and (newest is None or page_newest > newest):
            newest = page_newest
        if len(rows) < settings.biostar_event_page_size or page_newest is None:
            break
        if page_newest > page_start:
            # Next page begins at the newest second seen; the rows of that second are read again and upserted.
            page_start = page_newest
        else:
            # 0.7.2: a whole page shares one second (busy turnstile, bulk import). Read that second completely
            # with a large page before moving on, so no event of that second is skipped.
            second_end = page_start + timedelta(seconds=1)
            rows = await client.search_events(start=page_start, end=second_end, limit=SAME_SECOND_LIMIT)
            stored, _ = _store(db, rows, codes)
            total += stored
            if len(rows) >= SAME_SECOND_LIMIT:
                LOGGER.warning("Más de %s eventos en el segundo %s; podrían faltar algunos.", SAME_SECOND_LIMIT, page_start.isoformat())
            page_start = second_end
        if page_start >= end:
            break
    return total, newest


async def synchronize_events(db: Session, *, client: BioStarClient | None = None,
                             start: datetime | None = None, end: datetime | None = None) -> dict[str, Any]:
    cursor = _cursor(db)
    now = datetime.now(timezone.utc)
    manual_range = start is not None
    if start is None:
        last = cursor.last_occurred_at
        if last is not None and last.tzinfo is None:
            last = last.replace(tzinfo=timezone.utc)
        start = (last - OVERLAP) if last else now - timedelta(days=settings.biostar_event_initial_days)
    end = end or now
    cursor.last_run_at = now
    try:
        if client is None:
            async with BioStarClient() as live:
                stored, newest = await read_range(db, live, start, end)
        else:
            stored, newest = await read_range(db, client, start, end)
    except Exception as exc:
        cursor.last_status = "failed"
        cursor.last_error = f"{type(exc).__name__}: {str(exc)[:500]}"
        db.commit()
        raise
    if newest and not manual_range:
        previous = cursor.last_occurred_at
        if previous is not None and previous.tzinfo is None:
            previous = previous.replace(tzinfo=timezone.utc)
        cursor.last_occurred_at = max(newest, previous) if previous else newest
    cursor.last_status = "success"
    cursor.last_error = None
    cursor.last_stored = stored
    db.commit()
    return {"stored": stored, "from": start.isoformat(), "to": end.isoformat(), "newest": newest.isoformat() if newest else None}

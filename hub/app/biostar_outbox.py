"""Durable, retry-safe transfer queue for CANE-IT attendance events."""
from __future__ import annotations

import hashlib
import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy.orm import Session, joinedload
from sqlalchemy import and_, or_, update

from app.biostar import BioStarClient, BioStarError, BioStarTransportError, get_tna_key
from app.config import settings
from app.models import AppUser, EventOutbox, Punch, SyncStatus

LOGGER = logging.getLogger("caneit.attendance.outbox")

QUEUED = "queued"
PROCESSING = "processing"
RETRY = "retry"
ACCEPTED = "accepted"
UNCERTAIN = "uncertain"
VERIFIED = "verified"
FAILED = "failed"
DUPLICATE_REVIEW = "duplicate_review"
MISSING_ID = "missing_id"  # internal outcome only; stored as DUPLICATE_REVIEW (manual review)

TERMINAL_STATUSES = {VERIFIED, FAILED, DUPLICATE_REVIEW}


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def _fingerprint(punch: Punch, user: AppUser) -> str:
    recorded = _aware(punch.recorded_at)
    payload = {
        "punch_id": punch.id,
        "biostar_user_id": user.biostar_user_id,
        "recorded_at": recorded.isoformat() if recorded else None,
        "punch_type": punch.punch_type.value,
        "virtual_device_id": settings.biostar_virtual_device_id,
        "tna_key": get_tna_key(punch.punch_type.value),
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()


def bootstrap_legacy_outbox(db: Session) -> int:
    """Create queue records for punches created by versions <= 0.3.2.

    Legacy PENDING/FAILED results are marked uncertain: those versions sent the
    HTTP request inline, so a timeout may have happened after BioStar X stored it.
    We never auto-resend an ambiguous legacy punch.
    """
    created = 0
    punches = db.query(Punch).filter(Punch.sync_status.in_([
        SyncStatus.PENDING, SyncStatus.SYNCED, SyncStatus.FAILED, SyncStatus.UNCERTAIN,
    ])).all()
    now = utcnow()
    for punch in punches:
        if db.query(EventOutbox.id).filter(EventOutbox.punch_id == punch.id).first():
            continue
        user = db.get(AppUser, punch.employee_id)
        if not user or not user.biostar_user_id:
            continue
        if punch.sync_status == SyncStatus.SYNCED:
            status = ACCEPTED
            next_at = now
            message = "Evento importado por una versión anterior; pendiente de verificación de lectura."
            punch.sync_status = SyncStatus.PENDING
            punch.sync_message = message
        else:
            status = UNCERTAIN
            next_at = now
            message = "Resultado heredado de una versión anterior; verificar en BioStar X antes de reenviar."
            punch.sync_status = SyncStatus.UNCERTAIN
            punch.sync_message = message
        db.add(EventOutbox(
            punch_id=punch.id, status=status, attempts=0,
            next_attempt_at=next_at, last_error=message,
            request_fingerprint=_fingerprint(punch, user),
        ))
        created += 1
    if created:
        db.commit()
    return created


def enqueue_punch(db: Session, punch: Punch) -> EventOutbox | None:
    """Create an outbox row in the same DB transaction as a newly accepted punch."""
    if not settings.biostar_sync_enabled:
        punch.sync_status = SyncStatus.NOT_CONFIGURED
        return None
    user = db.get(AppUser, punch.employee_id)
    if not user or not user.biostar_user_id:
        punch.sync_status = SyncStatus.FAILED
        punch.sync_message = "No existe un ID de empleado BioStar X asociado; no se agregó a la cola."
        return None
    item = EventOutbox(
        punch_id=punch.id,
        status=QUEUED,
        attempts=0,
        next_attempt_at=utcnow(),
        request_fingerprint=_fingerprint(punch, user),
    )
    db.add(item)
    punch.sync_status = SyncStatus.PENDING
    punch.sync_message = "Checada guardada localmente; pendiente de transferencia a BioStar X."
    return item


def _backoff(attempt: int) -> int:
    return min(
        settings.biostar_outbox_retry_max_seconds,
        settings.biostar_outbox_retry_base_seconds * (2 ** max(0, attempt - 1)),
    )


def _event_payload(item: EventOutbox, punch: Punch, user: AppUser) -> dict[str, Any]:
    recorded = _aware(punch.recorded_at)
    if recorded is None:
        raise ValueError("La checada no tiene fecha de registro.")
    if not user.biostar_user_id:
        raise ValueError("El empleado no tiene user_id de BioStar X.")
    return {
        "biostar_user_id": user.biostar_user_id,
        "recorded_at": recorded,
        "tna_key": get_tna_key(punch.punch_type.value),
    }


def _mark_error(db: Session, item: EventOutbox, punch: Punch, message: str, status: str) -> None:
    now = utcnow()
    item.status = status
    item.last_error = message[:1500]
    item.lease_until = None
    if status == RETRY:
        item.next_attempt_at = now + timedelta(seconds=_backoff(item.attempts))
        punch.sync_status = SyncStatus.PENDING
    elif status == UNCERTAIN or status == DUPLICATE_REVIEW:
        item.next_attempt_at = now + timedelta(seconds=max(30, settings.biostar_outbox_verify_delay_seconds))
        punch.sync_status = SyncStatus.UNCERTAIN
    else:
        item.next_attempt_at = None
        punch.sync_status = SyncStatus.FAILED
    punch.sync_message = message[:1000]


def _rows_from_event_search(data: Any) -> list[dict[str, Any]]:
    if not isinstance(data, dict):
        raise BioStarError("La búsqueda de eventos devolvió una estructura inesperada.")
    for key in ("EventCollection", "EventLogCollection", "EventList", "events", "EventSearchResult"):
        candidate = data.get(key)
        if isinstance(candidate, dict) and isinstance(candidate.get("rows"), list):
            return [row for row in candidate["rows"] if isinstance(row, dict)]
        if isinstance(candidate, list):
            return [row for row in candidate if isinstance(row, dict)]
    if isinstance(data.get("rows"), list):
        return [row for row in data["rows"] if isinstance(row, dict)]
    raise BioStarError("No se reconoció la colección de eventos devuelta por /api/events/search.")


def _verify_item_result(rows: list[dict[str, Any]]) -> tuple[str, str | None]:
    """The API query is already narrowed by device, user and UTC time range."""
    if len(rows) == 1:
        row_id = rows[0].get("id") or rows[0].get("event_id")
        row_id = str(row_id).strip()[:120] if row_id is not None else ""
        # 0.8.3: «verified» requires a stable BioStar X identifier. A row without one cannot be tied to this
        # punch one to one, so it goes to manual review and the punch is never marked as synchronized.
        if not row_id or row_id.lower() in ("none", "null", "0"):
            return MISSING_ID, None
        return VERIFIED, row_id
    if len(rows) > 1:
        return DUPLICATE_REVIEW, None
    return "not_found", None


async def _reconcile_one(db: Session, client: BioStarClient, item: EventOutbox) -> str:
    punch = db.query(Punch).options(joinedload(Punch.employee)).filter(Punch.id == item.punch_id).first()
    if not punch or not punch.employee or not punch.employee.biostar_user_id:
        item.status = FAILED
        item.last_error = "No se puede conciliar: falta la checada o el usuario BioStar X asociado."
        item.next_attempt_at = None
        return FAILED
    recorded = _aware(punch.recorded_at)
    try:
        rows = await client.search_imported_event(
            device_id=settings.biostar_virtual_device_id,
            biostar_user_id=punch.employee.biostar_user_id,
            recorded_at=recorded,
            window_seconds=settings.biostar_outbox_verification_window_seconds,
        )
        outcome, external_id = _verify_item_result(rows)
        missing_id = outcome == MISSING_ID
        if missing_id:
            outcome = DUPLICATE_REVIEW
        if outcome == VERIFIED and external_id:
            # 0.7.2: one BioStar X event confirms one punch. If another punch already owns it, this one is not proven.
            owner = db.query(Punch.id).filter(Punch.biostar_event_ref == external_id, Punch.id != punch.id).first()
            if owner:
                outcome = DUPLICATE_REVIEW
        item.verification_attempts += 1
        item.lease_until = None
        if outcome == VERIFIED:
            item.status = VERIFIED
            item.verified_at = utcnow()
            item.external_event_id = external_id
            item.last_error = None
            item.response_message = "Evento localizado en BioStar X mediante /api/events/search."
            item.next_attempt_at = None
            punch.sync_status = SyncStatus.SYNCED
            punch.sync_message = "Evento aceptado y verificado en los registros de BioStar X."
            punch.biostar_event_ref = external_id
        elif outcome == DUPLICATE_REVIEW:
            item.status = DUPLICATE_REVIEW
            item.last_error = ("BioStar X devolvió el evento sin identificador, así que no se puede confirmar uno a uno. "
                               "Revisión manual requerida." if missing_id else
                               "El evento que encontró BioStar X ya confirma otra checada del mismo empleado. Revisión manual requerida."
                               if len(rows) == 1 else
                               "BioStar X devolvió más de un evento para el mismo dispositivo, usuario y ventana de tiempo. Revisión manual requerida.")
            item.next_attempt_at = None
            punch.sync_status = SyncStatus.UNCERTAIN
            punch.sync_message = item.last_error
        else:
            # An empty search result is not proof that the original import was
            # rejected. Keep it accepted/uncertain and never resend automatically.
            prior_status = item.status
            item.status = UNCERTAIN if prior_status == UNCERTAIN else ACCEPTED
            item.last_error = "La consulta no encontró el evento todavía; se volverá a verificar. No se reenvía automáticamente."
            item.next_attempt_at = utcnow() + timedelta(seconds=min(300, 15 * item.verification_attempts))
            if item.status == UNCERTAIN:
                punch.sync_status = SyncStatus.UNCERTAIN
                punch.sync_message = "Resultado de envío indeterminado; verificación pendiente. No se reenviará automáticamente."
        return item.status
    except Exception as exc:
        item.verification_attempts += 1
        item.last_error = f"No se pudo verificar en BioStar X: {type(exc).__name__}: {str(exc)[:700]}"
        item.next_attempt_at = utcnow() + timedelta(seconds=min(300, 15 * item.verification_attempts))
        item.lease_until = None
        LOGGER.warning("Verificación de evento %s pendiente: %s", item.id, item.last_error)
        return item.status


async def process_outbox_cycle(db: Session, *, limit: int | None = None) -> dict[str, int]:
    """Verify accepted/ambiguous rows and send due rows in a single API batch."""
    limit = max(1, min(limit or settings.biostar_outbox_batch_size, 100))
    now = utcnow()
    counts = {"sent": 0, "verified": 0, "retried": 0, "uncertain": 0, "failed": 0, "duplicate_review": 0}

    # A process can stop after claiming an event but before recording the HTTP
    # result. An expired lease is therefore ambiguous, not automatically queued.
    stale = db.query(EventOutbox).filter(
        EventOutbox.status == PROCESSING,
        EventOutbox.lease_until.is_not(None),
        EventOutbox.lease_until < now,
    ).all()
    for item in stale:
        punch = db.get(Punch, item.punch_id)
        item.status = UNCERTAIN
        item.lease_until = None
        item.next_attempt_at = now
        item.last_error = "El proceso se interrumpió durante la transferencia; el resultado puede ser ambiguo. Se requiere conciliación."
        if punch:
            punch.sync_status = SyncStatus.UNCERTAIN
            punch.sync_message = item.last_error
    if stale:
        db.commit()

    due_verification_candidates = (db.query(EventOutbox).filter(
        EventOutbox.status.in_([ACCEPTED, UNCERTAIN]),
        (EventOutbox.next_attempt_at.is_(None)) | (EventOutbox.next_attempt_at <= now),
        (EventOutbox.lease_until.is_(None)) | (EventOutbox.lease_until < now),
    ).order_by(EventOutbox.created_at.asc()).limit(limit).all()
        if settings.biostar_virtual_device_id else []
    )
    verification_ids: list[int] = []
    verification_lease = now + timedelta(seconds=max(60, settings.biostar_timeout_seconds * 3))
    for candidate in due_verification_candidates:
        result = db.execute(
            update(EventOutbox)
            .where(
                EventOutbox.id == candidate.id,
                EventOutbox.status == candidate.status,
                (EventOutbox.lease_until.is_(None)) | (EventOutbox.lease_until < now),
            )
            .values(lease_until=verification_lease)
        )
        if result.rowcount == 1:
            verification_ids.append(candidate.id)
    if verification_ids:
        db.commit()
        due_verification = db.query(EventOutbox).filter(EventOutbox.id.in_(verification_ids)).order_by(EventOutbox.created_at.asc()).all()
        if due_verification and settings.biostar_virtual_device_id:
            try:
                async with BioStarClient() as client:
                    for item in due_verification:
                        outcome = await _reconcile_one(db, client, item)
                        if outcome == VERIFIED:
                            counts["verified"] += 1
                        elif outcome == DUPLICATE_REVIEW:
                            counts["duplicate_review"] += 1
                        else:
                            counts["uncertain" if outcome == UNCERTAIN else "sent"] += 1
                    db.commit()
            except Exception as exc:
                LOGGER.warning("No se pudo ejecutar la conciliación: %s", exc)
                for item in due_verification:
                    item.verification_attempts += 1
                    item.last_error = f"Conciliación pendiente: {type(exc).__name__}: {str(exc)[:700]}"
                    item.next_attempt_at = utcnow() + timedelta(seconds=60)
                    item.lease_until = None
                db.commit()

    if not settings.biostar_sync_enabled:
        return counts
    if not settings.biostar_virtual_device_id:
        LOGGER.warning("Cola BioStar X pausada: BIOSTAR_VIRTUAL_DEVICE_ID no está configurado.")
        return counts

    due_candidates = db.query(EventOutbox).filter(
        EventOutbox.status.in_([QUEUED, RETRY]),
        (EventOutbox.next_attempt_at.is_(None)) | (EventOutbox.next_attempt_at <= utcnow()),
    ).order_by(EventOutbox.created_at.asc()).limit(limit).all()
    if not due_candidates:
        return counts

    # Claim each row with a conditional UPDATE. A second worker/process that
    # read the same candidate will get rowcount=0 and cannot send it again.
    ids: list[int] = []
    claim_time = utcnow()
    lease_until = claim_time + timedelta(seconds=max(60, settings.biostar_timeout_seconds * 3))
    for candidate in due_candidates:
        result = db.execute(
            update(EventOutbox)
            .where(
                EventOutbox.id == candidate.id,
                EventOutbox.status.in_([QUEUED, RETRY]),
                (EventOutbox.next_attempt_at.is_(None)) | (EventOutbox.next_attempt_at <= claim_time),
            )
            .values(
                status=PROCESSING,
                attempts=EventOutbox.attempts + 1,
                last_attempt_at=claim_time,
                lease_until=lease_until,
            )
        )
        if result.rowcount == 1:
            ids.append(candidate.id)
    if not ids:
        db.rollback()
        return counts
    db.commit()

    claimed = db.query(EventOutbox).options(joinedload(EventOutbox.punch).joinedload(Punch.employee)).filter(EventOutbox.id.in_(ids)).all()
    valid_items: list[tuple[EventOutbox, Punch, AppUser, dict[str, Any]]] = []
    for item in claimed:
        punch = item.punch
        user = punch.employee if punch else None
        if not punch or not user or not user.biostar_user_id:
            if punch:
                _mark_error(db, item, punch, "No existe el empleado o su ID de BioStar X.", FAILED)
            else:
                item.status = FAILED
                item.last_error = "No existe la checada asociada."
                item.next_attempt_at = None
            counts["failed"] += 1
            continue
        try:
            payload = _event_payload(item, punch, user)
            valid_items.append((item, punch, user, payload))
        except Exception as exc:
            _mark_error(db, item, punch, str(exc), FAILED)
            counts["failed"] += 1
    db.commit()

    if not valid_items:
        return counts

    try:
        async with BioStarClient() as client:
            response = await client.import_punches(
                device_id=settings.biostar_virtual_device_id,
                punches=[entry[3] for entry in valid_items],
            )
        response_message = str(response.get("Response", {}).get("message", "Success"))[:240]
        accepted_at = utcnow()
        for item, punch, user, payload in valid_items:
            item.status = ACCEPTED
            item.accepted_at = accepted_at
            item.response_message = response_message
            item.last_error = None
            item.lease_until = None
            item.next_attempt_at = accepted_at + timedelta(seconds=settings.biostar_outbox_verify_delay_seconds)
            # API acceptance is not yet read-back verification. Keep the local
            # punch pending until /api/events/search confirms the imported row.
            punch.sync_status = SyncStatus.PENDING
            punch.sync_message = "BioStar X aceptó la solicitud; verificación de lectura pendiente."
            punch.biostar_event_ref = "accepted-pending-verification"
            counts["sent"] += 1
        db.commit()
    except BioStarTransportError as exc:
        for item, punch, _user, _payload in valid_items:
            if exc.uncertain:
                _mark_error(db, item, punch, str(exc), UNCERTAIN)
                counts["uncertain"] += 1
            elif exc.retryable and item.attempts < settings.biostar_outbox_max_attempts:
                _mark_error(db, item, punch, str(exc), RETRY)
                counts["retried"] += 1
            else:
                _mark_error(db, item, punch, str(exc), FAILED)
                counts["failed"] += 1
        db.commit()
    except BioStarError as exc:
        for item, punch, _user, _payload in valid_items:
            _mark_error(db, item, punch, str(exc), FAILED)
            counts["failed"] += 1
        db.commit()
    except Exception as exc:
        # Unknown exceptions after a POST are conservatively ambiguous.
        for item, punch, _user, _payload in valid_items:
            _mark_error(db, item, punch, f"Resultado indeterminado: {type(exc).__name__}.", UNCERTAIN)
            counts["uncertain"] += 1
        db.commit()

    return counts


async def reconcile_item(db: Session, item: EventOutbox) -> dict[str, Any]:
    if not settings.biostar_virtual_device_id:
        raise BioStarError("Configura BIOSTAR_VIRTUAL_DEVICE_ID antes de conciliar eventos.")
    before = item.status
    if before not in (ACCEPTED, UNCERTAIN, DUPLICATE_REVIEW):
        raise ValueError("Solo se pueden conciliar eventos aceptados, inciertos o marcados para revisión.")
    now = utcnow()
    lease = now + timedelta(seconds=max(60, settings.biostar_timeout_seconds * 3))
    claim = db.execute(
        update(EventOutbox)
        .where(
            EventOutbox.id == item.id,
            EventOutbox.status.in_([ACCEPTED, UNCERTAIN, DUPLICATE_REVIEW]),
            (EventOutbox.lease_until.is_(None)) | (EventOutbox.lease_until < now),
        )
        .values(lease_until=lease)
    )
    if claim.rowcount != 1:
        db.rollback()
        raise ValueError("Otro proceso está verificando este evento. Actualiza la cola e inténtalo después.")
    db.commit()
    db.refresh(item)
    async with BioStarClient() as client:
        result = await _reconcile_one(db, client, item)
    db.commit()
    db.refresh(item)
    return {"id": item.id, "previous_status": before, "status": result, "last_error": item.last_error, "verified_at": item.verified_at}


def requeue_item(db: Session, item: EventOutbox, *, confirm_absent: bool = False) -> None:
    if item.status in (VERIFIED, PROCESSING):
        raise ValueError("No se puede reenviar un evento verificado o que está en proceso.")
    if item.lease_until and _aware(item.lease_until) > utcnow():
        raise ValueError("El evento está siendo verificado en este momento. Espera a que termine antes de reencolarlo.")
    if item.status in (UNCERTAIN, ACCEPTED, DUPLICATE_REVIEW) and not confirm_absent:
        raise ValueError("El resultado puede ser ambiguo. Confirma expresamente que revisaste BioStar X y que el evento no existe.")
    item.status = QUEUED
    # A manual, audited requeue starts a fresh automatic retry budget.
    item.attempts = 0
    item.next_attempt_at = utcnow()
    item.lease_until = None
    item.last_error = "Reencolado manualmente por un administrador después de revisar BioStar X."
    punch = db.get(Punch, item.punch_id)
    if punch:
        punch.sync_status = SyncStatus.PENDING
        punch.sync_message = "Reencolado manualmente; pendiente de transferencia."
    db.commit()


def outbox_summary(db: Session) -> dict[str, Any]:
    counts = {status: db.query(EventOutbox).filter(EventOutbox.status == status).count() for status in (
        QUEUED, PROCESSING, RETRY, ACCEPTED, UNCERTAIN, VERIFIED, FAILED, DUPLICATE_REVIEW,
    )}
    return {
        "total": sum(counts.values()),
        "queued": counts[QUEUED],
        "processing": counts[PROCESSING],
        "retry": counts[RETRY],
        "accepted_unverified": counts[ACCEPTED],
        "uncertain": counts[UNCERTAIN],
        "verified": counts[VERIFIED],
        "failed": counts[FAILED],
        "duplicate_review": counts[DUPLICATE_REVIEW],
    }


def outbox_item_view(item: EventOutbox) -> dict[str, Any]:
    punch = item.punch
    employee = punch.employee if punch else None
    return {
        "id": item.id,
        "punch_id": item.punch_id,
        "employee_name": employee.full_name if employee else "Empleado no disponible",
        "biostar_user_id": employee.biostar_user_id if employee else None,
        "punch_type": punch.punch_type.value if punch else None,
        "recorded_at": _aware(punch.recorded_at).isoformat().replace("+00:00", "Z") if punch and punch.recorded_at else None,
        "status": item.status,
        "attempts": item.attempts,
        "verification_attempts": item.verification_attempts,
        "next_attempt_at": _aware(item.next_attempt_at).isoformat().replace("+00:00", "Z") if item.next_attempt_at else None,
        "accepted_at": _aware(item.accepted_at).isoformat().replace("+00:00", "Z") if item.accepted_at else None,
        "verified_at": _aware(item.verified_at).isoformat().replace("+00:00", "Z") if item.verified_at else None,
        "last_error": item.last_error,
        "response_message": item.response_message,
        "external_event_id": item.external_event_id,
    }

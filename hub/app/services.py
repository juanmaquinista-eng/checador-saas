from datetime import datetime, timezone
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from datetime import timedelta
from app.models import AuditLog, AttendanceAttempt, AppUser, Geofence, Punch, PunchFlag, PunchType, SyncStatus
from app.biostar_outbox import enqueue_punch
from app.geo import distance_m, inside_schedule
from app.config import settings
from app.tenancy import ALL_TENANTS


def audit(db: Session, actor_id: int | None, action: str, entity: str, entity_id: str | None = None, details: str | None = None):
    from app.observability import CLIENT_IP
    db.add(AuditLog(actor_id=actor_id, action=action, entity=entity, entity_id=entity_id,
                    details=details[:1000] if details else None, ip=CLIENT_IP.get()))


def evaluate_punch(db: Session, employee: AppUser, payload, remote_addr: str | None, allowed_geofence_ids: list[int] | None = None,
                   *, channel: str = "web"):
    now = datetime.now(timezone.utc)
    previous = db.query(Punch).filter(Punch.idempotency_key == payload.idempotency_key).first()
    if previous:
        if previous.employee_id == employee.id:
            return previous, None
        return None, "La clave de operación ya fue utilizada."

    def reject(reason: str, lat=None, lon=None):
        db.add(AttendanceAttempt(employee_id=employee.id, reason=reason, latitude=lat, longitude=lon, remote_addr=remote_addr, device_id=payload.device_id))
        db.commit()
        return None, reason

    if payload.mock_location is True:
        return reject("El dispositivo informó que la ubicación podría estar simulada.", payload.latitude, payload.longitude)
    if payload.accuracy_m > settings.max_gps_accuracy_m:
        return reject(f"La precisión GPS ({payload.accuracy_m:.0f} m) es insuficiente; máximo permitido: {settings.max_gps_accuracy_m:.0f} m.", payload.latitude, payload.longitude)

    fences = db.query(Geofence).filter(Geofence.active.is_(True)).all()
    candidates = []
    uncertain_candidates = []
    for fence in fences:
        if allowed_geofence_ids is not None and fence.id not in allowed_geofence_ids:
            continue
        if fence.allowed_user_ids and employee.id not in fence.allowed_user_ids:
            continue
        d = distance_m(payload.latitude, payload.longitude, fence.latitude, fence.longitude)
        if d <= fence.radius_m:
            if d + payload.accuracy_m <= fence.radius_m:
                candidates.append((fence, d))
            else:
                uncertain_candidates.append((fence, d))
    if not candidates:
        reason = "La ubicación está cerca del límite, pero la precisión GPS no permite confirmar que esté dentro de la geocerca." if uncertain_candidates else "No hay una geocerca autorizada dentro del radio permitido."
        return reject(reason, payload.latitude, payload.longitude)

    candidates.sort(key=lambda item: item[1])
    candidates = [item for item in candidates if inside_schedule(now, item[0].allowed_weekdays or [], item[0].start_time, item[0].end_time, settings.app_timezone)]
    if not candidates:
        return reject("La ubicación coincide con una geocerca, pero está fuera del horario autorizado.", payload.latitude, payload.longitude)
    candidates.sort(key=lambda item: item[1])
    selected, dist = candidates[0]
    if not employee.biostar_user_id:
        return reject("El empleado no tiene asociado un ID de usuario de BioStar X.", payload.latitude, payload.longitude)

    duplicate_cutoff = now.timestamp() - settings.duplicate_window_seconds
    recent = db.query(Punch).filter(Punch.employee_id == employee.id, Punch.punch_type == payload.punch_type).order_by(Punch.recorded_at.desc()).first()
    if recent and recent.recorded_at.replace(tzinfo=timezone.utc).timestamp() >= duplicate_cutoff:
        return recent, None

    last = last_punch(db, employee.id)
    if settings.punch_sequence_enforced:
        sequence_error = check_sequence(last, payload.punch_type, now)
        if sequence_error:
            return reject(sequence_error, payload.latitude, payload.longitude)

    punch = Punch(
        employee_id=employee.id, geofence_id=selected.id, punch_type=payload.punch_type,
        recorded_at=now, latitude=payload.latitude, longitude=payload.longitude,
        accuracy_m=payload.accuracy_m, distance_m=dist, device_id=payload.device_id,
        idempotency_key=payload.idempotency_key, channel=channel,
        sync_status=SyncStatus.PENDING if settings.biostar_sync_enabled else SyncStatus.NOT_CONFIGURED,
    )
    db.add(punch)
    try:
        db.flush()
    except IntegrityError:  # the same key arrived twice at once (double tap, a retry on a weak signal)
        db.rollback()
        previous = (db.query(Punch).filter(Punch.idempotency_key == payload.idempotency_key)
                    .execution_options(**ALL_TENANTS).first())
        if previous is None:
            raise
        if previous.employee_id == employee.id:
            return previous, None
        return None, "La clave de operación ya fue utilizada."
    # Queue entry is committed atomically with the accepted attendance record.
    enqueue_punch(db, punch)
    for kind, detail in detect_anomalies(last, punch) + location_risks(last, punch, payload, channel):
        db.add(PunchFlag(punch_id=punch.id, kind=kind, detail=detail[:400]))
    audit(db, employee.id, "punch.accepted", "punch", str(punch.id), f"tipo={payload.punch_type.value}; geocerca={selected.id}; distancia_m={dist:.1f}")
    db.commit()
    db.refresh(punch)
    return punch, None


PUNCH_LABELS = {"entry": "entrada", "exit": "salida", "break_start": "inicio de comida", "break_end": "regreso de comida"}
NEXT_ALLOWED = {
    None: {PunchType.ENTRY},
    PunchType.EXIT: {PunchType.ENTRY},
    PunchType.ENTRY: {PunchType.EXIT, PunchType.BREAK_START},
    PunchType.BREAK_START: {PunchType.BREAK_END},
    PunchType.BREAK_END: {PunchType.EXIT, PunchType.BREAK_START},
}


def _aware(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value


def last_punch(db: Session, employee_id: int) -> Punch | None:
    return db.query(Punch).filter(Punch.employee_id == employee_id).order_by(Punch.recorded_at.desc(), Punch.id.desc()).first()


def check_sequence(last: Punch | None, punch_type: PunchType, now: datetime) -> str | None:
    """Entrada → (comida → regreso)* → salida. A shift open longer than
    SHIFT_MAX_HOURS is considered abandoned (forgotten exit) and a new entry is allowed."""
    previous = last.punch_type if last else None
    if last and now - _aware(last.recorded_at) > timedelta(hours=settings.shift_max_hours):
        previous = None
    if punch_type in NEXT_ALLOWED[previous]:
        return None
    expected = " o ".join(sorted(PUNCH_LABELS[t.value] for t in NEXT_ALLOWED[previous]))
    after = f"después de {PUNCH_LABELS[previous.value]}" if previous else "sin una jornada abierta"
    return f"No puedes registrar {PUNCH_LABELS[punch_type.value]} {after}. Lo siguiente permitido es: {expected}."


def location_risks(previous: Punch | None, punch: Punch, payload, channel: str) -> list[tuple[str, str]]:
    """0.7.2 · risk signals about the location itself. They never block: GPS can't prove presence on its own
    (a modified phone can report anything), so these mark punches for a person to review."""
    flags: list[tuple[str, str]] = []
    if channel == "app" and getattr(payload, "mock_location", None) is None:
        flags.append(("location_unverified", "La app no informó si la ubicación es simulada (versión antigua o modificada)."))
    if punch.accuracy_m is not None and punch.accuracy_m < 3:
        flags.append(("accuracy_suspicious", f"Precisión reportada de {punch.accuracy_m:.1f} m: un GPS real casi nunca es tan exacto; "
                                             "suele indicar una ubicación simulada."))
    if previous and round(previous.latitude, 6) == round(punch.latitude, 6) and round(previous.longitude, 6) == round(punch.longitude, 6) \
            and (_aware(punch.recorded_at) - _aware(previous.recorded_at)).total_seconds() > 120:
        flags.append(("same_coordinates", "Mismas coordenadas exactas que la checada anterior; un GPS real varía un poco cada vez."))
    return flags


def detect_anomalies(previous: Punch | None, punch: Punch) -> list[tuple[str, str]]:
    """Flags for review; they never block a punch that passed every rule."""
    flags: list[tuple[str, str]] = []
    if not previous:
        return flags
    from app.geo import distance_m as _distance
    meters = _distance(previous.latitude, previous.longitude, punch.latitude, punch.longitude)
    seconds = max(1.0, (_aware(punch.recorded_at) - _aware(previous.recorded_at)).total_seconds())
    speed_kmh = meters / seconds * 3.6
    if meters >= settings.anomaly_min_distance_m and speed_kmh > settings.anomaly_max_speed_kmh and seconds < 86400:
        flags.append(("impossible_travel", f"{meters/1000:.1f} km en {seconds/60:.0f} min (≈{speed_kmh:.0f} km/h) desde la checada anterior."))
    # Before 0.7.2 the browser sent its user agent as «device»; the first punch with the new id is not a change.
    if previous.device_id and punch.device_id and previous.device_id != punch.device_id and not previous.device_id.startswith("Mozilla/"):
        flags.append(("device_changed", "La checada se hizo desde un dispositivo distinto al de la checada anterior."))
    return flags

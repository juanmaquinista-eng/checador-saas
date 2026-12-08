"""1.0.0: staff groups, schedules (per group or per person) and company holidays.

A schedule is ``{"tolerance": 10, "days": {"0": ["09:00", "18:00"], ...}}``: keys are weekdays (0 = Monday), a missing
day is a day off and ``tolerance`` is the minutes allowed after the start before an entry counts as late.
"""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, field_validator
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import AppUser, AttendanceNote, BioStarEmployee, Holiday, Leave, OvertimeAuthorization, StaffGroup
from app.permissions import require_perm
from app.services import audit

router = APIRouter(prefix="/api/admin")
_HHMM = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


class Schedule(BaseModel):
    tolerance: int = Field(default=10, ge=0, le=120)
    days: dict[str, list[str]] = Field(default_factory=dict)

    @field_validator("days")
    @classmethod
    def check_days(cls, days: dict[str, list[str]]) -> dict[str, list[str]]:
        for day, hours in days.items():
            if day not in {"0", "1", "2", "3", "4", "5", "6"}:
                raise ValueError("Día de la semana no válido.")
            if len(hours) != 2 or not all(_HHMM.match(h) for h in hours) or hours[0] == hours[1]:
                raise ValueError("Cada día lleva hora de entrada y de salida distintas, con formato HH:MM.")
        return days


def expected_hours(schedule: dict | None, day: date, holidays: set[date]) -> tuple[str, str] | None:
    """The (entry, exit) a person is expected to keep that day, or None for a day off."""
    if not schedule or day in holidays:
        return None
    hours = (schedule.get("days") or {}).get(str(day.weekday()))
    return (hours[0], hours[1]) if hours else None


def _clock(hhmm: str) -> int:
    hours, minutes = hhmm.split(":")
    return int(hours) * 60 + int(minutes)


def _gap(earlier: str, later: str) -> int:
    """Minutes from one clock time to another, the shorter way around midnight (-720..719)."""
    return (_clock(later) - _clock(earlier) + 720) % 1440 - 720


def late_minutes(schedule: dict, expected: tuple[str, str], first_in: str | None) -> int:
    """Minutes after the start plus tolerance; an entry inside the tolerance is on time (it then counts as 0).
    A night shift's entry after midnight (22:00 shift, entry 00:10) is 130 minutes late, not 21 hours early."""
    if not first_in:
        return 0
    late = _gap(expected[0], first_in)
    return late if late > int(schedule.get("tolerance", 0)) else 0


def shift_day(schedule: dict | None, local: datetime) -> date:
    """The day whose shift an event belongs to. An event early in the morning closes the night shift that began the
    evening before (22:00-06:00): it counts until halfway to the next start, so 22:00 → 06:00 is one working day."""
    day = local.date()
    days_ = (schedule or {}).get("days") or {}
    night = days_.get(str((day - timedelta(days=1)).weekday()))
    if not night or night[1] > night[0]:
        return day
    end = _clock(night[1])
    own = days_.get(str(day.weekday()))
    next_start = max(end, _clock(own[0]) if own else _clock(night[0]))
    return day - timedelta(days=1) if local.hour * 60 + local.minute < (end + next_start) // 2 else day


def schedule_of(employee: BioStarEmployee | None, groups: dict[int, StaffGroup]) -> dict | None:
    if employee is None:
        return None
    if employee.schedule:
        return employee.schedule
    group = groups.get(employee.group_id) if employee.group_id else None
    return group.schedule if group else None


# ------------------------------------------------------------------ groups
class GroupIn(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    schedule: Schedule


def _group_view(group: StaffGroup, members: int) -> dict:
    return {"id": group.id, "name": group.name, "schedule": group.schedule, "members": members}


@router.get("/groups")
def list_groups(_: AppUser = Depends(require_perm("employees.view")), db: Session = Depends(get_db)):
    counts: dict[int, int] = {}
    for (gid,) in db.query(BioStarEmployee.group_id).filter(BioStarEmployee.group_id.is_not(None)):
        counts[gid] = counts.get(gid, 0) + 1
    return [_group_view(g, counts.get(g.id, 0)) for g in db.query(StaffGroup).order_by(StaffGroup.name)]


def _name_free(db: Session, name: str, exclude: int | None = None) -> None:
    query = db.query(StaffGroup).filter(StaffGroup.name == name)
    if exclude:
        query = query.filter(StaffGroup.id != exclude)
    if query.first():
        raise HTTPException(409, "Ya hay un grupo con ese nombre.")


@router.post("/groups", status_code=201)
def create_group(payload: GroupIn, staff: AppUser = Depends(require_perm("employees.edit")), db: Session = Depends(get_db)):
    name = payload.name.strip()
    _name_free(db, name)
    group = StaffGroup(name=name, schedule=payload.schedule.model_dump())
    db.add(group)
    db.flush()
    audit(db, staff.id, "groups.created", "staff_group", str(group.id), name)
    db.commit()
    return _group_view(group, 0)


@router.put("/groups/{group_id}")
def update_group(group_id: int, payload: GroupIn, staff: AppUser = Depends(require_perm("employees.edit")), db: Session = Depends(get_db)):
    group = db.get(StaffGroup, group_id)
    if group is None:
        raise HTTPException(404, "Grupo no encontrado.")
    name = payload.name.strip()
    _name_free(db, name, exclude=group_id)
    group.name, group.schedule = name, payload.schedule.model_dump()
    audit(db, staff.id, "groups.updated", "staff_group", str(group_id), name)
    db.commit()
    return _group_view(group, db.query(BioStarEmployee).filter(BioStarEmployee.group_id == group_id).count())


@router.delete("/groups/{group_id}")
def delete_group(group_id: int, staff: AppUser = Depends(require_perm("employees.edit")), db: Session = Depends(get_db)):
    group = db.get(StaffGroup, group_id)
    if group is None:
        raise HTTPException(404, "Grupo no encontrado.")
    db.query(BioStarEmployee).filter(BioStarEmployee.group_id == group_id).update({"group_id": None})
    db.delete(group)
    audit(db, staff.id, "groups.deleted", "staff_group", str(group_id), group.name)
    db.commit()
    return {"deleted": True}


# ------------------------------------------------------------------ one person's schedule
class AssignIn(BaseModel):
    group_id: int | None = None
    schedule: Schedule | None = None  # its own schedule; wins over the group's


@router.put("/directory/employees/{employee_id}/schedule")
def assign_schedule(employee_id: str, payload: AssignIn, staff: AppUser = Depends(require_perm("employees.edit")),
                    db: Session = Depends(get_db)):
    from app.biostar_sync import directory_entry
    from app.scopes import ensure_in_scope
    employee = directory_entry(db, employee_id)
    if employee is None:
        raise HTTPException(404, "Empleado no encontrado.")
    ensure_in_scope(db, staff, employee_id)
    if payload.group_id is not None and db.get(StaffGroup, payload.group_id) is None:
        raise HTTPException(404, "Grupo no encontrado.")
    had_schedule = bool(employee.schedule or employee.group_id)
    employee.group_id = payload.group_id
    employee.schedule = payload.schedule.model_dump() if payload.schedule else None
    if not (employee.schedule or employee.group_id):
        employee.schedule_since = None
    elif not had_schedule or employee.schedule_since is None:
        employee.schedule_since = today()  # no absences before anyone told this person when to come
    audit(db, staff.id, "groups.assigned", "employee", employee_id, f"grupo={payload.group_id}; propio={bool(payload.schedule)}")
    db.commit()
    return {"id": employee_id, "group_id": employee.group_id, "schedule": employee.schedule,
            "schedule_since": employee.schedule_since.isoformat() if employee.schedule_since else None}


# ------------------------------------------------------------------ holidays
class HolidayIn(BaseModel):
    day: date
    name: str = Field(min_length=2, max_length=120)


@router.get("/holidays")
def list_holidays(year: int | None = None, _: AppUser = Depends(require_perm("employees.view")), db: Session = Depends(get_db)):
    year = year or today().year
    rows = db.query(Holiday).filter(Holiday.day >= date(year, 1, 1), Holiday.day < date(year + 1, 1, 1)).order_by(Holiday.day)
    return [{"id": h.id, "day": h.day.isoformat(), "name": h.name} for h in rows]


@router.post("/holidays", status_code=201)
def add_holiday(payload: HolidayIn, staff: AppUser = Depends(require_perm("employees.edit")), db: Session = Depends(get_db)):
    if db.query(Holiday).filter(Holiday.day == payload.day).first():
        raise HTTPException(409, "Ese día ya está marcado como festivo.")
    holiday = Holiday(day=payload.day, name=payload.name.strip())
    db.add(holiday)
    db.flush()
    audit(db, staff.id, "holidays.added", "holiday", str(holiday.id), f"{payload.day} {holiday.name}")
    db.commit()
    return {"id": holiday.id, "day": holiday.day.isoformat(), "name": holiday.name}


@router.delete("/holidays/{holiday_id}")
def delete_holiday(holiday_id: int, staff: AppUser = Depends(require_perm("employees.edit")), db: Session = Depends(get_db)):
    holiday = db.get(Holiday, holiday_id)
    if holiday is None:
        raise HTTPException(404, "Festivo no encontrado.")
    db.delete(holiday)
    audit(db, staff.id, "holidays.deleted", "holiday", str(holiday_id), str(holiday.day))
    db.commit()
    return {"deleted": True}


# ------------------------------------------------------------------ vacations and leave
LEAVE_KINDS = {"vacaciones": "Vacaciones", "permiso_con_goce": "Permiso con goce", "permiso_sin_goce": "Permiso sin goce",
               "incapacidad": "Incapacidad"}


class LeaveIn(BaseModel):
    biostar_user_id: str = Field(min_length=1, max_length=80)
    kind: str = Field(pattern="^(" + "|".join(LEAVE_KINDS) + ")$")
    start: date
    end: date
    note: str | None = Field(default=None, max_length=300)


def _leave_view(leave: Leave, names: dict[str, str]) -> dict:
    return {"id": leave.id, "biostar_user_id": leave.biostar_user_id, "name": names.get(leave.biostar_user_id, leave.biostar_user_id),
            "kind": leave.kind, "kind_label": LEAVE_KINDS[leave.kind], "start": leave.start.isoformat(), "end": leave.end.isoformat(),
            "note": leave.note}


@router.get("/leaves")
def list_leaves(date_from: date | None = None, date_to: date | None = None, staff: AppUser = Depends(require_perm("employees.view")),
                db: Session = Depends(get_db)):
    from app.scopes import allowed_biostar_ids
    start = date_from or today().replace(day=1)
    end = date_to or start + timedelta(days=92)
    allowed = allowed_biostar_ids(db, staff)
    names = {e.biostar_user_id: e.name for e in db.query(BioStarEmployee)}
    rows = db.query(Leave).filter(Leave.end >= start, Leave.start <= end).order_by(Leave.start)
    return [_leave_view(r, names) for r in rows if allowed is None or r.biostar_user_id in allowed]


@router.post("/leaves", status_code=201)
def add_leave(payload: LeaveIn, staff: AppUser = Depends(require_perm("employees.edit")), db: Session = Depends(get_db)):
    from app.biostar_sync import directory_entry
    from app.scopes import ensure_in_scope
    employee = directory_entry(db, payload.biostar_user_id)
    if employee is None:
        raise HTTPException(404, "Empleado no encontrado.")
    ensure_in_scope(db, staff, payload.biostar_user_id)
    if payload.end < payload.start or (payload.end - payload.start).days > 365:
        raise HTTPException(422, "Revisa las fechas: la final va después de la inicial y el periodo es de un año como máximo.")
    if db.query(Leave).filter(Leave.biostar_user_id == payload.biostar_user_id, Leave.end >= payload.start,
                              Leave.start <= payload.end).first():
        raise HTTPException(409, "Esa persona ya tiene vacaciones o un permiso en esas fechas.")
    leave = Leave(**payload.model_dump(), created_by=staff.id)
    db.add(leave)
    db.flush()
    audit(db, staff.id, "leaves.added", "leave", str(leave.id), f"{employee.name}: {leave.kind} {leave.start}..{leave.end}")
    db.commit()
    return _leave_view(leave, {employee.biostar_user_id: employee.name})


@router.delete("/leaves/{leave_id}")
def delete_leave(leave_id: int, staff: AppUser = Depends(require_perm("employees.edit")), db: Session = Depends(get_db)):
    from app.scopes import ensure_in_scope
    leave = db.get(Leave, leave_id)
    if leave is None:
        raise HTTPException(404, "Registro no encontrado.")
    ensure_in_scope(db, staff, leave.biostar_user_id)
    db.delete(leave)
    audit(db, staff.id, "leaves.deleted", "leave", str(leave_id), f"{leave.biostar_user_id}: {leave.kind} {leave.start}..{leave.end}")
    db.commit()
    return {"deleted": True}


def leaves_between(db: Session, start: date, end: date) -> dict[tuple[str, date], str]:
    """(employee, day) -> kind, for every day of every leave that touches the range."""
    out: dict[tuple[str, date], str] = {}
    for leave in db.query(Leave).filter(Leave.end >= start, Leave.start <= end):
        for day in days(max(start, leave.start), min(end, leave.end)):
            out[(leave.biostar_user_id, day)] = leave.kind
    return out


# ------------------------------------------------------------------ overtime
class OvertimeIn(BaseModel):
    biostar_user_id: str = Field(min_length=1, max_length=80)
    day: date
    minutes: int = Field(ge=15, le=720)
    note: str | None = Field(default=None, max_length=300)


def _overtime_view(row: OvertimeAuthorization, names: dict[str, str]) -> dict:
    return {"id": row.id, "biostar_user_id": row.biostar_user_id, "name": names.get(row.biostar_user_id, row.biostar_user_id),
            "day": row.day.isoformat(), "minutes": row.minutes, "note": row.note,
            "created_at": row.created_at.isoformat() if row.created_at else None}


@router.get("/overtime")
def list_overtime(date_from: date | None = None, date_to: date | None = None, staff: AppUser = Depends(require_perm("employees.view")),
                  db: Session = Depends(get_db)):
    from app.scopes import allowed_biostar_ids
    start = date_from or today().replace(day=1)
    end = date_to or start + timedelta(days=92)
    allowed = allowed_biostar_ids(db, staff)
    names = {e.biostar_user_id: e.name for e in db.query(BioStarEmployee)}
    rows = db.query(OvertimeAuthorization).filter(OvertimeAuthorization.day >= start, OvertimeAuthorization.day <= end)
    return [_overtime_view(r, names) for r in rows.order_by(OvertimeAuthorization.day)
            if allowed is None or r.biostar_user_id in allowed]


@router.post("/overtime", status_code=201)
def authorize_overtime(payload: OvertimeIn, staff: AppUser = Depends(require_perm("employees.edit")), db: Session = Depends(get_db)):
    from app.biostar_sync import directory_entry
    from app.scopes import ensure_in_scope
    employee = directory_entry(db, payload.biostar_user_id)
    if employee is None:
        raise HTTPException(404, "Empleado no encontrado.")
    ensure_in_scope(db, staff, payload.biostar_user_id)
    if db.query(OvertimeAuthorization).filter(OvertimeAuthorization.biostar_user_id == payload.biostar_user_id,
                                              OvertimeAuthorization.day == payload.day).first():
        raise HTTPException(409, "Esa persona ya tiene horas extra autorizadas ese día; cancélalas para cambiarlas.")
    row = OvertimeAuthorization(**payload.model_dump(), created_by=staff.id)
    db.add(row)
    db.flush()
    audit(db, staff.id, "overtime.authorized", "overtime", str(row.id), f"{employee.name}: {row.day} {row.minutes} min")
    db.commit()
    return _overtime_view(row, {employee.biostar_user_id: employee.name})


@router.delete("/overtime/{overtime_id}")
def cancel_overtime(overtime_id: int, staff: AppUser = Depends(require_perm("employees.edit")), db: Session = Depends(get_db)):
    from app.scopes import ensure_in_scope
    row = db.get(OvertimeAuthorization, overtime_id)
    if row is None:
        raise HTTPException(404, "Autorización no encontrada.")
    ensure_in_scope(db, staff, row.biostar_user_id)
    db.delete(row)
    audit(db, staff.id, "overtime.cancelled", "overtime", str(overtime_id), f"{row.biostar_user_id}: {row.day} {row.minutes} min")
    db.commit()
    return {"deleted": True}


def overtime_between(db: Session, start: date, end: date) -> dict[tuple[str, date], int]:
    return {(r.biostar_user_id, r.day): r.minutes
            for r in db.query(OvertimeAuthorization).filter(OvertimeAuthorization.day >= start, OvertimeAuthorization.day <= end)}


def extra_minutes(expected: tuple[str, str] | None, worked: int, breaks: int) -> int:
    """Time beyond the scheduled shift; on a day off (or holiday) every worked minute is extra."""
    if not expected:
        return worked
    start, end = (datetime.strptime(h, "%H:%M") for h in expected)
    shift = int((end - start).total_seconds() // 60) % 1440  # a night shift ends the next day
    return max(0, worked + breaks - shift)


def split_overtime(rows: list[dict], double_hours_week: int) -> None:
    """Paid overtime of each person's week is double up to the company's hours, triple beyond. Adds the fields to rows.
    shortcut: a week cut by the report's start only counts the days inside the report; start reports on a Monday."""
    used: dict[tuple[str, int, int], int] = {}
    for row in sorted(rows, key=lambda r: r["date"]):
        week = date.fromisoformat(row["date"]).isocalendar()
        key = (row["biostar_user_id"], week[0], week[1])
        double = min(row["overtime_paid_minutes"], max(0, double_hours_week * 60 - used.get(key, 0)))
        used[key] = used.get(key, 0) + row["overtime_paid_minutes"]
        row["overtime_double_minutes"] = double
        row["overtime_triple_minutes"] = row["overtime_paid_minutes"] - double


def today() -> date:
    from zoneinfo import ZoneInfo
    from app.config import settings
    return datetime.now(ZoneInfo(settings.app_timezone)).date()


def holidays_between(db: Session, start: date, end: date) -> set[date]:
    return {h.day for h in db.query(Holiday).filter(Holiday.day >= start, Holiday.day <= end)}


def days(start: date, end: date):
    for offset in range((end - start).days + 1):
        yield start + timedelta(days=offset)


# ------------------------------------------------------------------ late-arrival rules of the company
RULE_FIELDS = ["late_absence_enabled", "late_absence_minutes", "lates_to_absence_enabled", "lates_to_absence_count",
               "lates_to_absence_period", "early_leave_enabled", "early_leave_tolerance", "lunch_enabled", "lunch_minutes",
               "lunch_tolerance", "overtime_double_hours_week"]


def _rules() -> dict:
    from app.config import settings
    return {name: getattr(settings, name) for name in RULE_FIELDS}


@router.get("/attendance-rules")
def get_rules(_: AppUser = Depends(require_perm("employees.view"))):
    return _rules()


@router.put("/attendance-rules")
def put_rules(payload: dict, staff: AppUser = Depends(require_perm("attendance.edit")), db: Session = Depends(get_db)):
    from app import settings_store
    unknown = set(payload) - set(RULE_FIELDS)
    if unknown:
        raise HTTPException(422, f"Campos no válidos: {', '.join(sorted(unknown))}.")
    try:
        settings_store.save(db, payload, actor_id=staff.id, action="attendance.rules")
    except settings_store.SettingsError as exc:
        raise HTTPException(422, str(exc))
    return _rules()


def early_minutes(expected: tuple[str, str], last_out: str | None) -> int:
    """Minutes the exit came before the scheduled end (a night shift's 23:30 exit is 6.5 h before its 06:00 end)."""
    return max(0, _gap(last_out, expected[1])) if last_out else 0


# ------------------------------------------------------------------ waived penalties and comments
class NoteIn(BaseModel):
    biostar_user_id: str = Field(min_length=1, max_length=80)
    day: date
    waived: bool = False
    comment: str = Field(min_length=3, max_length=500)


def notes_between(db: Session, start: date, end: date) -> dict[tuple[str, date], AttendanceNote]:
    return {(n.biostar_user_id, n.day): n
            for n in db.query(AttendanceNote).filter(AttendanceNote.day >= start, AttendanceNote.day <= end)}


@router.put("/attendance-notes")
def put_note(payload: NoteIn, staff: AppUser = Depends(require_perm("attendance.waive")), db: Session = Depends(get_db)):
    from app.biostar_sync import directory_entry
    from app.scopes import ensure_in_scope
    employee = directory_entry(db, payload.biostar_user_id)
    if employee is None:
        raise HTTPException(404, "Empleado no encontrado.")
    ensure_in_scope(db, staff, payload.biostar_user_id)
    note = db.query(AttendanceNote).filter(AttendanceNote.biostar_user_id == payload.biostar_user_id,
                                           AttendanceNote.day == payload.day).first()
    if note is None:
        note = AttendanceNote(biostar_user_id=payload.biostar_user_id, day=payload.day)
        db.add(note)
    note.waived, note.comment, note.created_by = payload.waived, payload.comment.strip(), staff.id
    db.flush()
    audit(db, staff.id, "attendance.waived" if payload.waived else "attendance.commented", "attendance_note", str(note.id),
          f"{employee.name} {payload.day}: {note.comment}")
    db.commit()
    return {"id": note.id, "waived": note.waived, "comment": note.comment}


@router.delete("/attendance-notes")
def delete_note(biostar_user_id: str, day: date, staff: AppUser = Depends(require_perm("attendance.waive")),
                db: Session = Depends(get_db)):
    from app.scopes import ensure_in_scope
    ensure_in_scope(db, staff, biostar_user_id)
    note = db.query(AttendanceNote).filter(AttendanceNote.biostar_user_id == biostar_user_id, AttendanceNote.day == day).first()
    if note is None:
        raise HTTPException(404, "Ese día no tiene comentario.")
    db.delete(note)
    audit(db, staff.id, "attendance.note_deleted", "attendance_note", str(note.id), f"{biostar_user_id} {day}")
    db.commit()
    return {"deleted": True}

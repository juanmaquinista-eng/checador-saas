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
from app.models import AppUser, BioStarEmployee, Holiday, StaffGroup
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


def late_minutes(schedule: dict, expected: tuple[str, str], first_in: str | None) -> int:
    """Minutes after the start plus tolerance; an entry inside the tolerance is on time (it then counts as 0)."""
    if not first_in:
        return 0
    start = datetime.strptime(expected[0], "%H:%M")
    late = int((datetime.strptime(first_in, "%H:%M") - start).total_seconds() // 60)
    return late if late > int(schedule.get("tolerance", 0)) else 0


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
    employee = directory_entry(db, employee_id)
    if employee is None:
        raise HTTPException(404, "Empleado no encontrado.")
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


def today() -> date:
    from zoneinfo import ZoneInfo
    from app.config import settings
    return datetime.now(ZoneInfo(settings.app_timezone)).date()


def holidays_between(db: Session, start: date, end: date) -> set[date]:
    return {h.day for h in db.query(Holiday).filter(Holiday.day >= start, Holiday.day <= end)}


def days(start: date, end: date):
    for offset in range((end - start).days + 1):
        yield start + timedelta(days=offset)

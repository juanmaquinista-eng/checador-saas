"""Unified attendance report: BioStar X readers + CANE-IT mobile punches.

Sources, deduplicated:
- BioStar X events (any reader, plus mobile punches already imported through
  the virtual device).
- CANE-IT mobile punches not yet visible in BioStar X (queued, retrying or
  failed); they are flagged so the report never silently loses a check-in.

Direction (entry/exit/break) comes from the BioStar X T&A key when configured
(BIOSTAR_TNA_KEYS_JSON), or from the mobile punch type. Without directions the
first event of the day is treated as entry and the last as exit.
"""
from __future__ import annotations

import csv
import io
import json
from collections import defaultdict
from datetime import date, datetime, time, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

from app.config import settings
from app.models import AppUser, BioStarEmployee, BioStarEvent, Geofence, Punch, StaffGroup
from app.schedules import (LEAVE_KINDS, days, early_minutes, expected_hours, extra_minutes, holidays_between, late_minutes,
                            leaves_between, notes_between, overtime_between, schedule_of, shift_day, split_overtime, today)

MATCH_WINDOW = timedelta(seconds=max(3, settings.biostar_outbox_verification_window_seconds))
SOURCE_LABELS = {"device": "Checador BioStar X", "mobile": "Móvil (en BioStar X)", "mobile_pending": "Móvil (pendiente de BioStar X)"}


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def _tna_directions() -> dict[str, str]:
    try:
        mapping = json.loads(settings.biostar_tna_keys_json or "{}")
    except ValueError:
        return {}
    return {str(key): str(direction) for direction, key in mapping.items() if key not in (None, "")}


def local_range(date_from: date, date_to: date) -> tuple[datetime, datetime, ZoneInfo]:
    tz = ZoneInfo(settings.app_timezone)
    start = datetime.combine(date_from, time.min, tz).astimezone(timezone.utc)
    end = datetime.combine(date_to + timedelta(days=1), time.min, tz).astimezone(timezone.utc)
    return start, end, tz


def collect_events(db: Session, date_from: date, date_to: date, *, biostar_user_id: str | None = None) -> list[dict[str, Any]]:
    """Every attendance event of the range: BioStar X (devices and mobile imports) plus local mobile punches.

    0.7.2 · one-to-one reconciliation. A local punch hides the BioStar X copy of itself and nothing else:
      1. exact match: the punch carries the BioStar X event id found when the outbox verified it;
      2. otherwise the closest *unclaimed* mobile event of the same employee inside the verification window,
         with a compatible direction. Each BioStar X event is used by one punch at most;
      3. a punch with more than one possible event is matched to the closest and marked «revisar»;
         a punch with no event stays visible as «pendiente en BioStar X». Nothing is dropped.
    """
    start, end, tz = local_range(date_from, date_to)
    directions = _tna_directions()
    # Look a little beyond the range so a punch at 23:59:59 still finds its copy at 00:00:01.
    q = db.query(BioStarEvent).filter(BioStarEvent.occurred_at >= start - MATCH_WINDOW, BioStarEvent.occurred_at < end + MATCH_WINDOW)
    if biostar_user_id:
        q = q.filter(BioStarEvent.biostar_user_id == biostar_user_id)
    events: list[dict[str, Any]] = []
    mobile_by_id: dict[str, dict[str, Any]] = {}
    mobile_by_user: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for ev in q.all():
        at = _utc(ev.occurred_at)
        item = {
            "biostar_user_id": ev.biostar_user_id, "at": at, "local": at.astimezone(tz),
            "source": "mobile" if ev.is_mobile else "device",
            "where": ev.device_name or ev.device_id, "direction": directions.get(ev.tna_key or ""),
            "ref": f"biostar:{ev.event_id}", "in_range": start <= at < end, "claimed": False,
        }
        events.append(item)
        if ev.is_mobile:
            mobile_by_id[str(ev.event_id)] = item
            mobile_by_user[ev.biostar_user_id].append(item)

    pq = (db.query(Punch, AppUser, Geofence)
          .join(AppUser, AppUser.id == Punch.employee_id)
          .join(Geofence, Geofence.id == Punch.geofence_id)
          .filter(Punch.recorded_at >= start, Punch.recorded_at < end, AppUser.biostar_user_id.isnot(None)))
    if biostar_user_id:
        pq = pq.filter(AppUser.biostar_user_id == biostar_user_id)
    punches = sorted(pq.all(), key=lambda row: (_utc(row[0].recorded_at), row[0].id))

    def claim(item: dict[str, Any], punch: Punch, fence: Geofence, review: bool) -> None:
        item["claimed"] = True
        item["direction"] = item["direction"] or punch.punch_type.value
        item["where"] = fence.name
        item["punch_id"] = punch.id
        if review:
            item["review"] = True

    pending: list[tuple[Punch, AppUser, Geofence]] = []
    for punch, user, fence in punches:  # pass 1: exact BioStar X event id
        exact = mobile_by_id.get(str(punch.biostar_event_ref or ""))
        if exact is not None and not exact["claimed"] and exact["biostar_user_id"] == user.biostar_user_id:
            claim(exact, punch, fence, review=False)
        else:
            pending.append((punch, user, fence))
    for punch, user, fence in pending:  # pass 2: closest unclaimed event in the window
        at = _utc(punch.recorded_at)
        candidates = [item for item in mobile_by_user.get(user.biostar_user_id, [])
                      if not item["claimed"] and abs(item["at"] - at) <= MATCH_WINDOW
                      and item["direction"] in (None, punch.punch_type.value)]
        if candidates:
            candidates.sort(key=lambda item: abs(item["at"] - at))
            claim(candidates[0], punch, fence, review=len(candidates) > 1)
            continue
        events.append({
            "biostar_user_id": user.biostar_user_id, "at": at, "local": at.astimezone(tz),
            "source": "mobile_pending", "where": fence.name, "direction": punch.punch_type.value,
            "ref": f"punch:{punch.id}", "sync_status": punch.sync_status.value, "in_range": True,
        })
    result = [item for item in events if item.pop("in_range")]
    for item in result:
        item.pop("claimed", None)
    result.sort(key=lambda item: (item["biostar_user_id"], item["at"]))
    return result


def _minutes(a: datetime, b: datetime) -> int:
    return max(0, int((b - a).total_seconds() // 60))


def summarize_day(items: list[dict[str, Any]]) -> dict[str, Any]:
    items = sorted(items, key=lambda item: item["at"])
    has_directions = any(item["direction"] for item in items)
    worked = breaks = 0
    incomplete = False
    if has_directions:
        open_entry = open_break = None
        for item in items:
            d = item["direction"]
            if d == "entry":
                if open_entry is not None:
                    incomplete = True
                open_entry = item["at"]
            elif d == "exit":
                if open_entry is None:
                    incomplete = True
                else:
                    worked += _minutes(open_entry, item["at"])
                    open_entry = None
            elif d == "break_start":
                open_break = item["at"]
            elif d == "break_end" and open_break is not None:
                breaks += _minutes(open_break, item["at"])
                open_break = None
        if open_entry is not None:
            incomplete = True
        worked = max(0, worked - breaks)
        entries = [i for i in items if i["direction"] == "entry"]
        exits = [i for i in items if i["direction"] == "exit"]
        first_in = entries[0]["local"] if entries else None
        last_out = exits[-1]["local"] if exits else None
    else:
        first_in = items[0]["local"]
        last_out = items[-1]["local"] if len(items) > 1 else None
        incomplete = len(items) < 2
        worked = _minutes(items[0]["at"], items[-1]["at"]) if len(items) > 1 else 0
    return {
        "first_in": first_in.strftime("%H:%M") if first_in else None,
        "last_out": last_out.strftime("%H:%M") if last_out else None,
        "worked_minutes": worked,
        "break_minutes": breaks,
        "worked_hours": round(worked / 60, 2),
        "events": len(items),
        "incomplete": incomplete,
        "sources": sorted({item["source"] for item in items}),
        "pending_in_biostar": sum(1 for item in items if item["source"] == "mobile_pending"),
        "to_review": sum(1 for item in items if item.get("review")),
    }


NO_EVENTS = {"first_in": None, "last_out": None, "worked_minutes": 0, "break_minutes": 0, "worked_hours": 0.0, "events": 0,
             "incomplete": False, "sources": [], "pending_in_biostar": 0, "to_review": 0}


def attendance_report(db: Session, date_from: date, date_to: date, *, biostar_user_id: str | None = None,
                      department: str | None = None, q: str | None = None,
                      allowed_ids: set[str] | None = None) -> dict[str, Any]:
    if date_to < date_from:
        raise ValueError("La fecha final debe ser igual o posterior a la inicial.")
    if (date_to - date_from).days > 92:
        raise ValueError("El rango máximo del reporte es de 93 días.")
    employees = {e.biostar_user_id: e for e in db.query(BioStarEmployee).all()}
    groups = {g.id: g for g in db.query(StaffGroup).all()}
    holidays = holidays_between(db, date_from, date_to)
    leaves = leaves_between(db, date_from, date_to)
    authorized = overtime_between(db, date_from, date_to)
    notes = notes_between(db, date_from, date_to)
    grouped: dict[tuple[str, date], list[dict[str, Any]]] = defaultdict(list)
    # One more day of events: the last night shift of the range ends the next morning.
    for item in collect_events(db, date_from, date_to + timedelta(days=1), biostar_user_id=biostar_user_id):
        uid = item["biostar_user_id"]
        day = shift_day(schedule_of(employees.get(uid), groups), item["local"])
        if date_from <= day <= date_to:
            grouped[(uid, day)].append(item)
    needle = (q or "").strip().lower()

    def wanted(uid: str, emp: BioStarEmployee | None) -> bool:
        name = emp.name if emp else uid
        return ((allowed_ids is None or uid in allowed_ids) and (not department or ((emp.department if emp else None) or "") == department)
                and (not needle or needle in name.lower() or needle in uid.lower()))

    def row(uid: str, day: date, summary: dict[str, Any]) -> dict[str, Any]:
        emp = employees.get(uid)
        schedule = schedule_of(emp, groups)
        expected = expected_hours(schedule, day, holidays)
        leave = leaves.get((uid, day))
        note = notes.get((uid, day))
        extra = extra_minutes(expected, summary["worked_minutes"], summary["break_minutes"]) if summary["events"] else 0
        rules = expected and summary["events"] and not leave
        late = late_minutes(schedule, expected, summary["first_in"]) if rules else 0
        early = early_minutes(expected, summary["last_out"]) if rules and settings.early_leave_enabled else 0
        lunch = summary["break_minutes"] - settings.lunch_minutes if settings.lunch_enabled \
            and summary["break_minutes"] > settings.lunch_minutes + settings.lunch_tolerance else 0
        late_absence = bool(settings.late_absence_enabled and late > settings.late_absence_minutes)
        out = {"biostar_user_id": uid, "name": emp.name if emp else uid, "department": emp.department if emp else None,
               "date": day.isoformat(), **summary, "scheduled": f"{expected[0]}-{expected[1]}" if expected else None,
               "late_minutes": late, "late_absence": late_absence,
               "absent": (not summary["events"] and bool(expected) and not leave) or late_absence,
               "early_minutes": early if early > settings.early_leave_tolerance else 0, "lunch_extra_minutes": lunch,
               "lates_absence": False, "leave": LEAVE_KINDS[leave] if leave else None,
               "waived": bool(note and note.waived), "comment": note.comment if note else None,
               # only overtime approved for that person and day is paid
               "overtime_minutes": extra, "overtime_paid_minutes": min(extra, authorized.get((uid, day), 0))}
        if out["waived"]:  # an administrator removed this day's penalties; the comment says why
            out.update(late_minutes=0, late_absence=False, absent=False, early_minutes=0, lunch_extra_minutes=0)
        return out

    rows = [row(uid, day, summarize_day(items)) for (uid, day), items in grouped.items() if wanted(uid, employees.get(uid))]
    # A scheduled working day with no event at all is an absence; today is not over yet, so it never counts.
    last_day = min(date_to, today() - timedelta(days=1))
    for uid, emp in employees.items():
        if (biostar_user_id and uid != biostar_user_id) or emp.disabled or emp.expired or not emp.schedule_since \
                or not schedule_of(emp, groups) or not wanted(uid, emp):
            continue
        for day in days(max(date_from, emp.schedule_since), last_day):
            if (uid, day) not in grouped and expected_hours(schedule_of(emp, groups), day, holidays):
                rows.append(row(uid, day, dict(NO_EVENTS)))
    split_overtime(rows, settings.overtime_double_hours_week)
    rows.sort(key=lambda row: (row["date"], row["name"].lower()))
    if settings.lates_to_absence_enabled:
        # shortcut: only late arrivals inside the report's range count; report whole months or fortnights to match the rule
        count: dict[tuple[str, str], int] = defaultdict(int)
        for r in rows:
            if r["late_minutes"] and not r["absent"]:
                d = date.fromisoformat(r["date"])
                period = f"{d:%Y-%m}" + ("" if settings.lates_to_absence_period == "month" else ("a" if d.day <= 15 else "b"))
                count[(r["biostar_user_id"], period)] += 1
                r["lates_absence"] = count[(r["biostar_user_id"], period)] % settings.lates_to_absence_count == 0
    totals = {
        "employees": len({row["biostar_user_id"] for row in rows}),
        "days": len(rows),
        "worked_hours": round(sum(row["worked_minutes"] for row in rows) / 60, 2),
        "incomplete_days": sum(1 for row in rows if row["incomplete"]),
        "pending_in_biostar": sum(row["pending_in_biostar"] for row in rows),
        "to_review": sum(row["to_review"] for row in rows),
        "late_days": sum(1 for row in rows if row["late_minutes"]),
        "absences": sum(1 for row in rows if row["absent"] or row["lates_absence"]),
        "early_days": sum(1 for row in rows if row["early_minutes"]),
        "lunch_days": sum(1 for row in rows if row["lunch_extra_minutes"]),
        "waived_days": sum(1 for row in rows if row["waived"]),
        "leave_days": sum(1 for row in rows if row["leave"]),
        "overtime_paid_hours": round(sum(row["overtime_paid_minutes"] for row in rows) / 60, 2),
        "overtime_unauthorized_hours": round(sum(row["overtime_minutes"] - row["overtime_paid_minutes"] for row in rows) / 60, 2),
        "overtime_double_hours": round(sum(row["overtime_double_minutes"] for row in rows) / 60, 2),
        "overtime_triple_hours": round(sum(row["overtime_triple_minutes"] for row in rows) / 60, 2),
    }
    return {"date_from": date_from.isoformat(), "date_to": date_to.isoformat(), "timezone": settings.app_timezone,
            "totals": totals, "rows": rows}


def event_detail(db: Session, date_from: date, date_to: date, *, biostar_user_id: str | None = None,
                 allowed_ids: set[str] | None = None) -> list[dict[str, Any]]:
    employees = {e.biostar_user_id: e.name for e in db.query(BioStarEmployee).all()}
    return [{
        "biostar_user_id": item["biostar_user_id"], "name": employees.get(item["biostar_user_id"], item["biostar_user_id"]),
        "local_datetime": item["local"].strftime("%Y-%m-%d %H:%M:%S"), "direction": item["direction"],
        "source": item["source"], "source_label": SOURCE_LABELS[item["source"]], "where": item["where"], "ref": item["ref"],
        "review": bool(item.get("review")),
    } for item in collect_events(db, date_from, date_to, biostar_user_id=biostar_user_id)
        if allowed_ids is None or item["biostar_user_id"] in allowed_ids]


def csv_safe(value: Any) -> Any:
    """0.9.1: a name that starts like a formula (=, +, -, @, tab) is not run by Excel when the CSV is opened."""
    if isinstance(value, str) and value[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + value
    return value


def report_csv(report: dict[str, Any]) -> str:
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(["Fecha", "ID BioStar X", "Empleado", "Departamento", "Entrada", "Salida", "Horas trabajadas",
                     "Minutos de descanso", "Eventos", "Incompleto", "Fuentes", "Pendientes en BioStar X",
                     "Horario", "Minutos de retardo", "Falta", "Vacaciones o permiso",
                     "Minutos extra trabajados", "Minutos extra autorizados", "Minutos extra dobles", "Minutos extra triples",
                     "Minutos de salida anticipada", "Minutos de más en comida", "Retardos acumulados = falta",
                     "Penalización quitada", "Comentario"])
    for row in report["rows"]:
        writer.writerow([row["date"], csv_safe(row["biostar_user_id"]), csv_safe(row["name"]), csv_safe(row["department"] or ""), row["first_in"] or "",
                         row["last_out"] or "", f'{row["worked_hours"]:.2f}', row["break_minutes"], row["events"],
                         "Sí" if row["incomplete"] else "No", " + ".join(SOURCE_LABELS[s] for s in row["sources"]),
                         row["pending_in_biostar"], row["scheduled"] or "", row["late_minutes"], "Sí" if row["absent"] else "No",
                         row["leave"] or "", row["overtime_minutes"], row["overtime_paid_minutes"],
                         row["overtime_double_minutes"], row["overtime_triple_minutes"], row["early_minutes"],
                         row["lunch_extra_minutes"], "Sí" if row["lates_absence"] else "No", "Sí" if row["waived"] else "No",
                         csv_safe(row["comment"] or "")])
    return "﻿" + out.getvalue()  # BOM so Excel opens accents correctly

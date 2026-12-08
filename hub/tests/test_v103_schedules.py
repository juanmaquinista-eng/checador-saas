"""1.0.0: staff groups, schedules (group or individual), holidays, late arrivals and absences in the report."""
from datetime import date, datetime, timedelta, timezone
from uuid import uuid4
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient

from app.config import settings
from app.db import SessionLocal
from app.models import AppUser, BioStarEmployee, Punch, PunchType, Role
from app.schedules import expected_hours, late_minutes
from app.tenancy import set_tenant
from tests.test_v100_tenancy import PASSWORD, _login, _other_company

MONDAY = date(2026, 11, 2)
WEEK = {"tolerance": 10, "days": {str(d): ["09:00", "18:00"] for d in range(5)}}


def test_expected_hours_and_tolerance():
    assert MONDAY.weekday() == 0
    assert expected_hours(WEEK, MONDAY, set()) == ("09:00", "18:00")
    assert expected_hours(WEEK, MONDAY + timedelta(days=5), set()) is None  # Saturday off
    assert expected_hours(WEEK, MONDAY, {MONDAY}) is None  # holiday
    assert late_minutes(WEEK, ("09:00", "18:00"), "09:10") == 0  # inside the tolerance
    assert late_minutes(WEEK, ("09:00", "18:00"), "09:11") == 11
    assert late_minutes(WEEK, ("09:00", "18:00"), "08:40") == 0


def _punch(db, user, fence, day, hhmm, kind):
    local = datetime.combine(day, datetime.strptime(hhmm, "%H:%M").time(), ZoneInfo(settings.app_timezone)).astimezone(timezone.utc)
    db.add(Punch(employee_id=user.id, geofence_id=fence, punch_type=kind, recorded_at=local, latitude=19.43, longitude=-99.13,
                 accuracy_m=5, distance_m=0, idempotency_key=uuid4().hex))


def test_report_shows_late_arrivals_absences_and_respects_holidays():
    tid, admin, fence = _other_company()
    from app.main import app
    with TestClient(app) as client:
        h = _login(client, admin, PASSWORD)
        bad = client.post("/api/admin/groups", headers=h, json={"name": "Mal", "schedule": {"days": {"0": ["09:00", "09:00"]}}})
        assert bad.status_code == 422
        group = client.post("/api/admin/groups", headers=h, json={"name": "Oficina", "schedule": WEEK})
        assert group.status_code == 201, group.text
        assert client.post("/api/admin/groups", headers=h, json={"name": "Oficina", "schedule": WEEK}).status_code == 409
        assert client.post("/api/admin/holidays", headers=h, json={"day": str(MONDAY + timedelta(days=2)), "name": "Asueto"}).status_code == 201
        emp = client.post("/api/admin/directory/employees", headers=h, json={"name": "Rosa Gil"}).json()
        r = client.put(f"/api/admin/directory/employees/{emp['id']}/schedule", headers=h, json={"group_id": group.json()["id"]})
        assert r.status_code == 200 and r.json()["schedule_since"]

        with SessionLocal() as db:
            set_tenant(db, tid)
            db.query(BioStarEmployee).filter(BioStarEmployee.biostar_user_id == emp["id"]).update({"schedule_since": MONDAY})
            user = AppUser(username=f"rosa{uuid4().hex[:6]}", full_name="Rosa Gil", password_hash="x", role=Role.EMPLOYEE,
                           biostar_user_id=emp["id"])
            db.add(user)
            db.flush()
            _punch(db, user, fence, MONDAY, "09:05", PunchType.ENTRY)
            _punch(db, user, fence, MONDAY, "18:00", PunchType.EXIT)
            _punch(db, user, fence, MONDAY + timedelta(days=1), "09:20", PunchType.ENTRY)
            _punch(db, user, fence, MONDAY + timedelta(days=1), "18:00", PunchType.EXIT)
            db.commit()

        def report():
            r = client.get(f"/api/admin/reports/attendance?date_from={MONDAY}&date_to={MONDAY + timedelta(days=6)}", headers=h)
            assert r.status_code == 200, r.text
            return r.json()

        data = report()
        by_day = {row["date"]: row for row in data["rows"]}
        assert sorted(by_day) == [str(MONDAY + timedelta(days=d)) for d in (0, 1, 3, 4)]  # Wednesday is a holiday
        assert by_day[str(MONDAY)]["late_minutes"] == 0 and by_day[str(MONDAY)]["scheduled"] == "09:00-18:00"
        assert by_day[str(MONDAY + timedelta(days=1))]["late_minutes"] == 20
        assert by_day[str(MONDAY + timedelta(days=3))]["absent"] is True
        assert data["totals"]["late_days"] == 1 and data["totals"]["absences"] == 2

        thursday = str(MONDAY + timedelta(days=3))
        leave = client.post("/api/admin/leaves", headers=h, json={"biostar_user_id": emp["id"], "kind": "vacaciones",
                                                                  "start": thursday, "end": thursday})
        assert leave.status_code == 201, leave.text
        assert client.post("/api/admin/leaves", headers=h, json={"biostar_user_id": emp["id"], "kind": "incapacidad",
                                                                 "start": str(MONDAY), "end": thursday}).status_code == 409
        data = report()
        thursday_row = next(row for row in data["rows"] if row["date"] == thursday)
        assert thursday_row["absent"] is False and thursday_row["leave"] == "Vacaciones"
        assert data["totals"]["absences"] == 1 and data["totals"]["leave_days"] == 1
        assert [x["kind"] for x in client.get(f"/api/admin/leaves?date_from={MONDAY}", headers=h).json()] == ["vacaciones"]
        assert client.delete(f"/api/admin/leaves/{leave.json()['id']}", headers=h).status_code == 200
        assert report()["totals"]["absences"] == 2

        own = {"tolerance": 0, "days": {str(d): ["09:30", "18:30"] for d in range(5)}}
        assert client.put(f"/api/admin/directory/employees/{emp['id']}/schedule", headers=h,
                          json={"group_id": group.json()["id"], "schedule": own}).status_code == 200
        assert report()["totals"]["late_days"] == 0  # the individual schedule wins over the group's

        csv = client.get(f"/api/admin/reports/attendance.csv?date_from={MONDAY}&date_to={MONDAY + timedelta(days=6)}", headers=h).text
        assert "Minutos de retardo" in csv and "Falta" in csv
        assert client.delete(f"/api/admin/groups/{group.json()['id']}", headers=h).status_code == 200
        assert client.get("/api/admin/groups", headers=h).json() == []


def test_overtime_split_double_then_triple_per_week():
    from app.schedules import extra_minutes, split_overtime
    assert extra_minutes(("09:00", "18:00"), worked=600, breaks=60) == 120
    assert extra_minutes(("22:00", "06:00"), worked=480, breaks=0) == 0  # night shift
    assert extra_minutes(None, worked=300, breaks=0) == 300  # day off: all of it is extra
    rows = [{"biostar_user_id": "A", "date": str(MONDAY + timedelta(days=d)), "overtime_paid_minutes": 300} for d in (0, 1, 7)]
    split_overtime(rows, 9)
    assert [(r["overtime_double_minutes"], r["overtime_triple_minutes"]) for r in rows] == [(300, 0), (240, 60), (300, 0)]


def test_only_authorized_overtime_is_paid_and_the_company_sets_double_hours():
    tid, admin, fence = _other_company()
    from app.main import app
    with TestClient(app) as client:
        h = _login(client, admin, PASSWORD)
        group = client.post("/api/admin/groups", headers=h, json={"name": "Planta", "schedule": WEEK}).json()
        emp = client.post("/api/admin/directory/employees", headers=h, json={"name": "Juan Paz"}).json()
        client.put(f"/api/admin/directory/employees/{emp['id']}/schedule", headers=h, json={"group_id": group["id"]})
        with SessionLocal() as db:
            set_tenant(db, tid)
            user = AppUser(username=f"juan{uuid4().hex[:6]}", full_name="Juan Paz", password_hash="x", role=Role.EMPLOYEE,
                           biostar_user_id=emp["id"])
            db.add(user)
            db.flush()
            _punch(db, user, fence, MONDAY, "09:00", PunchType.ENTRY)
            _punch(db, user, fence, MONDAY, "20:00", PunchType.EXIT)  # two hours past 18:00
            db.commit()
        auth = {"biostar_user_id": emp["id"], "day": str(MONDAY), "minutes": 60}
        assert client.post("/api/admin/overtime", headers=h, json=auth).status_code == 201
        assert client.post("/api/admin/overtime", headers=h, json=auth).status_code == 409

        def monday():
            r = client.get(f"/api/admin/reports/attendance?date_from={MONDAY}&date_to={MONDAY}", headers=h).json()
            return r["rows"][0], r["totals"]

        row, totals = monday()
        assert (row["overtime_minutes"], row["overtime_paid_minutes"], row["overtime_double_minutes"]) == (120, 60, 60)
        assert totals["overtime_unauthorized_hours"] == 1.0
        r = client.put("/api/admin/system/settings/rules", headers=h, json={"overtime_double_hours_week": 0})
        assert r.status_code == 200, r.text
        row, _ = monday()
        assert (row["overtime_double_minutes"], row["overtime_triple_minutes"]) == (0, 60)

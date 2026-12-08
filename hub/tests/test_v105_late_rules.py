"""1.0.0: late-arrival rules each company switches on, and penalties an administrator waives with a comment."""
from datetime import timedelta
from uuid import uuid4

from fastapi.testclient import TestClient

from app.db import SessionLocal
from app.models import AppUser, BioStarEmployee, PunchType, Role
from app.tenancy import set_tenant
from tests.test_v100_tenancy import PASSWORD, _login, _other_company
from tests.test_v103_schedules import MONDAY, WEEK, _punch

E, X, BS, BE = PunchType.ENTRY, PunchType.EXIT, PunchType.BREAK_START, PunchType.BREAK_END


def test_company_rules_and_waived_penalties():
    tid, admin, fence = _other_company()
    from app.main import app
    with TestClient(app) as client:
        h = _login(client, admin, PASSWORD)
        group = client.post("/api/admin/groups", headers=h, json={"name": "Oficina", "schedule": WEEK}).json()
        emp = client.post("/api/admin/directory/employees", headers=h, json={"name": "Iván Mora"}).json()
        client.put(f"/api/admin/directory/employees/{emp['id']}/schedule", headers=h, json={"group_id": group["id"]})
        with SessionLocal() as db:
            set_tenant(db, tid)
            db.query(BioStarEmployee).filter(BioStarEmployee.biostar_user_id == emp["id"]).update({"schedule_since": MONDAY})
            user = AppUser(username=f"i{uuid4().hex[:6]}", full_name="Iván Mora", password_hash="x", role=Role.EMPLOYEE,
                           biostar_user_id=emp["id"])
            db.add(user)
            db.flush()
            for offset, punches in enumerate([
                [("09:05", E), ("18:00", X)],                                   # on time
                [("09:45", E), ("18:00", X)],                                   # 45 min late: absence
                [("09:20", E), ("17:30", X)],                                   # late, leaves 30 min early
                [("09:15", E), ("13:00", BS), ("14:30", BE), ("18:00", X)],     # late, 90 min lunch
                [("09:12", E), ("18:00", X)],                                   # late
            ]):
                for hhmm, kind in punches:
                    _punch(db, user, fence, MONDAY + timedelta(days=offset), hhmm, kind)
            db.commit()

        assert client.put("/api/admin/attendance-rules", headers=h, json={"smtp_host": "x"}).status_code == 422
        assert client.put("/api/admin/attendance-rules", headers=h, json={"late_absence_minutes": 0}).status_code == 422
        rules = client.put("/api/admin/attendance-rules", headers=h, json={
            "late_absence_enabled": True, "late_absence_minutes": 30, "lates_to_absence_enabled": True,
            "lates_to_absence_count": 2, "early_leave_enabled": True, "lunch_enabled": True})
        assert rules.status_code == 200, rules.text
        assert rules.json()["lunch_minutes"] == 60 and client.get("/api/admin/attendance-rules", headers=h).json()["late_absence_enabled"]

        def report():
            r = client.get(f"/api/admin/reports/attendance?date_from={MONDAY}&date_to={MONDAY + timedelta(days=4)}", headers=h)
            assert r.status_code == 200, r.text
            return r.json(), {row["date"]: row for row in r.json()["rows"]}

        data, day = report()
        tue, wed, thu, fri = (day[str(MONDAY + timedelta(days=d))] for d in (1, 2, 3, 4))
        assert tue["absent"] and tue["late_absence"] and tue["late_minutes"] == 45
        assert wed["late_minutes"] == 20 and wed["early_minutes"] == 30 and not wed["lates_absence"]
        assert thu["late_minutes"] == 15 and thu["lunch_extra_minutes"] == 30 and thu["lates_absence"]  # 2nd late of the month
        assert not fri["lates_absence"] and data["totals"]["absences"] == 2

        waive = {"biostar_user_id": emp["id"], "day": thu["date"], "waived": True, "comment": "Cita médica con comprobante"}
        assert client.put("/api/admin/attendance-notes", headers=h, json={**waive, "comment": ""}).status_code == 422
        assert client.put("/api/admin/attendance-notes", headers=h, json=waive).status_code == 200
        data, day = report()
        thu, fri = day[thu["date"]], day[fri["date"]]
        assert thu["waived"] and thu["late_minutes"] == 0 and thu["lunch_extra_minutes"] == 0 and thu["comment"].startswith("Cita")
        assert fri["lates_absence"]  # the waived late arrival no longer counts toward the rule
        assert data["totals"]["waived_days"] == 1

        r = client.delete(f"/api/admin/attendance-notes?biostar_user_id={emp['id']}&day={thu['date']}", headers=h)
        assert r.status_code == 200 and report()[1][thu["date"]]["late_minutes"] == 15

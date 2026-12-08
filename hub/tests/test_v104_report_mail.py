"""1.0.0: attendance report in Excel with notes, e-mailed from the platform mailbox to whom each company chooses."""
import asyncio
import io
from datetime import date, timedelta
from uuid import uuid4

from fastapi.testclient import TestClient
from openpyxl import load_workbook

from app import report_mail
from app.config import settings
from app.db import SessionLocal
from app.models import AppUser, BioStarEmployee, PunchType, Role
from app.tenancy import set_tenant
from tests.test_v100_tenancy import PASSWORD, _login, _other_company
from tests.test_v103_schedules import MONDAY, WEEK, _punch


def test_due_periods():
    assert report_mail.due_period("weekly", date(2026, 12, 9)) == (date(2026, 11, 30), date(2026, 12, 6))
    assert report_mail.due_period("weekly", date(2026, 12, 7)) == (date(2026, 11, 30), date(2026, 12, 6))
    assert report_mail.due_period("biweekly", date(2026, 12, 16)) == (date(2026, 12, 1), date(2026, 12, 15))
    assert report_mail.due_period("biweekly", date(2026, 12, 15)) == (date(2026, 11, 16), date(2026, 11, 30))
    assert report_mail.due_period("monthly", date(2026, 3, 1)) == (date(2026, 2, 1), date(2026, 2, 28))
    assert report_mail.due_period("off", date(2026, 3, 1)) is None


def _company_with_late_employee(client, name):
    tid, admin, fence = _other_company()
    h = _login(client, admin, PASSWORD)
    group = client.post("/api/admin/groups", headers=h, json={"name": "Oficina", "schedule": WEEK}).json()
    emp = client.post("/api/admin/directory/employees", headers=h, json={"name": name}).json()
    client.put(f"/api/admin/directory/employees/{emp['id']}/schedule", headers=h, json={"group_id": group["id"]})
    with SessionLocal() as db:
        set_tenant(db, tid)
        db.query(BioStarEmployee).filter(BioStarEmployee.biostar_user_id == emp["id"]).update({"schedule_since": MONDAY})
        user = AppUser(username=f"e{uuid4().hex[:6]}", full_name=name, password_hash="x", role=Role.EMPLOYEE, biostar_user_id=emp["id"])
        db.add(user)
        db.flush()
        _punch(db, user, fence, MONDAY, "09:30", PunchType.ENTRY)
        _punch(db, user, fence, MONDAY, "18:00", PunchType.EXIT)
        db.commit()
    return h


def test_each_company_gets_only_its_own_report_with_notes(monkeypatch):
    sent = []

    async def fake_send(subject, body, to=None, attachment=None):
        sent.append((to, attachment))

    monkeypatch.setattr("app.notify.send_email", fake_send)
    from app.main import app
    with TestClient(app) as client:
        a = _company_with_late_employee(client, "Ana Ruiz")
        b = _company_with_late_employee(client, "=Beto Paz")

        assert client.put("/api/admin/reports/mail", headers=a, json={"to": ["no-es-correo"], "frequency": "weekly"}).status_code == 422
        assert client.put("/api/admin/reports/mail", headers=a, json={"to": [], "frequency": "weekly"}).status_code == 422
        r = client.put("/api/admin/reports/mail", headers=a, json={"to": ["RH@ana.mx", "jefe@ana.mx"], "frequency": "weekly"})
        assert r.status_code == 200, r.text
        assert r.json()["to"] == ["rh@ana.mx", "jefe@ana.mx"] and r.json()["last"]  # the week already past is not sent
        assert client.put("/api/admin/reports/mail", headers=b, json={"to": ["rh@beto.mx"], "frequency": "weekly"}).status_code == 200
        # The platform mailbox is not set yet: sending now says so.
        now = client.post("/api/admin/reports/mail/send", headers=a, json={"date_from": str(MONDAY), "date_to": str(MONDAY)})
        assert now.status_code == 409

        monkeypatch.setattr(settings, "smtp_host", "smtp.plataforma.mx")
        monkeypatch.setattr(settings, "smtp_from", "reportes@plataforma.mx")
        monkeypatch.setattr(report_mail, "today", lambda: MONDAY + timedelta(days=7))
        monkeypatch.setattr(report_mail, "_local_hour", lambda: 8)
        asyncio.run(report_mail.send_due())
        mine = {to: att for to, att in sent}
        assert set(mine) == {"rh@ana.mx, jefe@ana.mx", "rh@beto.mx"}

        book = load_workbook(io.BytesIO(mine["rh@ana.mx, jefe@ana.mx"][2]))
        assert book.sheetnames == ["Asistencia", "Resumen", "Notas"]
        rows = list(book["Asistencia"].iter_rows(min_row=2, values_only=True))
        assert {row[2] for row in rows} == {"Ana Ruiz"}  # never the other company's people
        monday = next(row for row in rows if row[0] == str(MONDAY))
        assert monday[8] == 30 and "Retardo de 30 min" in monday[15]
        assert any(row[9] == "Sí" and row[15].startswith("Falta") for row in rows)
        beto = load_workbook(io.BytesIO(mine["rh@beto.mx"][2]))["Asistencia"].cell(2, 3).value
        assert beto == "'=Beto Paz"  # stays text, never a formula

        sent.clear()
        asyncio.run(report_mail.send_due())
        assert sent == []  # a period is mailed once

        now = client.post("/api/admin/reports/mail/send", headers=a, json={"date_from": str(MONDAY), "date_to": str(MONDAY)})
        assert now.status_code == 200 and now.json()["sent_to"] == ["rh@ana.mx", "jefe@ana.mx"]
        xlsx = client.get(f"/api/admin/reports/attendance.xlsx?date_from={MONDAY}&date_to={MONDAY}", headers=a)
        assert xlsx.status_code == 200 and xlsx.content[:2] == b"PK"


def test_slow_work_never_runs_on_the_thread_that_answers_the_phones(monkeypatch):
    """At 7 a.m. the scheduled reports meet the shift change: building them must not stall the check-ins."""
    import inspect
    import threading
    from app import main, mobile_api
    assert not inspect.iscoroutinefunction(mobile_api.mobile_v1_punch)
    assert not inspect.iscoroutinefunction(main.mobile_punch)
    built_on = []
    real = report_mail.attendance_report

    def spy(*args, **kwargs):
        built_on.append(threading.current_thread())
        return real(*args, **kwargs)

    async def fake_send(*args, **kwargs):
        return None

    monkeypatch.setattr(report_mail, "attendance_report", spy)
    monkeypatch.setattr("app.notify.send_email", fake_send)

    async def send():
        loop_thread = threading.current_thread()
        with SessionLocal() as db:
            set_tenant(db, 1)
            await report_mail.send_report(db, MONDAY, MONDAY, ["rh@ejemplo.mx"])
        return loop_thread

    loop_thread = asyncio.run(send())
    assert built_on and built_on[0] is not loop_thread

"""1.0.0: the attendance report as an Excel workbook with notes (acotaciones), e-mailed to whom each company chooses.

The mailbox is the platform's (Sistema → Respaldos y alertas); every company only ever receives its own data,
because each send runs inside that company's tenant.
"""
from __future__ import annotations

import io
import logging
import re
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.config import current_tenant, settings
from app.db import SessionLocal, get_db
from app.models import AppUser, Role, Tenant
from app.permissions import require_perm, scope_mode
from app.reports import SOURCE_LABELS, attendance_report, csv_safe
from app.schedules import today
from app.services import audit
from app.tenancy import set_tenant, tenant_of

LOGGER = logging.getLogger("caneit.attendance.report_mail")
router = APIRouter(prefix="/api/admin/reports")
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
_EMAIL = re.compile(r"^[^@\s,;]+@[^@\s,;]+\.[^@\s,;]+$")
FREQUENCIES = {"off": "Sin envío automático", "weekly": "Cada semana (lunes a domingo)",
               "biweekly": "Cada quincena (1–15 y 16–fin de mes)", "monthly": "Cada mes"}
FILLS = {"absent": "F8D7DA", "late": "FFF3CD", "leave": "E2E3E5", "incomplete": "FFE5B4", "overtime": "D1E7DD"}


def hm(minutes: int) -> str:
    return f"{minutes // 60} h {minutes % 60:02d} min" if minutes >= 60 else f"{minutes} min"


def notes(row: dict) -> tuple[str, str | None]:
    """The plain-language note of a report row and the colour of its main case."""
    said, kind = [], None
    if row["late_absence"]:
        said.append(f"Falta por retardo mayor: llegó {hm(row['late_minutes'])} tarde, más de lo que permite la empresa.")
        kind = "absent"
    elif row["absent"]:
        said.append(f"Falta: no checó en un día laborable (horario {row['scheduled']}).")
        kind = "absent"
    if row["leave"]:
        said.append(f"Día justificado: {row['leave']}.")
        kind = kind or "leave"
    if row["late_minutes"] and not row["late_absence"]:
        said.append(f"Retardo de {hm(row['late_minutes'])} después de la hora de entrada (pasó la tolerancia).")
        kind = kind or "late"
    if row["lates_absence"]:
        said.append("Este retardo completa los retardos que la empresa cuenta como una falta.")
        kind = "absent"
    if row["early_minutes"]:
        said.append(f"Salida anticipada: {hm(row['early_minutes'])} antes de la hora de salida.")
        kind = kind or "late"
    if row["lunch_extra_minutes"]:
        said.append(f"Comida de {hm(row['break_minutes'])}: {hm(row['lunch_extra_minutes'])} más de lo permitido.")
        kind = kind or "late"
    if row["incomplete"]:
        said.append("Registro incompleto: falta la entrada o la salida.")
        kind = kind or "incomplete"
    if row["overtime_minutes"]:
        paid, extra = row["overtime_paid_minutes"], row["overtime_minutes"]
        text = f"Trabajó {hm(extra)} extra"
        if paid:
            text += f"; autorizadas {hm(paid)} ({hm(row['overtime_double_minutes'])} dobles, {hm(row['overtime_triple_minutes'])} triples)"
        if extra > paid:
            text += f"; {hm(extra - paid)} sin autorización, no se pagan"
        said.append(text + ".")
        kind = kind or "overtime"
    if row["to_review"]:
        said.append("Checadas muy próximas: revisar en el detalle.")
    if row["waived"]:
        said.append(f"Penalización quitada por un administrador: {row['comment']}")
        kind = "leave"
    elif row["comment"]:
        said.append(f"Comentario: {row['comment']}")
    return " ".join(said), kind


def rules_text() -> str:
    s, said = settings, []
    if s.late_absence_enabled:
        said.append(f"llegar más de {s.late_absence_minutes} min tarde es falta")
    if s.lates_to_absence_enabled:
        said.append(f"cada {s.lates_to_absence_count} retardos en el {'mes' if s.lates_to_absence_period == 'month' else 'quincena'} suman una falta")
    if s.early_leave_enabled:
        said.append(f"salir antes de la hora es incidencia (tolerancia {s.early_leave_tolerance} min)")
    if s.lunch_enabled:
        said.append(f"comida de {s.lunch_minutes} min con {s.lunch_tolerance} min de tolerancia")
    return ("; ".join(said) + ".").capitalize() if said else "Solo la tolerancia de entrada de cada horario."


def _sheet(wb: Workbook, title: str, header: list[str], rows: list[list], widths: list[int]):
    ws = wb.create_sheet(title)
    ws.append(header)
    for cell in ws[1]:
        cell.font = Font(bold=True)
    for values in rows:
        ws.append([csv_safe(v) for v in values])  # a name starting with "=" stays text, never a formula
    for i, width in enumerate(widths):
        ws.column_dimensions[chr(65 + i)].width = width
    ws.freeze_panes = "A2"
    return ws


def report_xlsx(report: dict, company: str) -> bytes:
    wb = Workbook()
    wb.remove(wb.active)
    detail = _sheet(wb, "Asistencia", ["Fecha", "ID", "Empleado", "Departamento", "Horario", "Entrada", "Salida", "Horas",
                                       "Retardo (min)", "Falta", "Vacaciones o permiso", "Extra trabajadas (min)",
                                       "Extra dobles (min)", "Extra triples (min)", "Fuentes", "Acotaciones"],
                    [[r["date"], r["biostar_user_id"], r["name"], r["department"] or "", r["scheduled"] or "", r["first_in"] or "",
                      r["last_out"] or "", r["worked_hours"], r["late_minutes"] or None, "Sí" if r["absent"] else "",
                      r["leave"] or "", r["overtime_minutes"] or None, r["overtime_double_minutes"] or None,
                      r["overtime_triple_minutes"] or None, " + ".join(SOURCE_LABELS[s] for s in r["sources"]), notes(r)[0]]
                     for r in report["rows"]],
                    [11, 12, 28, 18, 13, 9, 9, 8, 12, 7, 18, 14, 12, 12, 16, 70])
    for index, r in enumerate(report["rows"], start=2):
        kind = notes(r)[1]
        if kind:
            for cell in detail[index]:
                cell.fill = PatternFill("solid", fgColor=FILLS[kind])
        detail.cell(index, 16).alignment = Alignment(wrap_text=True, vertical="top")

    people: dict[str, dict] = {}
    for r in report["rows"]:
        p = people.setdefault(r["biostar_user_id"], {"name": r["name"], "department": r["department"] or "", "worked": 0,
                                                     "days": 0, "late": 0, "absent": 0, "leave": 0, "double": 0, "triple": 0,
                                                     "unauthorized": 0, "incomplete": 0})
        p["worked"] += r["worked_minutes"]
        p["days"] += 1 if r["events"] else 0
        p["late"] += 1 if r["late_minutes"] else 0
        p["absent"] += 1 if r["absent"] or r["lates_absence"] else 0
        p["leave"] += 1 if r["leave"] else 0
        p["incomplete"] += 1 if r["incomplete"] else 0
        p["double"] += r["overtime_double_minutes"]
        p["triple"] += r["overtime_triple_minutes"]
        p["unauthorized"] += r["overtime_minutes"] - r["overtime_paid_minutes"]
    _sheet(wb, "Resumen", ["ID", "Empleado", "Departamento", "Días con checada", "Horas trabajadas", "Retardos", "Faltas",
                           "Días justificados", "Días incompletos", "Extra dobles (h)", "Extra triples (h)", "Extra sin autorizar (h)"],
           [[uid, p["name"], p["department"], p["days"], round(p["worked"] / 60, 2), p["late"], p["absent"], p["leave"],
             p["incomplete"], round(p["double"] / 60, 2), round(p["triple"] / 60, 2), round(p["unauthorized"] / 60, 2)]
            for uid, p in sorted(people.items(), key=lambda item: item[1]["name"].lower())],
           [12, 28, 18, 10, 10, 9, 8, 10, 10, 10, 10, 12])

    t = report["totals"]
    legend = _sheet(wb, "Notas", ["Concepto", "Explicación"], [
        ["Empresa", company],
        ["Periodo", f"{report['date_from']} al {report['date_to']} (zona horaria {report['timezone']})"],
        ["Generado", datetime.now(ZoneInfo(report["timezone"])).strftime("%Y-%m-%d %H:%M")],
        ["Totales", f"{t['employees']} empleados, {t['worked_hours']} h trabajadas, {t['late_days']} retardos, "
                    f"{t['absences']} faltas, {t['leave_days']} días justificados, {t['overtime_paid_hours']} h extra a pagar "
                    f"({t['overtime_double_hours']} dobles, {t['overtime_triple_hours']} triples), "
                    f"{t['overtime_unauthorized_hours']} h extra sin autorizar."],
        ["Retardo", "Entrada después de la hora del horario más su tolerancia; los minutos se cuentan desde la hora de entrada."],
        ["Falta", "Día laborable de su horario sin ninguna checada, que no es festivo ni está justificado. El día en curso no cuenta."],
        ["Reglas de la empresa", rules_text()],
        ["Penalización quitada", "Un administrador quitó el retardo, la falta o la incidencia de ese día; su comentario explica por qué."],
        ["Vacaciones o permiso", "Días registrados en «Vacaciones y permisos»: justifican la ausencia."],
        ["Horas extra", "Tiempo trabajado más allá del turno; en descanso o festivo, todo lo trabajado. Solo se pagan los minutos "
                        "autorizados para esa persona y ese día."],
        ["Dobles y triples", f"Cada semana, las horas extra autorizadas se pagan dobles hasta {settings.overtime_double_hours_week} h "
                             "y triples después (lo fija cada empresa en Configuración > Reglas)."],
        ["Colores", "Rojo: falta · Amarillo: retardo, salida anticipada o comida larga · Gris: día justificado · Naranja: registro incompleto · Verde: horas extra."],
    ], [22, 110])
    for row in legend.iter_rows(min_row=2):
        row[1].alignment = Alignment(wrap_text=True, vertical="top")
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def recipients(raw: str) -> list[str]:
    return [a.strip() for a in raw.replace(";", ",").split(",") if a.strip()]


def due_period(frequency: str, day: date) -> tuple[date, date] | None:
    """The last period that ended before ``day``."""
    if frequency == "weekly":
        end = day - timedelta(days=day.weekday() + 1)
        return end - timedelta(days=6), end
    if frequency == "biweekly":
        if day.day > 15:
            return day.replace(day=1), day.replace(day=15)
        end = day.replace(day=1) - timedelta(days=1)
        return end.replace(day=16), end
    if frequency == "monthly":
        end = day.replace(day=1) - timedelta(days=1)
        return end.replace(day=1), end
    return None


def key(period: tuple[date, date]) -> str:
    return f"{period[0].isoformat()}..{period[1].isoformat()}"


async def send_report(db: Session, start: date, end: date, to: list[str]) -> None:
    from app.notify import send_email
    company = db.get(Tenant, tenant_of(db))
    name = company.name if company else "CANE-IT"
    # The whole company (recipients are chosen by its administrators). Built in a worker thread: a big report must not
    # stall the check-ins arriving at the same time (scheduled sends start at 7 a.m., the usual shift change).
    def build() -> tuple[dict, bytes]:
        report = attendance_report(db, start, end)
        return report, report_xlsx(report, name)

    report, xlsx = await run_in_threadpool(build)
    body = (f"Reporte de asistencia de {name}, del {start.isoformat()} al {end.isoformat()}.\n\n"
            f"Empleados: {report['totals']['employees']} · Retardos: {report['totals']['late_days']} · "
            f"Faltas: {report['totals']['absences']} · Horas extra a pagar: {report['totals']['overtime_paid_hours']}.\n\n"
            "El archivo de Excel trae el detalle por día con sus acotaciones, un resumen por empleado y la explicación de cada concepto.")
    await send_email(f"Reporte de asistencia · {name} · {start.isoformat()} al {end.isoformat()}", body, to=", ".join(to),
                     attachment=(f"asistencia_{start.isoformat()}_{end.isoformat()}.xlsx", XLSX, xlsx))


async def send_due() -> None:
    """Scheduled sends: every active company whose last finished period was not mailed yet (from 7 a.m. its time)."""
    from app import settings_store
    from app.notify import smtp_configured
    if not smtp_configured():
        return
    with SessionLocal() as db:
        companies = [tid for (tid,) in db.query(Tenant.id).filter(Tenant.active.is_(True))]
    for tid in companies:
        token = current_tenant.set(tid)
        try:
            period = due_period(settings.report_email_frequency, today())
            to = recipients(settings.report_email_to)
            if not period or not to or settings.report_email_last == key(period) or _local_hour() < 7:
                continue
            with SessionLocal() as db:
                set_tenant(db, tid)
                await send_report(db, *period, to)
                settings_store.save(db, {"report_email_last": key(period)}, actor_id=None, action="reports.mail.sent")
            LOGGER.info("Reporte %s enviado a la empresa %s.", key(period), tid)
        except Exception:
            LOGGER.exception("No se pudo enviar el reporte programado de la empresa %s.", tid)
        finally:
            current_tenant.reset(token)


def _local_hour() -> int:
    return datetime.now(ZoneInfo(settings.app_timezone)).hour


# ------------------------------------------------------------------ panel
class MailSettings(BaseModel):
    to: list[str] = Field(default_factory=list, max_length=20)
    frequency: str = Field(default="off", pattern="^(off|weekly|biweekly|monthly)$")


class SendNow(BaseModel):
    date_from: date
    date_to: date


def _whole_company(db: Session, staff: AppUser) -> None:
    if scope_mode(db, staff) != "all":
        raise HTTPException(403, "Solo quien ve a todo el personal puede enviar el reporte por correo.")


def _clean(to: list[str]) -> list[str]:
    clean = list(dict.fromkeys(a.strip().lower() for a in to if a.strip()))
    bad = [a for a in clean if not _EMAIL.match(a)]
    if bad:
        raise HTTPException(422, f"Revisa estos correos: {', '.join(bad)}.")
    return clean


@router.get("/mail")
def mail_settings(staff: AppUser = Depends(require_perm("reports.mail")), db: Session = Depends(get_db)):
    from app.notify import smtp_configured
    _whole_company(db, staff)
    users = db.query(AppUser).filter(AppUser.role.in_([Role.ADMIN, Role.SUPERVISOR]), AppUser.active.is_(True),
                                     AppUser.email.isnot(None)).order_by(AppUser.full_name).all()
    return {"to": recipients(settings.report_email_to), "frequency": settings.report_email_frequency,
            "frequencies": FREQUENCIES, "last": settings.report_email_last or None, "email_ready": smtp_configured(),
            "users": [{"name": u.full_name, "email": u.email, "admin": u.role == Role.ADMIN} for u in users if u.email]}


@router.put("/mail")
def save_mail_settings(payload: MailSettings, staff: AppUser = Depends(require_perm("reports.mail")),
                       db: Session = Depends(get_db)):
    from app import settings_store
    _whole_company(db, staff)
    to = _clean(payload.to)
    if payload.frequency != "off" and not to:
        raise HTTPException(422, "Elige al menos un destinatario.")
    values = {"report_email_to": ", ".join(to), "report_email_frequency": payload.frequency}
    period = due_period(payload.frequency, today())
    if period and payload.frequency != settings.report_email_frequency:
        values["report_email_last"] = key(period)  # the first automatic send is the next period, not one already past
    settings_store.save(db, values, actor_id=staff.id, action="reports.mail.updated")
    return mail_settings(staff, db)


@router.post("/mail/send")
async def send_now(payload: SendNow, staff: AppUser = Depends(require_perm("reports.mail")), db: Session = Depends(get_db)):
    from app.notify import smtp_configured
    _whole_company(db, staff)
    to = recipients(settings.report_email_to)
    if not to:
        raise HTTPException(422, "Primero elige a quién enviarlo.")
    if not smtp_configured():
        raise HTTPException(409, "El correo de la plataforma aún no está configurado. Pídelo al administrador de la plataforma.")
    try:
        await send_report(db, payload.date_from, payload.date_to, to)
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    except Exception as exc:
        LOGGER.warning("Envío del reporte fallido: %s", exc)
        raise HTTPException(502, "No se pudo enviar el correo. Revisa el correo de la plataforma.")
    audit(db, staff.id, "reports.mail.sent", "report", f"{payload.date_from}..{payload.date_to}", ", ".join(to)[:300])
    db.commit()
    return {"sent_to": to}

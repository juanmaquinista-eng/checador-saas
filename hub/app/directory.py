"""1.0.0 (SaaS): employees added in the panel, one by one or from a CSV file, without BioStar X.

They live in the same directory table as the BioStar X mirror (``source = "local"``), so mobile accounts, geofences,
supervisor scopes and reports treat both the same way.
"""
from __future__ import annotations

import csv
import io
import secrets

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import AppUser, BioStarEmployee
from app.biostar_sync import directory_entry
from app.permissions import require_perm
from app.scopes import ensure_in_scope
from app.services import audit

router = APIRouter(prefix="/api/admin/directory")
MAX_IMPORT_ROWS = 2000
# CSV headers in Spanish, as people write them in Excel; the first column set is the canonical one.
# 1.0.0: no phone number: nothing in the service uses it (data minimization). A «telefono» column is ignored.
COLUMNS = {"nombre": "name", "correo": "email",
           "departamento": "department", "puesto": "title"}
LABELS = {"name": "el nombre (mínimo 2 letras)", "email": "el correo", "department": "el departamento",
          "title": "el puesto"}


class EmployeeIn(BaseModel):
    name: str = Field(min_length=2, max_length=160)
    email: str | None = Field(default=None, max_length=180, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    department: str | None = Field(default=None, max_length=120)
    title: str | None = Field(default=None, max_length=120)
    disabled: bool = False


class ImportIn(BaseModel):
    csv: str = Field(min_length=1, max_length=2_000_000)


def _clean(payload: EmployeeIn) -> dict:
    values = payload.model_dump()
    for key in ("name", "email", "department", "title"):
        values[key] = (values[key] or "").strip() or None
    if values["email"]:
        values["email"] = values["email"].lower()
    return values


def _email_taken(db: Session, email: str | None, exclude: str | None = None) -> bool:
    if not email:
        return False
    query = db.query(BioStarEmployee.biostar_user_id).filter(func.lower(BioStarEmployee.email) == email)
    if exclude:
        query = query.filter(BioStarEmployee.biostar_user_id != exclude)
    return query.first() is not None


def _new_id() -> str:
    return "L-" + secrets.token_hex(5).upper()


def _view(row: BioStarEmployee) -> dict:
    return {"id": row.biostar_user_id, "source": row.source, "name": row.name, "email": row.email,
            "department": row.department, "title": row.title, "disabled": row.disabled}


@router.post("/employees", status_code=201)
def create_employee(payload: EmployeeIn, staff: AppUser = Depends(require_perm("employees.create")), db: Session = Depends(get_db)):
    values = _clean(payload)
    if _email_taken(db, values["email"]):
        raise HTTPException(409, "Ya hay un empleado con ese correo.")
    row = BioStarEmployee(biostar_user_id=_new_id(), source="local", expired=False, **values)
    db.add(row)
    audit(db, staff.id, "directory.employee_created", "employee", row.biostar_user_id, row.name)
    db.commit()
    return _view(row)


@router.put("/employees/{employee_id}")
def update_employee(employee_id: str, payload: EmployeeIn, staff: AppUser = Depends(require_perm("employees.edit")),
                    db: Session = Depends(get_db)):
    row = directory_entry(db, employee_id)
    if row is None:
        raise HTTPException(404, "Empleado no encontrado.")
    if row.source != "local":
        raise HTTPException(409, "Este empleado viene de BioStar X: cámbialo allá.")
    ensure_in_scope(db, staff, employee_id, manage=True)  # a supervisor only edits the people of their own area
    values = _clean(payload)
    if _email_taken(db, values["email"], exclude=employee_id):
        raise HTTPException(409, "Ya hay un empleado con ese correo.")
    for key, value in values.items():
        setattr(row, key, value)
    if row.disabled:
        from app.biostar_sync import revoke_inactive_mobile_access
        revoke_inactive_mobile_access(db, actor_id=staff.id)  # a deactivated employee's phone stops working
    audit(db, staff.id, "directory.employee_updated", "employee", employee_id, row.name)
    db.commit()
    return _view(row)


@router.post("/import")
def import_employees(payload: ImportIn, staff: AppUser = Depends(require_perm("employees.create")), db: Session = Depends(get_db)):
    """CSV with a header row: nombre (required), correo, departamento, puesto. Comma or semicolon."""
    text = payload.csv.lstrip("﻿")
    first = text.split("\n", 1)[0]
    reader = csv.DictReader(io.StringIO(text), delimiter=";" if first.count(";") > first.count(",") else ",")
    headers = {h: COLUMNS.get((h or "").strip().lower()) for h in reader.fieldnames or []}
    if "name" not in headers.values():
        raise HTTPException(422, "El archivo necesita una columna «nombre».")
    created, errors, seen = [], [], set()
    for line, raw in enumerate(reader, start=2):
        if line - 1 > MAX_IMPORT_ROWS:
            raise HTTPException(422, f"Máximo {MAX_IMPORT_ROWS} empleados por archivo.")
        data = {field: (raw.get(header) or "").strip() or None for header, field in headers.items() if field}
        if not any(data.values()):
            continue
        try:
            values = _clean(EmployeeIn(**data))
        except ValidationError as exc:
            errors.append({"line": line, "error": "Revisa " + ", ".join(sorted({LABELS.get(str(e["loc"][0]), str(e["loc"][0])) for e in exc.errors()})) + "."})
            continue
        if values["email"] and (values["email"] in seen or _email_taken(db, values["email"])):
            errors.append({"line": line, "error": f"El correo {values['email']} ya existe."})
            continue
        seen.add(values["email"])
        row = BioStarEmployee(biostar_user_id=_new_id(), source="local", expired=False, **values)
        db.add(row)
        created.append(row)
    if errors:
        db.rollback()  # all or nothing: the file is fixed and uploaded again
        return {"created": 0, "errors": errors}
    audit(db, staff.id, "directory.imported", "employee", None, f"{len(created)} empleados")
    db.commit()
    return {"created": len(created), "errors": []}

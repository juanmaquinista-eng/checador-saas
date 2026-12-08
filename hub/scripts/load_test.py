"""Load test: a shift change of N employees checking in from their phones at once.

Usage (against a server started with the same DATABASE_URL and PRIVACY_ACCEPTANCE_REQUIRED=false):

    python scripts/load_test.py --base-url http://127.0.0.1:8820 --database-url sqlite:///carga.db --employees 500

Phases
  1. seed       N employees from «BioStar X» with mobile access and one work site (directly in the database).
  2. login      every phone signs in (Argon2 verification; happens once every 30 days in real life).
  3. entrada    every employee sends «entrada» at the same moment (concurrency C).
  4. salida     every employee sends «salida» while 10 supervisors pull attendance reports.
     The first 50 also «double-tap»: the same punch twice at the same instant (same idempotency key).
  5. audit      the database must hold exactly one punch and one outbox row per accepted punch.

BioStar X is not reachable during the test (no server configured), so every punch stays in the durable
queue: this is also the «BioStar X caído» scenario. Prints a JSON summary; exit code 1 if anything was lost,
duplicated or failed.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import random
import statistics
import sys
import time
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def seed(database_url: str, employees: int, admin_password: str) -> None:
    os.environ["DATABASE_URL"] = database_url
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from app.db import Base
    from app.models import AppUser, BioStarEmployee, Geofence, MobileAccessPolicy, Role
    from app.security import hash_password
    engine = create_engine(database_url)
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    password_hash = hash_password("Ruta-Carga-2026!")  # one hash for everyone: seeding stays fast
    with Session() as db:
        if db.query(Geofence).filter(Geofence.name == "Planta carga").first():
            return
        fence = Geofence(name="Planta carga", latitude=28.6353, longitude=-106.0889, radius_m=400, active=True,
                         allowed_weekdays=[0, 1, 2, 3, 4, 5, 6], start_time=None, end_time=None, allowed_user_ids=[])
        db.add(fence)
        db.flush()
        for i in range(employees):
            uid = f"C{i:05d}"
            db.add(BioStarEmployee(biostar_user_id=uid, name=f"Empleado Carga {i:03d}", department=f"Línea {i % 10}",
                                   disabled=False, expired=False))
            user = AppUser(username=f"carga{i:03d}", full_name=f"Empleado Carga {i:03d}", password_hash=password_hash,
                           role=Role.EMPLOYEE, active=True, biostar_user_id=uid)
            db.add(user)
            db.flush()
            db.add(MobileAccessPolicy(app_user_id=user.id, enabled=True, allowed_geofence_ids=[fence.id],
                                      allowed_punch_types=["entry", "exit", "break_start", "break_end"]))
        if not db.query(AppUser).filter(AppUser.username == "jcarga").first():
            db.add(AppUser(username="jcarga", full_name="Jefa de carga", password_hash=hash_password(admin_password),
                           role=Role.ADMIN, active=True))
        db.commit()
    engine.dispose()


def pct(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    values = sorted(values)
    k = min(len(values) - 1, max(0, round(p / 100 * (len(values) - 1))))
    return round(values[k] * 1000, 1)


async def run(args) -> dict:
    import httpx
    limits = httpx.Limits(max_connections=args.concurrency + 20, max_keepalive_connections=args.concurrency + 20)
    sem = asyncio.Semaphore(args.concurrency)
    async with httpx.AsyncClient(base_url=args.base_url, timeout=120, limits=limits) as client:
        async def call(method, path, phase, results, **kw):
            async with sem:
                t = time.perf_counter()
                try:
                    r = await client.request(method, path, **kw)
                    results.setdefault(phase, []).append((time.perf_counter() - t, r.status_code, r))
                    return r
                except Exception as exc:  # noqa: BLE001
                    results.setdefault(phase, []).append((time.perf_counter() - t, 0, exc))
                    return None

        results: dict[str, list] = {}
        tokens: dict[int, str] = {}

        async def login(i):
            r = await call("POST", "/api/mobile/v1/auth/login", "login", results, json={
                "username": f"carga{i:03d}", "password": "Ruta-Carga-2026!", "device_id": f"tel-carga-{i}",
                "device_name": "Teléfono de prueba", "platform": "android"})
            if r is not None and r.status_code == 200:
                tokens[i] = r.json()["access_token"]

        t0 = time.perf_counter()
        await asyncio.gather(*(login(i) for i in range(args.employees)))
        phase_time = {"login": time.perf_counter() - t0}

        def punch_body(kind, key=None):
            return {"punch_type": kind, "latitude": 28.6353 + random.uniform(-0.0004, 0.0004),
                    "longitude": -106.0889 + random.uniform(-0.0004, 0.0004), "accuracy_m": random.uniform(6, 25),
                    "mock_location": False, "idempotency_key": key or uuid.uuid4().hex}

        async def punch(i, kind, phase, key=None):
            if i in tokens:
                await call("POST", "/api/mobile/v1/punches", phase, results, json=punch_body(kind, key),
                           headers={"Authorization": f"Bearer {tokens[i]}"})

        # The first 50 employees «double-tap»: the same punch (same idempotency key) twice at the same instant.
        doubles = {i: uuid.uuid4().hex for i in range(min(50, args.employees))}
        t0 = time.perf_counter()
        await asyncio.gather(*(punch(i, "entry", "entrada", doubles.get(i)) for i in range(args.employees)),
                             *(punch(i, "entry", "entrada", key) for i, key in doubles.items()))
        phase_time["entrada"] = time.perf_counter() - t0

        admin = await client.post("/api/auth/login", json={"username": "jcarga", "password": args.admin_password})
        admin_token = admin.json().get("access_token") if admin.status_code == 200 else None
        today = time.strftime("%Y-%m-%d")

        async def report():
            if admin_token:
                await call("GET", f"/api/admin/reports/attendance?date_from={today}&date_to={today}", "reportes", results,
                           headers={"Authorization": f"Bearer {admin_token}"})

        t0 = time.perf_counter()
        await asyncio.gather(*(punch(i, "exit", "salida") for i in range(args.employees)), *(report() for _ in range(10)))
        phase_time["salida+reportes"] = time.perf_counter() - t0


    summary = {"employees": args.employees, "concurrency": args.concurrency, "phases": {}}
    for phase, rows in results.items():
        times = [r[0] for r in rows]
        codes: dict[str, int] = {}
        for _, code, _r in rows:
            codes[str(code)] = codes.get(str(code), 0) + 1
        summary["phases"][phase] = {"requests": len(rows), "status": codes, "p50_ms": pct(times, 50), "p95_ms": pct(times, 95),
                                    "p99_ms": pct(times, 99), "max_ms": pct(times, 100),
                                    "seconds": round(phase_time.get(phase, phase_time.get("salida+reportes", 0)) if phase != "reportes" else 0, 2),
                                    "per_second": round(len(rows) / max(phase_time.get(phase, 1e-9), 1e-9), 1) if phase in phase_time else None}
        errors = [str(r[2])[:160] if r[1] == 0 else (r[2].text[:160] if r[1] >= 400 else None) for r in rows]
        errors = [e for e in errors if e]
        if errors:
            summary["phases"][phase]["sample_errors"] = sorted(set(errors))[:5]
    return summary


def audit(database_url: str) -> dict:
    from sqlalchemy import create_engine, text
    engine = create_engine(database_url)
    with engine.connect() as conn:
        punches = conn.execute(text("SELECT COUNT(*) FROM punches p JOIN app_users u ON u.id = p.employee_id WHERE u.username LIKE 'carga%'")).scalar()
        outbox = conn.execute(text("SELECT COUNT(*) FROM event_outbox o JOIN punches p ON p.id = o.punch_id "
                                   "JOIN app_users u ON u.id = p.employee_id WHERE u.username LIKE 'carga%'")).scalar()
        dup_keys = conn.execute(text("SELECT COUNT(*) FROM (SELECT idempotency_key FROM punches GROUP BY idempotency_key HAVING COUNT(*) > 1) d")).scalar()
        per_type = dict(conn.execute(text("SELECT p.punch_type, COUNT(*) FROM punches p JOIN app_users u ON u.id = p.employee_id "
                                          "WHERE u.username LIKE 'carga%' GROUP BY p.punch_type")).all())
    engine.dispose()
    return {"punches": punches, "outbox_rows": outbox, "duplicate_idempotency_keys": dup_keys,
            "by_type": {str(k).split(".")[-1].lower(): v for k, v in per_type.items()}}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default="http://127.0.0.1:8820")
    parser.add_argument("--database-url", required=True)
    parser.add_argument("--employees", type=int, default=500)
    parser.add_argument("--concurrency", type=int, default=100)
    parser.add_argument("--admin-password", default="Faro-Carga-Norte-2026!")
    parser.add_argument("--seed-only", action="store_true")
    parser.add_argument("--out")
    args = parser.parse_args()
    seed(args.database_url, args.employees, args.admin_password)
    if args.seed_only:
        return 0
    summary = asyncio.run(run(args))
    summary["database"] = args.database_url.split("://")[0]
    summary["audit"] = audit(args.database_url)
    n = args.employees
    by = summary["audit"]["by_type"]
    summary["checks"] = {
        "todos los teléfonos iniciaron sesión": summary["phases"]["login"]["status"].get("200", 0) == n,
        "todas las entradas aceptadas (incluido el doble toque)": summary["phases"]["entrada"]["status"].get("200", 0) == n + min(50, n),
        "todas las salidas aceptadas": summary["phases"]["salida"]["status"].get("200", 0) == n,
        "reportes sin error": summary["phases"].get("reportes", {}).get("status", {}).get("200", 0) == 10,
        "una sola checada por doble toque": by.get("entry", 0) == n,
        "salidas exactas": by.get("exit", 0) == n,
        "cada checada en la cola hacia BioStar X": summary["audit"]["outbox_rows"] == summary["audit"]["punches"],
        "sin claves duplicadas": summary["audit"]["duplicate_idempotency_keys"] == 0,
    }
    text = json.dumps(summary, ensure_ascii=False, indent=2)
    print(text)
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
    return 0 if all(summary["checks"].values()) else 1


if __name__ == "__main__":
    sys.exit(main())

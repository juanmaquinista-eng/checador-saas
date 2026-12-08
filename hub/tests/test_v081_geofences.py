"""0.8.1: geofence radius limited to 20-100 m; «Personal autorizado» is picked from the employee list."""
from uuid import uuid4

from fastapi.testclient import TestClient

from app.config import settings
from app.db import SessionLocal
from app.models import AppUser, Geofence, Role
from app.schemas import GEOFENCE_RADIUS_MAX_M, GEOFENCE_RADIUS_MIN_M
from app.security import hash_password


def _client():
    return TestClient(__import__("app.main", fromlist=["app"]).app)


def _headers(client):
    r = client.post("/api/auth/login", json={"username": settings.bootstrap_admin_username, "password": settings.bootstrap_admin_password})
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def _fence(**kw):
    body = {"name": f"Sitio {uuid4().hex[:6]}", "latitude": 28.6353, "longitude": -106.0889, "radius_m": 60}
    body.update(kw)
    return body


def test_radius_limits_are_20_to_100_m():
    assert (GEOFENCE_RADIUS_MIN_M, GEOFENCE_RADIUS_MAX_M) == (20, 100)
    with _client() as client:
        h = _headers(client)
        for radius in (20, 55, 100):
            r = client.post("/api/admin/geofences", headers=h, json=_fence(radius_m=radius))
            assert r.status_code == 201, r.text
            assert r.json()["radius_m"] == radius
        for radius in (19, 101, 5000, 0):
            r = client.post("/api/admin/geofences", headers=h, json=_fence(radius_m=radius))
            assert r.status_code == 422
            assert "entre 20 y 100 metros" in r.text
        fid = client.post("/api/admin/geofences", headers=h, json=_fence()).json()["id"]
        assert client.put(f"/api/admin/geofences/{fid}", headers=h, json=_fence(radius_m=250)).status_code == 422


def test_older_fences_with_larger_radius_still_listed_and_can_be_fixed():
    with SessionLocal() as db:
        fence = Geofence(name=f"Antigua {uuid4().hex[:6]}", latitude=1, longitude=1, radius_m=300, active=True,
                         allowed_user_ids=[], allowed_weekdays=[0, 1, 2, 3, 4, 5, 6])
        db.add(fence)
        db.commit()
        fid = fence.id
    with _client() as client:
        h = _headers(client)
        listed = {f["id"]: f for f in client.get("/api/admin/geofences", headers=h).json()}
        assert listed[fid]["radius_m"] == 300
        r = client.put(f"/api/admin/geofences/{fid}", headers=h, json=_fence(radius_m=100, latitude=1, longitude=1))
        assert r.status_code == 200 and r.json()["radius_m"] == 100


def test_several_authorized_employees_and_duplicates_removed():
    with SessionLocal() as db:
        people = []
        for i in range(3):
            u = AppUser(username=f"emp{uuid4().hex[:8]}", full_name=f"Empleado {i}", password_hash=hash_password("Clave-Larga-Segura-77"),
                        role=Role.EMPLOYEE, active=True)
            db.add(u)
            people.append(u)
        db.commit()
        ids = [u.id for u in people]
    with _client() as client:
        h = _headers(client)
        r = client.post("/api/admin/geofences", headers=h, json=_fence(allowed_user_ids=[ids[0], ids[2], ids[0]]))
        assert r.status_code == 201, r.text
        assert r.json()["allowed_user_ids"] == [ids[0], ids[2]]
        r = client.put(f"/api/admin/geofences/{r.json()['id']}", headers=h, json=_fence(allowed_user_ids=[]))
        assert r.json()["allowed_user_ids"] == []  # empty = every employee


def test_panel_uses_picker_and_range():
    from pathlib import Path
    js = Path("app/static/app.js").read_text(encoding="utf-8")
    assert "peoplePicker(" in js and "RADIUS_MIN=20, RADIUS_MAX=100" in js
    assert "IDs internos" not in js
    assert "5,000" not in js and "Math.min(5000" not in js

"""Geocodificación de bajo volumen compatible con la política pública de Nominatim.

No implementa autocompletado. Cada búsqueda es una acción explícita del administrador.
Se limita globalmente por proceso y persiste respuestas en SQLAlchemy para reducir tráfico.
"""
from __future__ import annotations

import hashlib
import json
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
from sqlalchemy.orm import Session

from app.config import settings
from app.models import GeocodeCache

_PROVIDER = "Nominatim / OpenStreetMap"
_request_lock = threading.Lock()
_last_request_at = 0.0


class GeocodingError(RuntimeError):
    pass


def _cache_key(kind: str, value: str) -> str:
    raw = f"nominatim|{kind}|{value.strip().casefold()}|{settings.gis_country_codes}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _get_cache(db: Session, key: str) -> dict[str, Any] | None:
    row = db.get(GeocodeCache, key)
    if not row:
        return None
    created = row.created_at
    if created.tzinfo is None:
        created = created.replace(tzinfo=timezone.utc)
    if datetime.now(timezone.utc) - created > timedelta(days=settings.gis_geocoding_cache_days):
        db.delete(row)
        db.commit()
        return None
    return row.payload


def _save_cache(db: Session, key: str, payload: dict[str, Any]) -> None:
    row = db.get(GeocodeCache, key)
    if row:
        row.payload = payload
        row.created_at = datetime.now(timezone.utc)
    else:
        db.add(GeocodeCache(cache_key=key, provider="nominatim", payload=payload, created_at=datetime.now(timezone.utc)))
    db.commit()


def _get_json(path: str, params: dict[str, Any]) -> Any:
    global _last_request_at
    if not settings.gis_geocoding_enabled:
        raise GeocodingError("La geocodificación está deshabilitada en la configuración.")
    # Nominatim público: máximo 1 petición por segundo. El bloqueo aplica al proceso completo.
    with _request_lock:
        elapsed = time.monotonic() - _last_request_at
        wait_for = max(0.0, settings.gis_request_interval_seconds - elapsed)
        if wait_for:
            time.sleep(wait_for)
        try:
            with httpx.Client(timeout=settings.gis_timeout_seconds, follow_redirects=True) as client:
                response = client.get(
                    f"{settings.gis_nominatim_url}{path}",
                    params=params,
                    headers={"User-Agent": settings.gis_geocoding_user_agent, "Accept": "application/json"},
                )
                _last_request_at = time.monotonic()
                response.raise_for_status()
                return response.json()
        except (httpx.HTTPError, ValueError) as exc:
            _last_request_at = time.monotonic()
            raise GeocodingError(f"El servicio de mapas no respondió correctamente: {type(exc).__name__}.") from exc


def _shape_result(item: dict[str, Any]) -> dict[str, Any]:
    try:
        lat = float(item["lat"])
        lon = float(item["lon"])
    except (KeyError, TypeError, ValueError) as exc:
        raise GeocodingError("El proveedor devolvió una coordenada no válida.") from exc
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise GeocodingError("El proveedor devolvió una coordenada fuera de rango.")
    return {
        "place_id": item.get("place_id"),
        "display_name": str(item.get("display_name", "Ubicación sin nombre"))[:500],
        "latitude": lat,
        "longitude": lon,
        "category": item.get("category") or item.get("class"),
        "type": item.get("type"),
        "address": item.get("address") or {},
        "osm_type": item.get("osm_type"),
        "osm_id": item.get("osm_id"),
    }


def search_places(db: Session, query: str, limit: int = 6) -> dict[str, Any]:
    if not settings.gis_geocoding_enabled:
        raise GeocodingError("La geocodificación está deshabilitada en la configuración.")
    clean_query = " ".join(query.split())
    if len(clean_query) < 3:
        raise GeocodingError("Escribe al menos 3 caracteres para buscar una dirección.")
    if len(clean_query) > 240:
        raise GeocodingError("La búsqueda no puede superar 240 caracteres.")
    key = _cache_key("search", clean_query)
    cached = _get_cache(db, key)
    if cached is not None:
        return {"provider": _PROVIDER, "cached": True, "results": cached.get("results", [])}
    params: dict[str, Any] = {
        "q": clean_query,
        "format": "jsonv2",
        "addressdetails": 1,
        "limit": max(1, min(int(limit), 8)),
        "accept-language": "es-MX,es,en",
    }
    if settings.gis_country_codes:
        params["countrycodes"] = settings.gis_country_codes
    raw = _get_json("/search", params)
    if not isinstance(raw, list):
        raise GeocodingError("El servicio de búsqueda devolvió un formato inesperado.")
    results = [_shape_result(item) for item in raw[:8] if isinstance(item, dict)]
    payload = {"results": results}
    _save_cache(db, key, payload)
    return {"provider": _PROVIDER, "cached": False, "results": results}


def reverse_place(db: Session, latitude: float, longitude: float) -> dict[str, Any]:
    if not settings.gis_geocoding_enabled:
        raise GeocodingError("La geocodificación está deshabilitada en la configuración.")
    if not (-90 <= latitude <= 90 and -180 <= longitude <= 180):
        raise GeocodingError("Las coordenadas están fuera de rango.")
    rounded = f"{latitude:.5f},{longitude:.5f}"
    key = _cache_key("reverse", rounded)
    cached = _get_cache(db, key)
    if cached is not None:
        return {"provider": _PROVIDER, "cached": True, "result": cached.get("result")}
    params = {
        "lat": f"{latitude:.7f}",
        "lon": f"{longitude:.7f}",
        "format": "jsonv2",
        "addressdetails": 1,
        "zoom": 18,
        "accept-language": "es-MX,es,en",
    }
    raw = _get_json("/reverse", params)
    if not isinstance(raw, dict) or "error" in raw:
        raise GeocodingError("No se encontró una dirección para este punto.")
    result = _shape_result(raw)
    payload = {"result": result}
    _save_cache(db, key, payload)
    return {"provider": _PROVIDER, "cached": False, "result": result}

from datetime import datetime, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.db import Base
from app.gis import GeocodingError, reverse_place, search_places


@pytest.fixture()
def db_session():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    session = Session()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


def test_search_normalizes_results_and_uses_persistent_cache(db_session, monkeypatch):
    calls = []

    def fake_get_json(path, params):
        calls.append((path, params))
        return [{
            "place_id": 123,
            "display_name": "Calle 1, Centro, Chihuahua, México",
            "lat": "28.6353",
            "lon": "-106.0889",
            "category": "highway",
            "type": "residential",
            "address": {"city": "Chihuahua"},
        }]

    monkeypatch.setattr("app.gis._get_json", fake_get_json)
    first = search_places(db_session, "  Calle 1, Centro, Chihuahua  ")
    second = search_places(db_session, "Calle 1, Centro, Chihuahua")

    assert first["cached"] is False
    assert second["cached"] is True
    assert len(calls) == 1
    assert first["results"][0]["latitude"] == pytest.approx(28.6353)
    assert first["results"][0]["longitude"] == pytest.approx(-106.0889)


def test_reverse_geocoding_validates_coordinates(db_session):
    with pytest.raises(GeocodingError, match="fuera de rango"):
        reverse_place(db_session, 91, -106.0)


def test_search_rejects_short_query(db_session):
    with pytest.raises(GeocodingError, match="al menos 3 caracteres"):
        search_places(db_session, "ab")


def test_reverse_geocoding_uses_cache(db_session, monkeypatch):
    calls = []

    def fake_get_json(path, params):
        calls.append((path, params))
        return {
            "place_id": 456,
            "display_name": "Centro, Chihuahua, México",
            "lat": "28.6353",
            "lon": "-106.0889",
            "class": "place",
            "type": "neighbourhood",
            "address": {"city": "Chihuahua"},
        }

    monkeypatch.setattr("app.gis._get_json", fake_get_json)
    first = reverse_place(db_session, 28.6353, -106.0889)
    second = reverse_place(db_session, 28.6353001, -106.0889001)

    assert first["cached"] is False
    assert second["cached"] is True
    assert len(calls) == 1
    assert "Chihuahua" in second["result"]["display_name"]

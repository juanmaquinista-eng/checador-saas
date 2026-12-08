from fastapi.testclient import TestClient

from app.config import settings
from app.main import app


def test_gis_config_and_geocoding_routes_are_authenticated(monkeypatch):
    with TestClient(app) as client:
        assert client.get('/api/gis/config').status_code == 401
        login = client.post('/api/auth/login', json={
            'username': settings.bootstrap_admin_username,
            'password': settings.bootstrap_admin_password,
        })
        assert login.status_code == 200
        headers = {'Authorization': f"Bearer {login.json()['access_token']}"}

        config = client.get('/api/gis/config', headers=headers)
        assert config.status_code == 200
        assert config.json()['tile_url'] == 'https://tile.openstreetmap.org/{z}/{x}/{y}.png'
        assert 'OpenStreetMap' in config.json()['attribution']

        monkeypatch.setattr('app.main.search_places', lambda db, q, limit: {
            'provider': 'Nominatim / OpenStreetMap', 'cached': True,
            'results': [{'display_name': q, 'latitude': 28.6353, 'longitude': -106.0889}],
        })
        response = client.get('/api/admin/gis/search?q=Chihuahua&limit=5', headers=headers)
        assert response.status_code == 200
        assert response.json()['results'][0]['latitude'] == 28.6353

        monkeypatch.setattr('app.main.reverse_place', lambda db, lat, lon: {
            'provider': 'Nominatim / OpenStreetMap', 'cached': False,
            'result': {'display_name': 'Centro, Chihuahua', 'latitude': lat, 'longitude': lon},
        })
        reverse = client.get('/api/admin/gis/reverse?lat=28.6353&lon=-106.0889', headers=headers)
        assert reverse.status_code == 200
        assert reverse.json()['result']['longitude'] == -106.0889

        activity = client.get('/api/admin/gis/activity?days=7&limit=10', headers=headers)
        assert activity.status_code == 200
        assert isinstance(activity.json(), list)

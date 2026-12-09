from fastapi.testclient import TestClient
from app.main import app
from app.config import settings
from uuid import uuid4
from app.db import SessionLocal
from app.models import BioStarEmployee


def test_end_to_end_mobile_punch_and_rejection(legal_ready):
    with TestClient(app) as client:
        admin_login = client.post('/api/auth/login', json={
            'username': settings.bootstrap_admin_username, 'password': settings.bootstrap_admin_password
        })
        assert admin_login.status_code == 200
        admin_headers = {'Authorization': f"Bearer {admin_login.json()['access_token']}"}

        pilot_username = f'pilot_{uuid4().hex[:10]}'
        pilot_bid = f'T{uuid4().hex[:10]}'
        new_bid = f'T{uuid4().hex[:10]}'

        # Los empleados ya no pueden crearse a mano: BioStar X es la única fuente.
        manual = client.post('/api/admin/users', headers=admin_headers, json={
            'username': pilot_username, 'full_name': 'Empleado Piloto',
            'password': 'Ruta-Sierra-2026!', 'role': 'employee', 'biostar_user_id': pilot_bid
        })
        assert manual.status_code == 409

        fence = client.post('/api/admin/geofences', headers=admin_headers, json={
            'name': 'Geocerca de pruebas', 'latitude': 28.6353, 'longitude': -106.0889,
            'radius_m': 100, 'allowed_weekdays': [0, 1, 2, 3, 4, 5, 6]
        })
        assert fence.status_code == 201

        # El empleado debe existir en el espejo sincronizado de BioStar X.
        with SessionLocal() as db:
            db.add(BioStarEmployee(
                biostar_user_id=pilot_bid, name='Empleado Piloto', disabled=False, expired=False,
                synced_at=__import__('datetime').datetime.now(__import__('datetime').timezone.utc),
            ))
            db.commit()

        created = client.post(f'/api/admin/biostar/employees/{pilot_bid}/mobile-account', headers=admin_headers, json={
            'username': pilot_username, 'password': 'Ruta-Sierra-2026!', 'enabled': False,
            'allowed_punch_types': ['entry', 'exit', 'break_start', 'break_end'],
            'allowed_geofence_ids': [], 'valid_from': None, 'valid_until': None,
        })
        assert created.status_code == 201, created.text
        duplicate = client.post(f'/api/admin/biostar/employees/{pilot_bid}/mobile-account', headers=admin_headers, json={
            'username': f'dup_{uuid4().hex[:8]}', 'password': 'Ruta-Sierra-2026!', 'enabled': False,
            'allowed_punch_types': ['entry'], 'allowed_geofence_ids': [], 'valid_from': None, 'valid_until': None,
        })
        assert duplicate.status_code == 409

        policy = client.put(f'/api/admin/biostar/employees/{pilot_bid}/mobile-access', headers=admin_headers, json={
            'enabled': True,
            'allowed_punch_types': ['entry', 'exit', 'break_start', 'break_end'],
            'allowed_geofence_ids': [fence.json()['id']],
            'valid_from': None,
            'valid_until': None,
        })
        assert policy.status_code == 200, policy.text

        employee_login = client.post('/api/auth/login', json={
            'username': pilot_username, 'password': 'Ruta-Sierra-2026!'
        })
        assert employee_login.status_code == 200
        employee_headers = {'Authorization': f"Bearer {employee_login.json()['access_token']}"}

        # Sin aceptar el aviso de privacidad no se puede checar.
        blocked = client.post('/api/mobile/punch', headers=employee_headers, json={
            'punch_type': 'entry', 'latitude': 28.6353, 'longitude': -106.0889, 'accuracy_m': 7,
            'device_id': 'test-browser', 'idempotency_key': f'pilot-test-key-{uuid4().hex[:20]}'})
        assert blocked.status_code == 403 and 'privacidad' in blocked.json()['detail']
        assert client.post('/api/privacy/accept', headers=employee_headers, json={'terms': True, 'privacy': False}).status_code == 422
        assert client.post('/api/privacy/accept', headers=employee_headers, json={'terms': True, 'privacy': True}).status_code == 200

        payload = {
            'punch_type': 'entry', 'latitude': 28.6353, 'longitude': -106.0889,
            'accuracy_m': 7, 'device_id': 'test-browser',
            'idempotency_key': f'pilot-test-key-{uuid4().hex[:20]}'
        }
        accepted = client.post('/api/mobile/punch', headers=employee_headers, json=payload)
        assert accepted.status_code == 200
        punch_id = accepted.json()['id']

        # A policy can restrict particular punch types independently of the geofence.
        entry_only = client.put(f'/api/admin/biostar/employees/{pilot_bid}/mobile-access', headers=admin_headers, json={
            'enabled': True, 'allowed_punch_types': ['entry'],
            'allowed_geofence_ids': [fence.json()['id']], 'valid_from': None, 'valid_until': None,
        })
        assert entry_only.status_code == 200
        denied_type = client.post('/api/mobile/punch', headers=employee_headers, json={
            **payload, 'punch_type': 'break_start', 'idempotency_key': f'pilot-test-key-{uuid4().hex[:20]}'
        })
        assert denied_type.status_code == 403

        restore_policy = client.put(f'/api/admin/biostar/employees/{pilot_bid}/mobile-access', headers=admin_headers, json={
            'enabled': True, 'allowed_punch_types': ['entry', 'exit', 'break_start', 'break_end'],
            'allowed_geofence_ids': [fence.json()['id']], 'valid_from': None, 'valid_until': None,
        })
        assert restore_policy.status_code == 200
        assert accepted.json()['distance_m'] == 0
        directory = client.get('/api/admin/biostar/employees', headers=admin_headers)
        assert directory.status_code == 200
        pilot_row = next(row for row in directory.json() if row['biostar_user_id'] == pilot_bid)
        assert pilot_row['mobile_access_status'] == 'authorized'

        # El panel GIS debe poder consultar la checada por sucursal y empleado.
        activity = client.get(
            f"/api/admin/gis/activity?geofence_id={fence.json()['id']}&employee_id={created.json()['id']}&days=7",
            headers=admin_headers,
        )
        assert activity.status_code == 200
        assert any(row['punch_type'] == 'entry' and row['employee_id'] == created.json()['id'] for row in activity.json())

        repeated = client.post('/api/mobile/punch', headers=employee_headers, json=payload)
        assert repeated.status_code == 200
        assert repeated.json()['id'] == punch_id

        uncertain_payload = {**payload, 'latitude': 28.6361, 'accuracy_m': 50, 'idempotency_key': f'pilot-test-key-{uuid4().hex[:20]}'}
        uncertain = client.post('/api/mobile/punch', headers=employee_headers, json=uncertain_payload)
        assert uncertain.status_code == 403

        outside_payload = {**payload, 'latitude': 28.65, 'idempotency_key': f'pilot-test-key-{uuid4().hex[:20]}'}
        rejected = client.post('/api/mobile/punch', headers=employee_headers, json=outside_payload)
        assert rejected.status_code == 403

        attempts = client.get('/api/admin/attempts', headers=admin_headers)
        assert attempts.status_code == 200
        assert len(attempts.json()) >= 1

        with SessionLocal() as db:
            source = db.get(BioStarEmployee, (1, pilot_bid))
            source.disabled = True
            db.commit()
        denied_disabled_source = client.post('/api/mobile/punch', headers=employee_headers, json={
            **payload, 'punch_type': 'exit', 'idempotency_key': f'pilot-test-key-{uuid4().hex[:20]}'
        })
        assert denied_disabled_source.status_code == 403
        directory_after_disable = client.get('/api/admin/biostar/employees', headers=admin_headers)
        disabled_row = next(row for row in directory_after_disable.json() if row['biostar_user_id'] == pilot_bid)
        assert disabled_row['mobile_access_status'] == 'source_disabled'

        # El provisionamiento desde el directorio crea credenciales CANE-IT independientes.
        with SessionLocal() as db:
            db.add(BioStarEmployee(
                biostar_user_id=new_bid, name='Empleado Nuevo BioStar', disabled=False, expired=False,
                synced_at=__import__('datetime').datetime.now(__import__('datetime').timezone.utc),
            ))
            db.commit()
        provisioned = client.post(f'/api/admin/biostar/employees/{new_bid}/mobile-account', headers=admin_headers, json={
            'username': f'nuevo_{uuid4().hex[:8]}',
            'password': 'Clave-Independiente-2026',
            'enabled': True,
            'allowed_punch_types': ['entry', 'exit'],
            'allowed_geofence_ids': [fence.json()['id']],
            'valid_from': None,
            'valid_until': None,
        })
        assert provisioned.status_code == 201, provisioned.text
        assert provisioned.json()['mobile_access_enabled'] is True
        new_employee_login = client.post('/api/auth/login', json={
            'username': provisioned.json()['username'],
            'password': 'Clave-Independiente-2026',
        })
        assert new_employee_login.status_code == 200

import json
from datetime import datetime, timezone, timedelta
from typing import Any
from urllib.parse import quote
import ssl
import httpx
from app.biostar_tls import describe_error, pinned_context
from app.config import settings

LOGIN_MESSAGES = {
    401: "BioStar X no aceptó el usuario o la contraseña de la cuenta de servicio (o la cuenta está bloqueada en BioStar X).",
    403: "BioStar X no permite iniciar sesión a esta cuenta. Revisa que sea un operador con acceso y no esté deshabilitado.",
    404: ("En esa dirección no está la API de BioStar X. Usa la del «Public Access Port (Unified Gateway)», "
          "por ejemplo https://127.0.0.1 si BioStar X está en este mismo equipo, sin agregar /api."),
    405: ("En esa dirección no está la API de BioStar X. Usa la del «Public Access Port (Unified Gateway)», "
          "por ejemplo https://127.0.0.1 si BioStar X está en este mismo equipo, sin agregar /api."),
}


class BioStarError(RuntimeError):
    """Permanent or protocol-level BioStar X error."""


class BioStarTransportError(BioStarError):
    """Transport failure classified for safe outbox handling.

    uncertain=True means the request may have reached BioStar X, so the caller
    must reconcile with /api/events/search and must not blindly resend it.
    """
    def __init__(self, message: str, *, retryable: bool, uncertain: bool):
        super().__init__(message)
        self.retryable = retryable
        self.uncertain = uncertain


class BioStarClient:
    """Minimal, isolated BioStar X connector. It never disables TLS verification by default."""
    def __init__(self, config: dict | None = None):
        # Optional overrides are used by the admin's "Test connection" form.
        # They are never persisted by this client; saving is a separate action.
        config = config or {}
        self.base_url = str(config.get("base_url", settings.biostar_base_url) or "").rstrip("/")
        self.username = str(config.get("username", settings.biostar_username) or "")
        self.password = str(config.get("password", settings.biostar_password) or "")
        self.timeout = float(config.get("timeout_seconds", settings.biostar_timeout_seconds))
        self.verify_tls = bool(config.get("verify_tls", settings.biostar_verify_tls))
        self.cert_pem = str(config.get("tls_cert_pem", settings.biostar_tls_cert_pem) or "")
        self._session_id: str | None = None
        self._client: httpx.AsyncClient | None = None

    @property
    def configured(self) -> bool:
        return bool(self.base_url and self.username and self.password)

    async def __aenter__(self):
        verify: bool | ssl.SSLContext = self.verify_tls
        if self.verify_tls and self.cert_pem:
            verify = pinned_context(self.cert_pem)
        self._client = httpx.AsyncClient(timeout=self.timeout, verify=verify, follow_redirects=False)
        return self

    async def __aexit__(self, exc_type, exc, tb):
        if self._client:
            await self._client.aclose()

    def _url(self, path: str) -> str:
        return f"{self.base_url}/api/{path.lstrip('/')}"

    async def login(self, force: bool = False) -> str:
        if not self.configured:
            raise BioStarError("Falta configurar BIOSTAR_BASE_URL, BIOSTAR_USERNAME o BIOSTAR_PASSWORD.")
        if self._session_id and not force:
            return self._session_id
        assert self._client is not None
        try:
            response = await self._client.post(
                self._url("login"),
                json={"User": {"login_id": self.username, "password": self.password}},
                headers={"Accept": "application/json", "Content-Type": "application/json"},
            )
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout) as exc:
            # Login happens before the event-import POST, so a connection failure
            # here is safe to retry: no attendance event has been submitted yet.
            raise BioStarTransportError(describe_error(exc, self.base_url, self.timeout), retryable=True, uncertain=False) from exc
        except httpx.HTTPError as exc:
            raise BioStarTransportError(
                f"Error de transporte durante el inicio de sesión con BioStar X: {type(exc).__name__}.",
                retryable=True, uncertain=False,
            ) from exc
        if response.status_code != 200:
            message = LOGIN_MESSAGES.get(response.status_code, f"BioStar X rechazó el inicio de sesión (HTTP {response.status_code}).")
            if response.status_code == 429 or response.status_code >= 500:
                raise BioStarTransportError(message, retryable=True, uncertain=False)
            raise BioStarError(message)
        self._session_id = response.headers.get("bs-session-id")
        if not self._session_id:
            raise BioStarError("BioStar X no devolvió el encabezado bs-session-id.")
        return self._session_id

    async def request(self, method: str, path: str, **kwargs) -> Any:
        assert self._client is not None
        session = await self.login()
        headers = dict(kwargs.pop("headers", {}) or {})
        headers["bs-session-id"] = session
        headers.setdefault("Accept", "application/json")
        try:
            response = await self._client.request(method, self._url(path), headers=headers, **kwargs)
            if response.status_code == 401:
                headers["bs-session-id"] = await self.login(force=True)
                response = await self._client.request(method, self._url(path), headers=headers, **kwargs)
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout) as exc:
            raise BioStarTransportError(describe_error(exc, self.base_url, self.timeout), retryable=True, uncertain=False) from exc
        except httpx.HTTPError as exc:
            # Read/write/protocol errors can happen after the server has received
            # the POST. Treat the result as ambiguous, never as a safe resend.
            raise BioStarTransportError(
                f"Resultado de comunicación indeterminado con BioStar X: {type(exc).__name__}.",
                retryable=False, uncertain=True,
            ) from exc
        if response.status_code < 200 or response.status_code >= 300:
            detail = ""
            try:
                body = response.json()
                detail = str(body.get("Response", {}).get("message", ""))[:240]
            except Exception:
                detail = response.text[:240]
            message = f"BioStar X respondió HTTP {response.status_code}. {detail}".strip()
            if response.status_code == 403:
                message = ("La cuenta de BioStar X inició sesión, pero no tiene permiso para esta consulta. "
                           f"Dale permiso de consulta de usuarios y eventos en BioStar X. {detail}").strip()
            if response.status_code == 429:
                raise BioStarTransportError(message, retryable=True, uncertain=False)
            if response.status_code >= 500:
                raise BioStarTransportError(message, retryable=False, uncertain=True)
            raise BioStarError(message)
        if not response.content:
            return {}
        try:
            data = response.json()
        except ValueError as exc:
            raise BioStarError("BioStar X devolvió una respuesta que no es JSON válido.") from exc
        api_response = data.get("Response") if isinstance(data, dict) else None
        if isinstance(api_response, dict) and str(api_response.get("code", "0")) not in ("0", "200", ""):
            raise BioStarError(f"BioStar X indicó un error: {str(api_response.get('message', 'Error'))[:240]}")
        return data

    async def test_connection(self, user_group_id: str | None = None) -> dict:
        await self.login(force=True)
        # Validate the actual directory-read permission as well as login.
        rows = await self.list_users(user_group_id=user_group_id or settings.biostar_user_group_id, limit=1)
        if rows:
            message = "Autenticación y consulta de usuarios correctas en BioStar X."
        else:
            message = (
                "Autenticación correcta y consulta ejecutada, pero el grupo configurado no devolvió empleados. "
                "Verifica BIOSTAR_USER_GROUP_ID y los permisos de lectura."
            )
        return {"connected": True, "directory_readable": True, "sample_count": len(rows), "message": message}


    async def list_users(self, *, user_group_id: str = "1", search_text: str | None = None, limit: int = 0) -> list[dict]:
        """List users from BioStar X using the documented v2 search endpoint.

        Suprema's Postman collection documents POST /api/v2/users/search with
        limit, search_text, user_group_id and order_by. A limit of 0 requests
        all matching records. The adapter accepts the documented UserCollection
        envelope and a few equivalent wrappers for firmware/build variation.
        """
        body = {
            "limit": int(limit),
            "search_text": search_text or None,
            # Suprema's current Postman collection sends this value as a string ("1").
            "user_group_id": str(user_group_id),
            "order_by": "user_id:false",
        }
        data = await self.request("POST", "v2/users/search", json=body)
        if not isinstance(data, dict):
            raise BioStarError("BioStar X devolvió una estructura inesperada al consultar empleados.")

        candidates = [data.get("UserCollection"), data.get("UserList"), data.get("users"), data.get("user_collection"), data]
        for candidate in candidates:
            if isinstance(candidate, dict):
                rows = candidate.get("rows")
                if isinstance(rows, list):
                    return [row for row in rows if isinstance(row, dict)]
                if rows == []:
                    return []
                if rows in (None, "") and candidate is not data:
                    total = candidate.get("total")
                    if total in (0, "0"):
                        return []
            elif isinstance(candidate, list):
                return [row for row in candidate if isinstance(row, dict)]
        raise BioStarError("La respuesta de búsqueda de BioStar X no contiene UserCollection.rows. Revisa la versión de BioStar X y la respuesta del endpoint.")

    async def get_user(self, user_id: str) -> dict:
        """Retrieve one BioStar X user by its source user_id."""
        data = await self.request("GET", f"users/{quote(str(user_id), safe='')}")
        if not isinstance(data, dict):
            raise BioStarError("BioStar X devolvió una ficha de empleado no válida.")
        for key in ("User", "user", "UserInfo"):
            if isinstance(data.get(key), dict):
                return data[key]
        return data

    async def create_virtual_device(self, device_id: int, name: str, group_id: int, description: str = "Middleware de asistencia móvil") -> dict:
        if not 100001 <= device_id <= 999999:
            raise BioStarError("El ID del dispositivo virtual debe estar entre 100001 y 999999.")
        return await self.request(
            "POST", "v2/virtual_devices",
            json={"VirtualDevice": {"id": str(device_id), "name": name, "description": description, "device_group_id": {"id": group_id}}},
        )

    async def import_punches(self, *, device_id: int, punches: list[dict[str, Any]]) -> dict:
        """Import multiple accepted attendance events in one virtual-device call."""
        if not 100000 <= device_id <= 999999:
            raise BioStarError("Configura un ID válido de dispositivo virtual (100000–999999).")
        if not punches:
            raise BioStarError("No hay eventos para importar.")
        events = []
        for punch in punches:
            recorded_at = punch["recorded_at"]
            if recorded_at.tzinfo is None:
                recorded_at = recorded_at.replace(tzinfo=timezone.utc)
            timestamp = recorded_at.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            event = {
                "dev_id": device_id,
                "evt": 4088,  # BioStar X virtual-device API supports 4088 / 6400 only.
                "datetime": timestamp,
                "user_id": str(punch["biostar_user_id"]),
            }
            if punch.get("tna_key") not in (None, ""):
                event["tna_key"] = str(punch["tna_key"])
            events.append(event)
        return await self.request("POST", "events/import", json={
            "packet_device_id": device_id,
            "is_virtual_device": "true",
            "events": events,
        })

    async def import_punch(self, *, device_id: int, biostar_user_id: str, recorded_at: datetime, tna_key: str | None = None) -> dict:
        """Backward-compatible one-event wrapper."""
        return await self.import_punches(device_id=device_id, punches=[{
            "biostar_user_id": biostar_user_id, "recorded_at": recorded_at, "tna_key": tna_key,
        }])

    async def search_imported_event(self, *, device_id: int, biostar_user_id: str, recorded_at: datetime, window_seconds: int = 3) -> list[dict]:
        """Read back a virtual-device event using the documented Search Events API.

        Search is free of the Event Log API insertion license. The server-side
        query is narrowed by UTC range, device and user; callers still treat an
        empty result as unverified rather than proof that a POST was not stored.
        """
        if recorded_at.tzinfo is None:
            recorded_at = recorded_at.replace(tzinfo=timezone.utc)
        stamp = recorded_at.astimezone(timezone.utc)
        start = (stamp - timedelta(seconds=window_seconds)).strftime("%Y-%m-%dT%H:%M:%S.000Z")
        end = (stamp + timedelta(seconds=window_seconds)).strftime("%Y-%m-%dT%H:%M:%S.999Z")
        payload = {"Query": {
            "limit": 50,
            "conditions": [
                {"column": "datetime", "operator": 3, "values": [start, end]},
                {"column": "device_id", "operator": 0, "values": [str(device_id)]},
                {"column": "user_id.user_id", "operator": 0, "values": [str(biostar_user_id)]},
            ],
            "orders": [{"column": "datetime", "descending": False}],
        }}
        data = await self.request("POST", "events/search", json=payload)
        return event_rows(data)

    async def search_events(self, *, start: datetime, end: datetime, limit: int = 500) -> list[dict]:
        """Read BioStar X events from every device in a UTC range, oldest first."""
        fmt = lambda value: value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
        payload = {"Query": {
            "limit": int(limit),
            "conditions": [{"column": "datetime", "operator": 3, "values": [fmt(start), fmt(end)]}],
            "orders": [{"column": "datetime", "descending": False}],
        }}
        data = await self.request("POST", "events/search", json=payload)
        return event_rows(data)


def event_rows(data: Any) -> list[dict]:
    if not isinstance(data, dict):
        raise BioStarError("La búsqueda de eventos devolvió una estructura inesperada.")
    for key in ("EventCollection", "EventLogCollection", "EventList", "events", "EventSearchResult"):
        candidate = data.get(key)
        if isinstance(candidate, dict) and isinstance(candidate.get("rows"), list):
            return [row for row in candidate["rows"] if isinstance(row, dict)]
        if isinstance(candidate, dict) and candidate.get("rows") in (None, "") and str(candidate.get("total", "")) == "0":
            return []
        if isinstance(candidate, list):
            return [row for row in candidate if isinstance(row, dict)]
    if isinstance(data.get("rows"), list):
        return [row for row in data["rows"] if isinstance(row, dict)]
    # Do not interpret an unknown envelope as an empty result: doing so
    # could cause an unsafe duplicate resend.
    raise BioStarError("No se reconoció EventCollection.rows en la respuesta de /api/events/search.")


def get_tna_key(punch_type: str) -> str | None:
    try:
        mapping = json.loads(settings.biostar_tna_keys_json or "{}")
        value = mapping.get(punch_type)
        return str(value) if value not in (None, "") else None
    except (ValueError, AttributeError):
        return None

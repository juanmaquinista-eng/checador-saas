from contextvars import ContextVar
from functools import lru_cache
import base64
import binascii
import os
import secrets
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
PROJECT_ENV_FILE = PROJECT_ROOT / ".env"
# Installed mode (Windows installer): program files are read-only and every piece of
# state lives in CANEIT_DATA_DIR (C:\ProgramData\CANE-IT\AttendanceHub). Development
# and Docker keep the old behaviour: state next to the code.
INSTALLED = bool(os.environ.get("CANEIT_DATA_DIR"))
DATA_DIR = Path(os.environ["CANEIT_DATA_DIR"]) if INSTALLED else PROJECT_ROOT
INSTALL_DIR = Path(os.environ.get("CANEIT_INSTALL_DIR") or PROJECT_ROOT)
DATA_ENV_FILE = DATA_DIR / "config" / "caneit.env"


def read_text_tolerant(path: Path, repair: bool = True) -> str:
    """Read a small text file written by Windows tools (UTF-8, UTF-8 with BOM or ANSI/cp1252).

    Installers up to 0.6.7 wrote caneit.env in ANSI, so «demás» became byte 0xE1 and
    a strict UTF-8 read stopped the service. A file in ANSI is rewritten as UTF-8.
    """
    raw = path.read_bytes()
    if raw.startswith(b"\xef\xbb\xbf"):
        raw = raw[3:]
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        text = raw.decode("cp1252", errors="replace")
        if repair:
            try:
                path.write_text(text, encoding="utf-8")
            except OSError:
                pass  # not writable for this user: the service (SYSTEM) repairs it
        return text


def _load_data_env_file() -> None:
    """Values from the data folder's caneit.env; real environment variables still win."""
    import io
    from dotenv import dotenv_values
    try:
        text = read_text_tolerant(DATA_ENV_FILE)
    except OSError:
        return
    for key, value in dotenv_values(stream=io.StringIO(text)).items():
        if key and value is not None:
            os.environ.setdefault(key.upper(), value)


_load_data_env_file()
from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


def data_path(value: str | Path) -> Path:
    """Resolve a configured path: absolute stays, relative goes under the data folder."""
    path = Path(value)
    return path if path.is_absolute() else DATA_DIR / path


def _default_secret_key() -> str:
    """In installed mode the JWT key is generated once and kept in the data folder."""
    if not INSTALLED:
        return ""
    path = DATA_DIR / "security" / "secret.key"
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        value = secrets.token_urlsafe(48)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(value, encoding="utf-8")
        except OSError:
            pass  # a tool running without administrator rights: it never signs sessions
        return value


def _default_database_url() -> str:
    if INSTALLED:
        return f"sqlite:///{(DATA_DIR / 'attendance.db').as_posix()}"
    return "sqlite:///./attendance.db"


# 1.0.0 (SaaS): the company of the current request and each company's own values for the per-company fields
# (see settings_store.TENANT_FIELDS). Only the shared ``settings`` object reads them; other instances never do.
current_tenant: ContextVar[int | None] = ContextVar("current_tenant", default=None)
TENANT_OVERRIDES: dict[int, dict] = {}
_SHARED: list = []


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=str(PROJECT_ENV_FILE), env_file_encoding="utf-8-sig", extra="ignore")

    app_name: str = "CANE-IT | Control de Asistencia"
    app_env: str = "development"
    app_timezone: str = "America/Chihuahua"
    secret_key: str = Field(default_factory=_default_secret_key)
    access_token_minutes: int = 30
    # Seguridad de cuentas del panel (0.7.0)
    require_admin_2fa: bool = True
    login_max_attempts: int = 5
    login_lock_minutes: int = 15
    password_reset_minutes: int = 30
    panel_public_url: str = ""
    database_url: str = Field(default_factory=_default_database_url)

    # Servidor web integrado (0.6.0): HTTPS para la red local y HTTP solo en loopback
    # para cloudflared y el icono de la bandeja.
    https_port: int = 8443
    local_http_port: int = 8780
    tls_cert_file: str = ""
    tls_key_file: str = ""

    # Correo para alertas (0.6.0)
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_username: str = ""
    smtp_password: str = ""
    smtp_starttls: bool = True
    smtp_from: str = ""
    alert_email_to: str = ""
    bootstrap_admin_username: str = "admin"
    bootstrap_admin_full_name: str = "Administrador del sistema"
    bootstrap_admin_full_name_b64: str = ""
    bootstrap_admin_password: str = ""
    # Installer stores the initial password as Base64 to avoid dotenv parsing
    # special characters. This is encoding, not encryption; .env ACLs protect it.
    bootstrap_admin_password_b64: str = ""
    max_gps_accuracy_m: float = 50.0
    duplicate_window_seconds: int = 60

    # GIS / OpenStreetMap. Búsquedas deliberadas, no autocompletado.
    gis_tile_url: str = "https://tile.openstreetmap.org/{z}/{x}/{y}.png"
    gis_geocoding_enabled: bool = True
    gis_online_maps: bool = True  # 0.8.0: off = maps without background images (nothing is requested from OpenStreetMap)
    gis_nominatim_url: str = "https://nominatim.openstreetmap.org"
    gis_geocoding_user_agent: str = "CANE-IT-Attendance-Hub/0.9.3 (contact: cano@cane-it.com)"
    gis_country_codes: str = "mx"
    gis_geocoding_cache_days: int = 30
    gis_request_interval_seconds: float = 1.1
    gis_timeout_seconds: float = 12.0

    biostar_base_url: str = ""
    biostar_username: str = ""
    biostar_password: str = ""
    # Optional Base64 representation used by the GUI writer to avoid dotenv
    # interpolation of special password sequences such as ${VARIABLE}.
    biostar_password_b64: str = ""
    biostar_verify_tls: bool = True
    # 0.8.0: exact certificate trusted by an administrator (BioStar X ships a self-signed one).
    biostar_tls_cert_pem: str = ""
    biostar_timeout_seconds: float = 12.0
    biostar_sync_enabled: bool = False
    biostar_user_sync_enabled: bool = True
    biostar_user_sync_interval_minutes: int = 15
    biostar_user_group_id: str = "1"
    biostar_virtual_device_id: int | None = None
    biostar_device_group_id: int | None = None
    biostar_tna_keys_json: str = "{}"
    # Durable event outbox. The worker only starts when BIOSTAR_SYNC_ENABLED is true.
    biostar_outbox_interval_seconds: int = 8
    biostar_outbox_batch_size: int = 20
    biostar_outbox_max_attempts: int = 8
    biostar_outbox_retry_base_seconds: int = 15
    biostar_outbox_retry_max_seconds: int = 900
    biostar_outbox_verify_delay_seconds: int = 8
    biostar_outbox_verification_window_seconds: int = 3

    # Licencias: la URL de validación y los asientos vienen firmados en la licencia.

    # Lectura de eventos de BioStar X para reportes (checadores físicos + móviles).
    biostar_event_sync_enabled: bool = True
    biostar_event_sync_interval_minutes: int = 5
    biostar_event_initial_days: int = 31
    biostar_event_page_size: int = 500
    # Códigos de evento que cuentan como checada (autenticación exitosa). Rangos "a-b" separados por coma.
    biostar_attendance_event_codes: str = "4096-4111,4864-4879,4088"

    # Respaldos (0.5.0). Carpeta relativa a la raíz del proyecto si no es absoluta.
    backup_enabled: bool = True
    backup_dir: str = "backups"
    backup_hour: int = 2
    backup_retention_days: int = 14
    pg_dump_path: str = ""
    # 0.8.0 · respaldo completo cifrado (base + llaves + certificado + configuración) y copia fuera del servidor
    backup_password: str = ""
    backup_copy_dir: str = ""

    # Bitácoras y alertas (0.5.0)
    log_dir: str = "logs"
    log_max_mb: int = 10
    log_backup_count: int = 10
    alert_webhook_url: str = ""
    alert_outbox_backlog: int = 50
    alert_backup_max_age_hours: int = 30

    # Privacidad (0.5.0)
    location_retention_days: int = 365
    rejected_attempt_retention_days: int = 180
    privacy_acceptance_required: bool = True
    # 1.0.0: who is responsible for the employees' data in each company's notice (never inherited from the platform)
    company_legal_name: str = Field(default="", max_length=200)
    company_address: str = Field(default="", max_length=300)
    company_privacy_contact: str = Field(default="", max_length=200)
    # 1.0.0: the platform's own legal identity, used in the terms, privacy, cookie and refund documents
    platform_legal_name: str = Field(default="", max_length=200)
    platform_address: str = Field(default="", max_length=300)
    platform_contact_email: str = Field(default="", max_length=200)
    platform_hosting: str = Field(default="", max_length=200)
    # panel users of client companies accept the terms and the platform's privacy notice before using the panel
    legal_acceptance_required: bool = True

    # Reglas de checada (0.5.0)
    punch_sequence_enforced: bool = True
    shift_max_hours: int = 16
    # 1.0.0: authorized overtime of a week paid double up to these hours, triple beyond (Mexican LFT: 9)
    overtime_double_hours_week: int = Field(default=9, ge=0, le=60)
    # 1.0.0: late-arrival rules each company switches on and tunes
    late_absence_enabled: bool = False
    late_absence_minutes: int = Field(default=30, ge=1, le=600)  # an entry later than this counts as an absence
    lates_to_absence_enabled: bool = False
    lates_to_absence_count: int = Field(default=3, ge=2, le=20)  # every N late arrivals in the period = 1 absence
    lates_to_absence_period: str = Field(default="month", pattern="^(month|fortnight)$")
    early_leave_enabled: bool = False
    early_leave_tolerance: int = Field(default=0, ge=0, le=120)
    lunch_enabled: bool = False
    lunch_minutes: int = Field(default=60, ge=10, le=240)
    lunch_tolerance: int = Field(default=10, ge=0, le=120)
    # 1.0.0: attendance report e-mailed as Excel; frequency off | weekly | biweekly | monthly
    report_email_to: str = Field(default="", max_length=1000)
    report_email_frequency: str = Field(default="off", pattern="^(off|weekly|biweekly|monthly)$")
    report_email_last: str = ""  # period already sent, "AAAA-MM-DD..AAAA-MM-DD"
    anomaly_max_speed_kmh: float = 150.0
    anomaly_min_distance_m: float = 1000.0

    # API móvil v1
    mobile_refresh_token_days: int = 180
    mobile_single_device: bool = True

    # 0.9.0 · app nativa: dirección pública, activación por QR y exposición por el túnel
    mobile_public_url: str = ""
    mobile_connection_mode: str = "tunnel"  # tunnel (Cloudflare) | direct (IP pública / DNS dinámico) | lan
    mobile_invite_hours: int = 24
    mobile_tunnel_app_only: bool = True
    # 0.9.1: the panel answers only on the local network (private addresses) unless this is turned on on purpose.
    panel_allow_internet: bool = False
    # 0.9.1: phones activate with the QR code; signing in to the app with user and password is off unless needed.
    mobile_password_login: bool = False
    # 0.9.1: sensitive actions (updates, certificates, tunnel, backups, users and roles) ask again for the password and
    # the two-step code. Only the test suite turns it off (it is not editable from the panel).
    confirm_sensitive_actions: bool = True
    mobile_require_device_auth: bool = True
    # 0.9.3 · selfie de evidencia: la app toma una foto con la cámara frontal al checar, su huella SHA-256 va dentro
    # de la firma del teléfono y el Hub la guarda cifrada. off | optional | required. Retención en días (0 = sin
    # borrado automático).
    photo_evidence_mode: str = "off"
    photo_evidence_retention_days: int = 90
    mobile_android_url: str = ""
    mobile_ios_url: str = ""

    @field_validator("biostar_virtual_device_id", "biostar_device_group_id", mode="before")
    @classmethod
    def normalize_optional_biostar_ids(cls, value):
        """Treat blank optional IDs from Windows .env files as unset.

        Pydantic does not coerce an empty string to Optional[int]. The Windows
        template intentionally leaves these values blank until BioStar X is
        configured, so normalize whitespace-only strings to None before type
        validation. Numeric strings remain available for normal int parsing.
        """
        if value is None:
            return None
        if isinstance(value, str):
            value = value.strip()
            return value or None
        return value

    @field_validator("backup_password")
    @classmethod
    def validate_backup_password(cls, value: str) -> str:
        if value and len(value) < 12:
            raise ValueError("La contraseña de los respaldos completos debe tener al menos 12 caracteres.")
        return value

    @field_validator("backup_copy_dir")
    @classmethod
    def validate_backup_copy_dir(cls, value: str) -> str:
        value = (value or "").strip()
        if value and not (Path(value).is_absolute() or value.startswith("\\\\") or (value[1:3] in (":\\", ":/") and value[0].isalpha())):
            raise ValueError("La carpeta de copia externa debe ser una ruta completa, por ejemplo D:\\Respaldos o \\\\NAS\\CANE-IT.")
        return value

    @field_validator("secret_key")
    @classmethod
    def validate_secret(cls, value: str) -> str:
        if len(value) < 32:
            raise ValueError("SECRET_KEY debe contener al menos 32 caracteres aleatorios.")
        return value

    @model_validator(mode="after")
    def enforce_production_tls(self):
        if self.bootstrap_admin_full_name_b64 and self.bootstrap_admin_full_name in ("", "Administrador del sistema"):
            try:
                self.bootstrap_admin_full_name = base64.b64decode(
                    self.bootstrap_admin_full_name_b64, validate=True
                ).decode("utf-8")
            except (binascii.Error, UnicodeDecodeError) as exc:
                raise ValueError("BOOTSTRAP_ADMIN_FULL_NAME_B64 no contiene un nombre válido.") from exc
        if not self.bootstrap_admin_password and self.bootstrap_admin_password_b64:
            try:
                self.bootstrap_admin_password = base64.b64decode(
                    self.bootstrap_admin_password_b64, validate=True
                ).decode("utf-8")
            except (binascii.Error, UnicodeDecodeError) as exc:
                raise ValueError("BOOTSTRAP_ADMIN_PASSWORD_B64 no contiene una contraseña válida.") from exc
        if not self.biostar_password and self.biostar_password_b64:
            try:
                self.biostar_password = base64.b64decode(self.biostar_password_b64, validate=True).decode("utf-8")
            except (binascii.Error, UnicodeDecodeError) as exc:
                raise ValueError("BIOSTAR_PASSWORD_B64 no contiene una contraseña válida.") from exc
        if self.app_env == "production" and not self.biostar_verify_tls:
            raise ValueError("BIOSTAR_VERIFY_TLS no puede desactivarse en producción.")
        if self.biostar_outbox_retry_max_seconds < self.biostar_outbox_retry_base_seconds:
            raise ValueError("BIOSTAR_OUTBOX_RETRY_MAX_SECONDS no puede ser menor que BIOSTAR_OUTBOX_RETRY_BASE_SECONDS.")
        return self

    @field_validator("gis_nominatim_url")
    @classmethod
    def validate_nominatim_url(cls, value: str) -> str:
        value = value.strip().rstrip("/")
        if not value.startswith("https://"):
            raise ValueError("GIS_NOMINATIM_URL debe utilizar HTTPS.")
        return value

    @field_validator("gis_tile_url")
    @classmethod
    def validate_tile_url(cls, value: str) -> str:
        if not value.startswith("https://") or not all(token in value for token in ("{z}", "{x}", "{y}")):
            raise ValueError("GIS_TILE_URL debe ser HTTPS e incluir {z}, {x} y {y}.")
        return value

    @field_validator("gis_request_interval_seconds")
    @classmethod
    def validate_gis_request_interval(cls, value: float) -> float:
        if value < 1.0:
            raise ValueError("GIS_REQUEST_INTERVAL_SECONDS no puede ser menor a 1.0 para respetar Nominatim público.")
        return value

    @field_validator("gis_geocoding_cache_days")
    @classmethod
    def validate_gis_cache_days(cls, value: int) -> int:
        if value < 1:
            raise ValueError("GIS_GEOCODING_CACHE_DAYS debe ser al menos 1.")
        return value

    @field_validator("gis_geocoding_user_agent")
    @classmethod
    def validate_geocoding_user_agent(cls, value: str) -> str:
        if len(value.strip()) < 12:
            raise ValueError("GIS_GEOCODING_USER_AGENT debe identificar la aplicación y ofrecer contacto.")
        return value.strip()

    @field_validator("biostar_user_sync_interval_minutes")
    @classmethod
    def validate_biostar_sync_interval(cls, value: int) -> int:
        if value < 5 or value > 1440:
            raise ValueError("BIOSTAR_USER_SYNC_INTERVAL_MINUTES debe estar entre 5 y 1440.")
        return value

    @field_validator("biostar_outbox_interval_seconds")
    @classmethod
    def validate_outbox_interval(cls, value: int) -> int:
        if not 2 <= value <= 300:
            raise ValueError("BIOSTAR_OUTBOX_INTERVAL_SECONDS debe estar entre 2 y 300.")
        return value

    @field_validator("biostar_outbox_batch_size")
    @classmethod
    def validate_outbox_batch_size(cls, value: int) -> int:
        if not 1 <= value <= 100:
            raise ValueError("BIOSTAR_OUTBOX_BATCH_SIZE debe estar entre 1 y 100.")
        return value

    @field_validator("biostar_outbox_max_attempts")
    @classmethod
    def validate_outbox_attempts(cls, value: int) -> int:
        if not 1 <= value <= 20:
            raise ValueError("BIOSTAR_OUTBOX_MAX_ATTEMPTS debe estar entre 1 y 20.")
        return value

    @field_validator("biostar_outbox_retry_base_seconds", "biostar_outbox_retry_max_seconds", "biostar_outbox_verify_delay_seconds")
    @classmethod
    def validate_outbox_delays(cls, value: int) -> int:
        if value < 1:
            raise ValueError("Los intervalos de la cola BioStar X deben ser positivos.")
        return value

    @field_validator("biostar_outbox_verification_window_seconds")
    @classmethod
    def validate_outbox_verification_window(cls, value: int) -> int:
        if not 1 <= value <= 60:
            raise ValueError("BIOSTAR_OUTBOX_VERIFICATION_WINDOW_SECONDS debe estar entre 1 y 60.")
        return value

    @field_validator("biostar_user_group_id")
    @classmethod
    def validate_biostar_user_group(cls, value: str) -> str:
        value = value.strip()
        if not value or not value.isdigit() or int(value) < 1:
            raise ValueError("BIOSTAR_USER_GROUP_ID debe ser un ID numérico positivo de grupo en BioStar X.")
        return str(int(value))

    @field_validator("mobile_public_url")
    @classmethod
    def validate_mobile_public_url(cls, value: str) -> str:
        return normalize_public_url(value)

    @field_validator("mobile_connection_mode")
    @classmethod
    def validate_mobile_mode(cls, value: str) -> str:
        value = (value or "tunnel").strip().lower()
        if value not in ("tunnel", "direct", "lan"):
            raise ValueError("El tipo de conexión de la app debe ser tunnel, direct o lan.")
        return value

    @field_validator("photo_evidence_mode")
    @classmethod
    def validate_photo_evidence_mode(cls, value: str) -> str:
        value = (value or "off").strip().lower()
        if value not in ("off", "optional", "required"):
            raise ValueError("La foto de evidencia debe ser «Desactivada», «Opcional» u «Obligatoria».")
        return value

    @field_validator("photo_evidence_retention_days")
    @classmethod
    def validate_photo_evidence_retention(cls, value: int) -> int:
        if not 0 <= value <= 3650:
            raise ValueError("Los días que se guardan las fotos de evidencia deben estar entre 0 y 3650 (0 = no se borran solas).")
        return value

    @field_validator("mobile_invite_hours")
    @classmethod
    def validate_invite_hours(cls, value: int) -> int:
        if not 1 <= value <= 168:
            raise ValueError("La vigencia del código de activación debe estar entre 1 y 168 horas.")
        return value

    @field_validator("mobile_refresh_token_days")
    @classmethod
    def validate_refresh_days(cls, value: int) -> int:
        if not 1 <= value <= 730:
            raise ValueError("La duración de la sesión del teléfono debe estar entre 1 y 730 días.")
        return value

    @field_validator("mobile_android_url", "mobile_ios_url")
    @classmethod
    def validate_store_url(cls, value: str) -> str:
        value = (value or "").strip()
        if value and not value.startswith("https://"):
            raise ValueError("Los enlaces de descarga de la app deben empezar con https://.")
        return value[:300]

    @field_validator("biostar_base_url")
    @classmethod
    def validate_biostar_url(cls, value: str) -> str:
        value = value.strip().rstrip("/")
        if value and not value.startswith("https://"):
            raise ValueError("BIOSTAR_BASE_URL debe utilizar HTTPS.")
        return value


def normalize_public_url(value: str) -> str:
    """0.9.0 · «Dirección para la app»: https://host[:puerto], without path. Bare hosts get https://."""
    from urllib.parse import urlsplit
    value = (value or "").strip().rstrip("/")
    if not value:
        return ""
    if "://" not in value:
        value = "https://" + value
    parts = urlsplit(value)
    if parts.scheme != "https":
        raise ValueError("La dirección para la app debe usar HTTPS.")
    if not parts.hostname or parts.path not in ("", "/") or parts.query or parts.fragment or parts.username:
        raise ValueError("La dirección para la app debe ser solo el dominio o la IP, por ejemplo https://asistencia.empresa.com.")
    try:
        port = parts.port
    except ValueError as exc:
        raise ValueError("El puerto de la dirección para la app no es válido.") from exc
    host = parts.hostname.lower()
    if ":" in host:
        host = f"[{host}]"
    return f"https://{host}{':' + str(port) if port and port != 443 else ''}"


def _tenant_value(self, name: str):
    if name[0] != "_" and _SHARED and self is _SHARED[0]:
        tenant = current_tenant.get()
        if tenant not in (None, 1):  # 1 = the principal company, whose values are the shared ones
            values = TENANT_OVERRIDES.get(tenant, {})
            if name in values:
                return values[name]
            if name.startswith(("biostar_", "company_")):  # never the platform's BioStar X or legal identity
                return type(self).model_fields[name].default
    return BaseSettings.__getattribute__(self, name)


Settings.__getattribute__ = _tenant_value


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
_SHARED.append(settings)

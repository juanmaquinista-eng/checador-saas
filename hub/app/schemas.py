from datetime import datetime, timezone
from pydantic import BaseModel, Field, ConfigDict, model_validator
from app.models import PunchType, Role


class LoginIn(BaseModel):
    username: str = Field(min_length=3, max_length=80)
    password: str = Field(min_length=8, max_length=128)


class UserCreate(BaseModel):
    username: str = Field(min_length=3, max_length=80, pattern=r"^[A-Za-z0-9_.-]+$")
    full_name: str = Field(min_length=2, max_length=160)
    password: str = Field(min_length=12, max_length=128)
    role: Role = Role.EMPLOYEE
    biostar_user_id: str | None = Field(default=None, max_length=80)


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    username: str
    full_name: str
    role: Role
    biostar_user_id: str | None
    active: bool


GEOFENCE_RADIUS_MIN_M = 20
GEOFENCE_RADIUS_MAX_M = 100


class GeofenceBase(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    description: str | None = Field(default=None, max_length=300)
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)
    radius_m: int = 100
    active: bool = True
    allowed_user_ids: list[int] = Field(default_factory=list)
    allowed_weekdays: list[int] = Field(default_factory=lambda: [0, 1, 2, 3, 4, 5, 6])
    start_time: str | None = Field(default=None, pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    end_time: str | None = Field(default=None, pattern=r"^([01]\d|2[0-3]):[0-5]\d$")

    @model_validator(mode="after")
    def validate_schedule(self):
        if bool(self.start_time) != bool(self.end_time):
            raise ValueError("Configura tanto la hora de inicio como la hora de cierre, o deja ambos campos vacíos.")
        if not self.allowed_weekdays or any(day not in range(7) for day in self.allowed_weekdays):
            raise ValueError("Selecciona al menos un día válido (0 a 6).")
        return self


class GeofenceIn(GeofenceBase):
    @model_validator(mode="after")
    def validate_radius(self):
        # 0.8.1: the allowed radius is 20 to 100 m. Fences saved earlier with a larger radius keep working
        # (GeofenceOut does not apply this rule) until someone edits them.
        if not GEOFENCE_RADIUS_MIN_M <= self.radius_m <= GEOFENCE_RADIUS_MAX_M:
            raise ValueError(f"El radio permitido debe estar entre {GEOFENCE_RADIUS_MIN_M} y {GEOFENCE_RADIUS_MAX_M} metros.")
        if len(set(self.allowed_user_ids)) != len(self.allowed_user_ids):
            self.allowed_user_ids = list(dict.fromkeys(self.allowed_user_ids))
        return self


class GeofenceOut(GeofenceBase):
    model_config = ConfigDict(from_attributes=True)
    id: int


class PunchIn(BaseModel):
    punch_type: PunchType
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)
    accuracy_m: float = Field(gt=0, le=10000)
    device_id: str | None = Field(default=None, max_length=160)
    mock_location: bool | None = None
    idempotency_key: str = Field(min_length=12, max_length=100)


class PunchOut(BaseModel):
    id: int
    employee_name: str
    geofence_name: str
    punch_type: PunchType
    recorded_at: datetime
    distance_m: float
    accuracy_m: float
    sync_status: str
    sync_message: str | None


class TokenOut(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int
    user: UserOut


class MobilePolicyFields(BaseModel):
    enabled: bool = False
    allowed_punch_types: list[PunchType] = Field(default_factory=lambda: [
        PunchType.ENTRY, PunchType.EXIT, PunchType.BREAK_START, PunchType.BREAK_END
    ])
    allowed_geofence_ids: list[int] = Field(default_factory=list)
    valid_from: datetime | None = None
    valid_until: datetime | None = None

    @model_validator(mode="after")
    def validate_mobile_policy(self):
        if self.enabled and not self.allowed_geofence_ids:
            raise ValueError("Para habilitar checadas móviles debes asignar al menos una geocerca.")
        # Treat timezone-less datetimes as UTC and normalize all saved values.
        if self.valid_from and self.valid_from.tzinfo is None:
            self.valid_from = self.valid_from.replace(tzinfo=timezone.utc)
        elif self.valid_from:
            self.valid_from = self.valid_from.astimezone(timezone.utc)
        if self.valid_until and self.valid_until.tzinfo is None:
            self.valid_until = self.valid_until.replace(tzinfo=timezone.utc)
        elif self.valid_until:
            self.valid_until = self.valid_until.astimezone(timezone.utc)
        if self.valid_from and self.valid_until and self.valid_until <= self.valid_from:
            raise ValueError("La fecha final debe ser posterior a la fecha inicial.")
        if not self.allowed_punch_types:
            raise ValueError("Selecciona al menos un tipo de checada permitido.")
        if len(set(self.allowed_geofence_ids)) != len(self.allowed_geofence_ids):
            raise ValueError("No repitas geocercas en la asignación.")
        return self


class MobileAccountProvisionIn(MobilePolicyFields):
    username: str = Field(min_length=3, max_length=80, pattern=r"^[A-Za-z0-9_.-]+$")
    # 0.9.0: optional. With the QR activation the employee never types a password.
    password: str | None = Field(default=None, min_length=12, max_length=128)
    send_invitation: bool = True


class MobileAccessUpdateIn(MobilePolicyFields):
    new_password: str | None = Field(default=None, min_length=12, max_length=128)

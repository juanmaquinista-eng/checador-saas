import enum
from datetime import date, datetime, timezone
from sqlalchemy import Boolean, Date, DateTime, Enum, Float, ForeignKey, Integer, JSON, String, Text, UniqueConstraint, false
from sqlalchemy.orm import Mapped, mapped_column, relationship
from app.db import Base
from app.tenancy import DEFAULT_TENANT_ID, SharedOrTenant, TenantScoped


def utcnow():
    return datetime.now(timezone.utc)


class Role(str, enum.Enum):
    ADMIN = "admin"
    SUPERVISOR = "supervisor"
    EMPLOYEE = "employee"


class PunchType(str, enum.Enum):
    ENTRY = "entry"
    EXIT = "exit"
    BREAK_START = "break_start"
    BREAK_END = "break_end"


class SyncStatus(str, enum.Enum):
    NOT_CONFIGURED = "not_configured"
    PENDING = "pending"
    SYNCED = "synced"
    FAILED = "failed"
    UNCERTAIN = "uncertain"


class Tenant(Base):
    """A customer company. Every TenantScoped row belongs to exactly one."""
    __tablename__ = "tenants"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    slug: Mapped[str] = mapped_column(String(60), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(160))
    active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    biostar_enabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false(), nullable=False)  # platform only
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class CompanyInvite(Base):
    """1.0.0 · single-use sign-up link the platform sends to a new company. Only the SHA-256 of the token is stored.
    Not TenantScoped: it is looked up before anyone knows which company it is for."""
    __tablename__ = "company_invites"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), index=True)
    email: Mapped[str] = mapped_column(String(200))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    created_by: Mapped[int | None] = mapped_column(ForeignKey("app_users.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    email_status: Mapped[str] = mapped_column(String(30), default="not_requested", nullable=False)
    email_error: Mapped[str | None] = mapped_column(String(300), nullable=True)


class AppUser(TenantScoped, Base):
    __tablename__ = "app_users"
    __table_args__ = (UniqueConstraint("tenant_id", "username", name="uq_app_users_tenant_username"),
                      UniqueConstraint("tenant_id", "biostar_user_id", name="uq_app_users_tenant_biostar"))
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    username: Mapped[str] = mapped_column(String(80), index=True)
    full_name: Mapped[str] = mapped_column(String(160))
    password_hash: Mapped[str] = mapped_column(String(255))
    role: Mapped[Role] = mapped_column(Enum(Role), default=Role.EMPLOYEE)
    # A directory entry can be linked to at most one local account of its company (no duplicates).
    biostar_user_id: Mapped[str | None] = mapped_column(String(80), nullable=True, index=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    punches: Mapped[list["Punch"]] = relationship(back_populates="employee")
    # 0.7.0 · panel users: role with permissions, two-step verification and account security.
    # ``role`` keeps its meaning for compatibility: ADMIN = administrators, SUPERVISOR = any other
    # panel user (their permissions come from ``access_role_id``), EMPLOYEE = mobile app only.
    access_role_id: Mapped[int | None] = mapped_column(ForeignKey("access_roles.id"), nullable=True, index=True)
    email: Mapped[str | None] = mapped_column(String(200), nullable=True)
    totp_secret: Mapped[str | None] = mapped_column(String(300), nullable=True)
    totp_enabled: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    recovery_codes: Mapped[list | None] = mapped_column(JSON, nullable=True)
    must_change_password: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    failed_logins: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    token_version: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    # 0.7.2: last accepted TOTP time step, stored so a code can't be replayed after a restart or from another process.
    totp_last_step: Mapped[int | None] = mapped_column(Integer, nullable=True)


class AccessRole(SharedOrTenant, Base):
    """A set of panel permissions plus a data scope. Built-in roles cannot be deleted."""
    __tablename__ = "access_roles"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    key: Mapped[str] = mapped_column(String(60), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(80))  # unique per company, checked by the panel
    description: Mapped[str] = mapped_column(String(300), default="")
    permissions: Mapped[list] = mapped_column(JSON, default=list)
    scope_mode: Mapped[str] = mapped_column(String(20), default="assigned")  # all | assigned
    require_2fa: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    builtin: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class PasswordResetToken(TenantScoped, Base):
    """Single-use e-mail reset link. Only the SHA-256 of the token is stored."""
    __tablename__ = "password_reset_tokens"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    app_user_id: Mapped[int] = mapped_column(ForeignKey("app_users.id"), index=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class PasswordResetRequest(TenantScoped, Base):
    """A user asked an administrator to reset their password."""
    __tablename__ = "password_reset_requests"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    app_user_id: Mapped[int] = mapped_column(ForeignKey("app_users.id"), index=True)
    status: Mapped[str] = mapped_column(String(20), default="pending", index=True)  # pending | approved | rejected
    requested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    request_ip: Mapped[str | None] = mapped_column(String(64), nullable=True)
    resolved_by: Mapped[int | None] = mapped_column(ForeignKey("app_users.id"), nullable=True)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    note: Mapped[str | None] = mapped_column(String(300), nullable=True)


class Geofence(TenantScoped, Base):
    __tablename__ = "geofences"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(120), index=True)
    description: Mapped[str | None] = mapped_column(String(300), nullable=True)
    latitude: Mapped[float] = mapped_column(Float)
    longitude: Mapped[float] = mapped_column(Float)
    radius_m: Mapped[int] = mapped_column(Integer, default=100)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    allowed_user_ids: Mapped[list] = mapped_column(JSON, default=list)
    allowed_weekdays: Mapped[list] = mapped_column(JSON, default=lambda: [0, 1, 2, 3, 4, 5, 6])
    start_time: Mapped[str | None] = mapped_column(String(5), nullable=True)
    end_time: Mapped[str | None] = mapped_column(String(5), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Punch(TenantScoped, Base):
    __tablename__ = "punches"
    __table_args__ = (UniqueConstraint("idempotency_key", name="uq_punch_idempotency"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    employee_id: Mapped[int] = mapped_column(ForeignKey("app_users.id"), index=True)
    geofence_id: Mapped[int] = mapped_column(ForeignKey("geofences.id"), index=True)
    punch_type: Mapped[PunchType] = mapped_column(Enum(PunchType))
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    latitude: Mapped[float] = mapped_column(Float)
    longitude: Mapped[float] = mapped_column(Float)
    accuracy_m: Mapped[float] = mapped_column(Float)
    distance_m: Mapped[float] = mapped_column(Float)
    device_id: Mapped[str | None] = mapped_column(String(160), nullable=True)
    idempotency_key: Mapped[str] = mapped_column(String(100), unique=True)
    sync_status: Mapped[SyncStatus] = mapped_column(Enum(SyncStatus), default=SyncStatus.NOT_CONFIGURED)
    sync_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    biostar_event_ref: Mapped[str | None] = mapped_column(String(120), nullable=True, index=True)
    # 0.7.2: «web» (browser) or «app» (native app); the browser can't say whether the location is simulated.
    channel: Mapped[str | None] = mapped_column(String(10), nullable=True)
    employee: Mapped[AppUser] = relationship(back_populates="punches")
    geofence: Mapped[Geofence] = relationship()


class AttendanceAttempt(TenantScoped, Base):
    __tablename__ = "attendance_attempts"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    employee_id: Mapped[int | None] = mapped_column(ForeignKey("app_users.id"), nullable=True, index=True)
    attempted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    reason: Mapped[str] = mapped_column(String(160))
    latitude: Mapped[float | None] = mapped_column(Float, nullable=True)
    longitude: Mapped[float | None] = mapped_column(Float, nullable=True)
    remote_addr: Mapped[str | None] = mapped_column(String(64), nullable=True)
    device_id: Mapped[str | None] = mapped_column(String(160), nullable=True)


class AuditLog(TenantScoped, Base):
    __tablename__ = "audit_logs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    actor_id: Mapped[int | None] = mapped_column(ForeignKey("app_users.id"), nullable=True, index=True)
    action: Mapped[str] = mapped_column(String(100), index=True)
    entity: Mapped[str] = mapped_column(String(100))
    entity_id: Mapped[str | None] = mapped_column(String(80), nullable=True)
    details: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    ip: Mapped[str | None] = mapped_column(String(64), nullable=True)


class GeocodeCache(Base):
    """Caché persistente de resultados geográficos para evitar consultas repetidas."""
    __tablename__ = "geocode_cache"
    cache_key: Mapped[str] = mapped_column(String(64), primary_key=True)
    provider: Mapped[str] = mapped_column(String(40), default="nominatim")
    payload: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)


class StaffGroup(TenantScoped, Base):
    """A group of staff that shares a schedule (see app.schedules for its format)."""
    __tablename__ = "staff_groups"
    __table_args__ = (UniqueConstraint("tenant_id", "name", name="uq_staff_groups_tenant_name"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    schedule: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Holiday(TenantScoped, Base):
    """A day off for the whole company: nobody is expected to work, so nobody is absent."""
    __tablename__ = "holidays"
    __table_args__ = (UniqueConstraint("tenant_id", "day", name="uq_holidays_tenant_day"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    day: Mapped[date] = mapped_column(Date, index=True)
    name: Mapped[str] = mapped_column(String(120))


class OvertimeAuthorization(TenantScoped, Base):
    """Overtime someone approved for one person and day; only approved overtime is paid."""
    __tablename__ = "overtime_authorizations"
    __table_args__ = (UniqueConstraint("tenant_id", "biostar_user_id", "day", name="uq_overtime_tenant_person_day"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    biostar_user_id: Mapped[str] = mapped_column(String(80), index=True)
    day: Mapped[date] = mapped_column(Date, index=True)
    minutes: Mapped[int] = mapped_column(Integer)
    note: Mapped[str | None] = mapped_column(String(300), nullable=True)
    created_by: Mapped[int | None] = mapped_column(ForeignKey("app_users.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class AttendanceNote(TenantScoped, Base):
    """An administrator's comment on one person's day; ``waived`` removes that day's penalties from the report."""
    __tablename__ = "attendance_notes"
    __table_args__ = (UniqueConstraint("tenant_id", "biostar_user_id", "day", name="uq_attendance_note_tenant_person_day"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    biostar_user_id: Mapped[str] = mapped_column(String(80), index=True)
    day: Mapped[date] = mapped_column(Date, index=True)
    waived: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    comment: Mapped[str] = mapped_column(String(500))
    created_by: Mapped[int | None] = mapped_column(ForeignKey("app_users.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class Leave(TenantScoped, Base):
    """Vacation, paid or unpaid leave, or sick leave: those days are justified, never absences."""
    __tablename__ = "leaves"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    biostar_user_id: Mapped[str] = mapped_column(String(80), index=True)
    kind: Mapped[str] = mapped_column(String(20))
    start: Mapped[date] = mapped_column(Date, index=True)
    end: Mapped[date] = mapped_column(Date, index=True)
    note: Mapped[str | None] = mapped_column(String(300), nullable=True)
    created_by: Mapped[int | None] = mapped_column(ForeignKey("app_users.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class BioStarEmployee(TenantScoped, Base):
    """The employee directory: a mirror of BioStar X (source «biostar») or people added in the panel (source «local»,
    ids that start with «L-»). The sync never touches local rows."""
    __tablename__ = "biostar_employees"
    # 1.0.0: each company has its own BioStar X, so the same user id can exist once per company
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), primary_key=True, default=DEFAULT_TENANT_ID)
    biostar_user_id: Mapped[str] = mapped_column(String(80), primary_key=True)
    source: Mapped[str] = mapped_column(String(10), default="biostar", nullable=False)
    # 1.0.0: working hours. Its own schedule wins over its group's; absences count from schedule_since on.
    group_id: Mapped[int | None] = mapped_column(ForeignKey("staff_groups.id"), nullable=True, index=True)
    schedule: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    schedule_since: Mapped[date | None] = mapped_column(Date, nullable=True)
    name: Mapped[str] = mapped_column(String(160), index=True)
    email: Mapped[str | None] = mapped_column(String(180), nullable=True)
    phone: Mapped[str | None] = mapped_column(String(60), nullable=True)
    department: Mapped[str | None] = mapped_column(String(120), nullable=True, index=True)
    title: Mapped[str | None] = mapped_column(String(120), nullable=True)
    user_group_id: Mapped[str | None] = mapped_column(String(80), nullable=True, index=True)
    user_group_name: Mapped[str | None] = mapped_column(String(160), nullable=True)
    operator_level: Mapped[str | None] = mapped_column(String(100), nullable=True)
    disabled: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    expired: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    start_datetime: Mapped[str | None] = mapped_column(String(40), nullable=True)
    expiry_datetime: Mapped[str | None] = mapped_column(String(40), nullable=True)
    source_last_modified: Mapped[str | None] = mapped_column(String(80), nullable=True)
    source_updated_count: Mapped[str | None] = mapped_column(String(40), nullable=True)
    synced_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)


class MobileAccessPolicy(TenantScoped, Base):
    """CANE-IT-only permissions for remote attendance; never written to BioStar X."""
    __tablename__ = "mobile_access_policies"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    app_user_id: Mapped[int] = mapped_column(ForeignKey("app_users.id"), unique=True, index=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    allowed_punch_types: Mapped[list] = mapped_column(JSON, default=lambda: ["entry", "exit", "break_start", "break_end"])
    allowed_geofence_ids: Mapped[list] = mapped_column(JSON, default=list)
    valid_from: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    valid_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class BioStarSyncRun(TenantScoped, Base):
    __tablename__ = "biostar_sync_runs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    trigger: Mapped[str] = mapped_column(String(20), default="manual")
    status: Mapped[str] = mapped_column(String(20), index=True)
    total: Mapped[int] = mapped_column(Integer, default=0)
    created_count: Mapped[int] = mapped_column(Integer, default=0)
    updated_count: Mapped[int] = mapped_column(Integer, default=0)
    unchanged_count: Mapped[int] = mapped_column(Integer, default=0)
    skipped_count: Mapped[int] = mapped_column(Integer, default=0)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    actor_id: Mapped[int | None] = mapped_column(ForeignKey("app_users.id"), nullable=True)


class EventOutbox(TenantScoped, Base):
    """Durable outbox for attendance events destined for BioStar X.

    Statuses: queued, processing, retry, accepted, uncertain, verified,
    failed and duplicate_review. We intentionally do not resend an event whose
    import outcome is uncertain until a read-back search has been performed
    and an administrator explicitly confirms absence.
    """
    __tablename__ = "event_outbox"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    punch_id: Mapped[int] = mapped_column(ForeignKey("punches.id"), unique=True, index=True)
    status: Mapped[str] = mapped_column(String(30), default="queued", index=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    verification_attempts: Mapped[int] = mapped_column(Integer, default=0)
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, index=True)
    last_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    response_message: Mapped[str | None] = mapped_column(String(240), nullable=True)
    external_event_id: Mapped[str | None] = mapped_column(String(120), nullable=True)
    request_fingerprint: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)
    punch: Mapped["Punch"] = relationship()


class LicenseState(Base):
    """Single-row local license state. Only IDs and seat counts leave the site."""
    __tablename__ = "license_state"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    installation_id: Mapped[str] = mapped_column(String(64), unique=True)
    license_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    license_installed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    validation_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_check_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_success_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class BioStarEvent(TenantScoped, Base):
    """Read-only local copy of BioStar X attendance events (any device)."""
    __tablename__ = "biostar_events"
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), primary_key=True, default=DEFAULT_TENANT_ID)
    event_id: Mapped[str] = mapped_column(String(80), primary_key=True)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    biostar_user_id: Mapped[str] = mapped_column(String(80), index=True)
    device_id: Mapped[str | None] = mapped_column(String(80), nullable=True, index=True)
    device_name: Mapped[str | None] = mapped_column(String(160), nullable=True)
    event_code: Mapped[str | None] = mapped_column(String(20), nullable=True)
    tna_key: Mapped[str | None] = mapped_column(String(20), nullable=True)
    is_mobile: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class BioStarEventCursor(TenantScoped, Base):
    __tablename__ = "biostar_event_cursor"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    last_occurred_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_status: Mapped[str | None] = mapped_column(String(20), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_stored: Mapped[int] = mapped_column(Integer, default=0)


class MobileSession(TenantScoped, Base):
    """Refresh-token session for the native mobile app (token stored hashed)."""
    __tablename__ = "mobile_sessions"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    app_user_id: Mapped[int] = mapped_column(ForeignKey("app_users.id"), index=True)
    device_id: Mapped[str] = mapped_column(String(160), index=True)
    device_name: Mapped[str | None] = mapped_column(String(160), nullable=True)
    platform: Mapped[str | None] = mapped_column(String(20), nullable=True)
    refresh_token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_used_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # 0.7.2: copy of the account's token_version when the session was opened. A password change, suspension or
    # «cerrar sesiones» bumps the account's version and every phone session dies at once.
    token_version: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    revoked_reason: Mapped[str | None] = mapped_column(String(80), nullable=True)
    # 0.9.0: a lost refresh response must not lock the phone out. The previous refresh token stays usable until
    # the phone proves it received the new one (an access token of the latest generation or the new refresh token).
    refresh_generation: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    prev_refresh_hash: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    latest_seen: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    app_version: Mapped[str | None] = mapped_column(String(40), nullable=True)
    enrollment_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # 0.9.2: public half of the phone's hardware key (signs each punch after huella, rostro or PIN). See device_keys.
    device_key: Mapped[str | None] = mapped_column(Text, nullable=True)
    device_key_kind: Mapped[str | None] = mapped_column(String(40), nullable=True)
    device_key_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class MobileEnrollment(TenantScoped, Base):
    """0.9.0 · one-time activation code (sent by e-mail as a QR or shown on screen). Only its SHA-256 is stored."""
    __tablename__ = "mobile_enrollments"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    app_user_id: Mapped[int] = mapped_column(ForeignKey("app_users.id"), index=True)
    code_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    created_by: Mapped[int | None] = mapped_column(ForeignKey("app_users.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    used_device_id: Mapped[str | None] = mapped_column(String(160), nullable=True)
    used_device_name: Mapped[str | None] = mapped_column(String(160), nullable=True)
    used_platform: Mapped[str | None] = mapped_column(String(20), nullable=True)
    session_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_reason: Mapped[str | None] = mapped_column(String(40), nullable=True)
    email_to: Mapped[str | None] = mapped_column(String(200), nullable=True)
    email_status: Mapped[str] = mapped_column(String(30), default="not_requested", nullable=False)
    email_error: Mapped[str | None] = mapped_column(String(300), nullable=True)
    email_sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class SupervisorScope(TenantScoped, Base):
    """Which employees a supervisor may see/manage (by BioStar X department or user group)."""
    __tablename__ = "supervisor_scopes"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    app_user_id: Mapped[int] = mapped_column(ForeignKey("app_users.id"), unique=True, index=True)
    departments: Mapped[list] = mapped_column(JSON, default=list)
    user_group_ids: Mapped[list] = mapped_column(JSON, default=list)
    can_manage_access: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class PunchFlag(TenantScoped, Base):
    """Anomalies detected on accepted punches, for human review (never auto-deleted)."""
    __tablename__ = "punch_flags"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    punch_id: Mapped[int] = mapped_column(ForeignKey("punches.id"), index=True)
    kind: Mapped[str] = mapped_column(String(40), index=True)
    detail: Mapped[str] = mapped_column(String(400))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    reviewed_by: Mapped[int | None] = mapped_column(ForeignKey("app_users.id"), nullable=True)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    review_note: Mapped[str | None] = mapped_column(String(400), nullable=True)


class PunchPhoto(TenantScoped, Base):
    """0.9.3 · Selfie taken by the app's front camera when the punch was signed.

    The image itself is a file under ``evidence/`` encrypted with AES-256-GCM (key in ``security/evidence.key``).
    The row keeps the SHA-256 of the JPEG: when ``signed`` is true that hash was inside the phone's hardware-key
    signature, so the photo can't be replaced without breaking it. After the retention period the file is erased and
    the row stays with ``deleted_at`` so reports can say the photo existed.
    """
    __tablename__ = "punch_photos"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    punch_id: Mapped[int] = mapped_column(ForeignKey("punches.id"), unique=True, index=True)
    sha256: Mapped[str] = mapped_column(String(64))
    size_bytes: Mapped[int] = mapped_column(Integer)
    width: Mapped[int] = mapped_column(Integer)
    height: Mapped[int] = mapped_column(Integer)
    file_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    signed: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    deleted_reason: Mapped[str | None] = mapped_column(String(40), nullable=True)


class RevokedToken(Base):
    """0.9.1: panel sessions closed with «Cerrar sesión» stop working at once (kept until the token would expire)."""
    __tablename__ = "revoked_tokens"
    jti: Mapped[str] = mapped_column(String(64), primary_key=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class AppSetting(Base):
    """Small key/value store for settings edited from the panel (e.g. privacy notice)."""
    __tablename__ = "app_settings"
    key: Mapped[str] = mapped_column(String(80), primary_key=True)
    value: Mapped[str] = mapped_column(Text)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class PrivacyAcceptance(TenantScoped, Base):
    __tablename__ = "privacy_acceptances"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    app_user_id: Mapped[int] = mapped_column(ForeignKey("app_users.id"), index=True)
    notice_version: Mapped[str] = mapped_column(String(40))
    accepted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    channel: Mapped[str | None] = mapped_column(String(20), nullable=True)
    # 1.0.0: evidence of each acceptance (terms, platform privacy notice or the company's notice): which exact
    # text (its SHA-256, the text itself is in legal_texts), from which IP and browser, and who it was at the time.
    document: Mapped[str] = mapped_column(String(20), default="aviso", server_default="aviso", nullable=False)
    text_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    ip: Mapped[str | None] = mapped_column(String(64), nullable=True)
    user_agent: Mapped[str | None] = mapped_column(String(300), nullable=True)
    who: Mapped[str | None] = mapped_column(String(400), nullable=True)


class LegalText(TenantScoped, Base):
    """1.0.0: every version of a legal text someone was shown, kept unchanged so an acceptance can be traced to it."""
    __tablename__ = "legal_texts"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    document: Mapped[str] = mapped_column(String(20))
    sha256: Mapped[str] = mapped_column(String(64), index=True)
    text: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class SchemaMigration(Base):
    __tablename__ = "schema_migrations"
    version: Mapped[str] = mapped_column(String(40), primary_key=True)
    description: Mapped[str] = mapped_column(String(200))
    applied_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    app_version: Mapped[str | None] = mapped_column(String(20), nullable=True)

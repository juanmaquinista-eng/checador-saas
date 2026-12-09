"""Versioned, idempotent schema migrations with automatic pre-backup.

``Base.metadata.create_all`` creates new tables; changes to existing tables
live here as numbered migrations recorded in ``schema_migrations``. Before any
pending migration runs on a database that already has data, a backup is
taken. Each migration runs in its own transaction (SQLite and PostgreSQL both
roll back DDL), so a failure leaves the database as it was and stops startup
with a clear message; the backup allows a manual rollback of earlier steps.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from contextlib import contextmanager
from typing import Callable

from sqlalchemy import inspect, text
from sqlalchemy.engine import Connection, Engine

LOGGER = logging.getLogger("caneit.attendance.migrations")
UNIQUE_BIOSTAR_LINK_INDEX = "uq_app_users_biostar_user_id"


class MigrationDeferred(RuntimeError):
    """The migration cannot run yet (needs human action); retried next start."""


def find_duplicate_biostar_links(engine: Engine) -> list[dict]:
    with engine.connect() as conn:
        rows = conn.execute(text(
            "SELECT biostar_user_id, COUNT(*) AS total FROM app_users "
            "WHERE biostar_user_id IS NOT NULL GROUP BY biostar_user_id HAVING COUNT(*) > 1"
        )).all()
    return [{"biostar_user_id": row[0], "accounts": int(row[1])} for row in rows]


def _m0001_unique_biostar_link(conn: Connection) -> None:
    dupes = conn.execute(text(
        "SELECT biostar_user_id FROM app_users WHERE biostar_user_id IS NOT NULL "
        "GROUP BY biostar_user_id HAVING COUNT(*) > 1"
    )).all()
    if dupes:
        raise MigrationDeferred(f"{len(dupes)} IDs de BioStar X tienen más de una cuenta local; resuélvelos en el panel.")
    conn.execute(text(f"CREATE UNIQUE INDEX IF NOT EXISTS {UNIQUE_BIOSTAR_LINK_INDEX} ON app_users (biostar_user_id)"))


def _m0002_punch_lookup_index(conn: Connection) -> None:
    conn.execute(text("CREATE INDEX IF NOT EXISTS ix_punches_employee_recorded ON punches (employee_id, recorded_at)"))


_M0003_COLUMNS = {
    "app_users": [
        ("access_role_id", "INTEGER"), ("email", "VARCHAR(200)"), ("totp_secret", "VARCHAR(300)"),
        ("totp_enabled", "BOOLEAN NOT NULL DEFAULT FALSE"), ("recovery_codes", "JSON"),
        ("must_change_password", "BOOLEAN NOT NULL DEFAULT FALSE"), ("failed_logins", "INTEGER NOT NULL DEFAULT 0"),
        ("locked_until", "TIMESTAMP WITH TIME ZONE"), ("last_login_at", "TIMESTAMP WITH TIME ZONE"),
        ("token_version", "INTEGER NOT NULL DEFAULT 0"),
    ],
    "audit_logs": [("ip", "VARCHAR(64)")],
}


def _m0003_security_columns(conn: Connection) -> None:
    sqlite = conn.dialect.name == "sqlite"
    tables = set(inspect(conn).get_table_names())
    for table, columns in _M0003_COLUMNS.items():
        if table not in tables:
            continue  # created complete by create_all
        existing = {c["name"] for c in inspect(conn).get_columns(table)}
        for name, ddl in columns:
            if name in existing:
                continue
            if sqlite:
                ddl = ddl.replace("TIMESTAMP WITH TIME ZONE", "DATETIME").replace("DEFAULT FALSE", "DEFAULT 0")
            conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}"))
    if "app_users" in tables:
        conn.execute(text("CREATE INDEX IF NOT EXISTS ix_app_users_access_role_id ON app_users (access_role_id)"))


_M0004_COLUMNS = {
    "app_users": [("totp_last_step", "INTEGER")],
    "mobile_sessions": [("token_version", "INTEGER NOT NULL DEFAULT 0"), ("revoked_reason", "VARCHAR(80)")],
    "punches": [("channel", "VARCHAR(10)")],
}


def _add_columns(conn: Connection, spec: dict[str, list[tuple[str, str]]]) -> None:
    sqlite = conn.dialect.name == "sqlite"
    tables = set(inspect(conn).get_table_names())
    for table, columns in spec.items():
        if table not in tables:
            continue  # created complete by create_all
        existing = {c["name"] for c in inspect(conn).get_columns(table)}
        for name, ddl in columns:
            if name in existing:
                continue
            if sqlite:
                ddl = ddl.replace("TIMESTAMP WITH TIME ZONE", "DATETIME").replace("DEFAULT FALSE", "DEFAULT 0")
            conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}"))


def _m0004_consolidation(conn: Connection) -> None:
    _add_columns(conn, _M0004_COLUMNS)
    tables = set(inspect(conn).get_table_names())
    columns = lambda table: {c["name"] for c in inspect(conn).get_columns(table)} if table in tables else set()
    if "biostar_event_ref" in columns("punches"):
        conn.execute(text("CREATE INDEX IF NOT EXISTS ix_punches_biostar_event_ref ON punches (biostar_event_ref)"))
    if "token_version" in columns("mobile_sessions") and "token_version" in columns("app_users"):
        # Existing phone sessions keep working after the update: align them with their account's current version.
        conn.execute(text("UPDATE mobile_sessions SET token_version = COALESCE((SELECT u.token_version FROM app_users u "
                          "WHERE u.id = mobile_sessions.app_user_id), 0) WHERE revoked_at IS NULL"))


_M0005_COLUMNS = {
    "mobile_sessions": [
        ("refresh_generation", "INTEGER NOT NULL DEFAULT 0"), ("prev_refresh_hash", "VARCHAR(64)"),
        ("latest_seen", "BOOLEAN NOT NULL DEFAULT TRUE"), ("app_version", "VARCHAR(40)"), ("enrollment_id", "INTEGER"),
    ],
}


def _m0005_mobile_activation(conn: Connection) -> None:
    sqlite = conn.dialect.name == "sqlite"
    spec = {t: [(n, d.replace("DEFAULT TRUE", "DEFAULT 1") if sqlite else d) for n, d in cols] for t, cols in _M0005_COLUMNS.items()}
    _add_columns(conn, spec)
    if "mobile_sessions" in set(inspect(conn).get_table_names()):
        conn.execute(text("CREATE INDEX IF NOT EXISTS ix_mobile_sessions_prev_refresh_hash ON mobile_sessions (prev_refresh_hash)"))


def _m0006_device_keys(conn: Connection) -> None:
    _add_columns(conn, {"mobile_sessions": [("device_key", "TEXT"), ("device_key_kind", "VARCHAR(40)"),
                                            ("device_key_at", "TIMESTAMP WITH TIME ZONE")]})


_M0007_TABLES = (
    "app_users", "password_reset_tokens", "password_reset_requests", "geofences", "punches", "attendance_attempts",
    "audit_logs", "biostar_employees", "mobile_access_policies", "biostar_sync_runs", "event_outbox", "biostar_events",
    "mobile_sessions", "mobile_enrollments", "supervisor_scopes", "punch_flags", "punch_photos", "privacy_acceptances",
)


def _m0007_tenants(conn: Connection) -> None:
    """Multi-company: the existing data becomes company 1 and every scoped table gets ``tenant_id``."""
    from app.models import Tenant
    from app.tenancy import DEFAULT_TENANT_ID
    Tenant.__table__.create(conn, checkfirst=True)
    if not conn.execute(text("SELECT 1 FROM tenants WHERE id = :id"), {"id": DEFAULT_TENANT_ID}).first():
        conn.execute(text("INSERT INTO tenants (id, slug, name, active, created_at) VALUES (:id, 'principal', "
                          "'Empresa principal', :yes, :now)"),
                     {"id": DEFAULT_TENANT_ID, "yes": True, "now": datetime.now(timezone.utc)})
    ref = "" if conn.dialect.name == "sqlite" else " REFERENCES tenants (id)"
    _add_columns(conn, {t: [("tenant_id", f"INTEGER NOT NULL DEFAULT {DEFAULT_TENANT_ID}{ref}")] for t in _M0007_TABLES})
    for table in set(_M0007_TABLES) & set(inspect(conn).get_table_names()):
        conn.execute(text(f"CREATE INDEX IF NOT EXISTS ix_{table}_tenant_id ON {table} (tenant_id)"))


def _m0008_users_and_roles_per_company(conn: Connection) -> None:
    """Usernames repeat across companies; built-in roles stay shared and custom roles go to the principal company."""
    from app.tenancy import DEFAULT_TENANT_ID
    tables = set(inspect(conn).get_table_names())
    postgres = conn.dialect.name == "postgresql"
    columns = lambda table: {c["name"] for c in inspect(conn).get_columns(table)} if table in tables else set()
    if "username" in columns("app_users"):
        conn.execute(text("DROP INDEX IF EXISTS ix_app_users_username"))
        if postgres:
            conn.execute(text("ALTER TABLE app_users DROP CONSTRAINT IF EXISTS app_users_username_key"))
        conn.execute(text("CREATE INDEX IF NOT EXISTS ix_app_users_username ON app_users (username)"))
        conn.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS uq_app_users_tenant_username ON app_users (tenant_id, username)"))
    if "builtin" in columns("access_roles"):
        ref = " REFERENCES tenants (id)" if postgres else ""
        _add_columns(conn, {"access_roles": [("tenant_id", f"INTEGER{ref}")]})
        conn.execute(text("CREATE INDEX IF NOT EXISTS ix_access_roles_tenant_id ON access_roles (tenant_id)"))
        conn.execute(text("UPDATE access_roles SET tenant_id = :t WHERE builtin = :no AND tenant_id IS NULL"),
                     {"t": DEFAULT_TENANT_ID, "no": False})
        if postgres:  # shortcut: old SQLite installs keep role names unique overall; they only have one company
            conn.execute(text("ALTER TABLE access_roles DROP CONSTRAINT IF EXISTS access_roles_name_key"))


def _m0009_own_directory(conn: Connection) -> None:
    """Employees added in the panel, and BioStar X switched on per company (on for the principal company)."""
    from app.tenancy import DEFAULT_TENANT_ID
    _add_columns(conn, {"biostar_employees": [("source", "VARCHAR(10) NOT NULL DEFAULT 'biostar'")],
                        "tenants": [("biostar_enabled", "BOOLEAN NOT NULL DEFAULT " + ("0" if conn.dialect.name == "sqlite" else "FALSE"))]})
    if "tenants" in set(inspect(conn).get_table_names()):
        conn.execute(text("UPDATE tenants SET biostar_enabled = :yes WHERE id = :id"), {"yes": True, "id": DEFAULT_TENANT_ID})


def _rebuild_sqlite_table(conn: Connection, table: str) -> None:
    """SQLite cannot change a primary key: copy the rows into the table as the model defines it now."""
    from app import models  # noqa: F401  (register tables)
    from app.db import Base
    model = Base.metadata.tables[table]
    columns = [c["name"] for c in inspect(conn).get_columns(table) if c["name"] in model.c]
    for index in inspect(conn).get_indexes(table):
        conn.execute(text(f'DROP INDEX IF EXISTS "{index["name"]}"'))
    conn.execute(text(f"ALTER TABLE {table} RENAME TO {table}_old"))
    model.create(conn)
    names = ", ".join(columns)
    conn.execute(text(f"INSERT INTO {table} ({names}) SELECT {names} FROM {table}_old"))
    conn.execute(text(f"DROP TABLE {table}_old"))


def _m0010_biostar_per_company(conn: Connection) -> None:
    """Each company connects its own BioStar X: user and event ids only need to be unique inside a company."""
    from app.tenancy import DEFAULT_TENANT_ID
    tables = set(inspect(conn).get_table_names())
    postgres = conn.dialect.name == "postgresql"
    if "app_users" in tables and conn.execute(text(
            "SELECT 1 FROM app_users WHERE biostar_user_id IS NOT NULL GROUP BY tenant_id, biostar_user_id HAVING COUNT(*) > 1")).first():
        raise MigrationDeferred("Hay empleados vinculados a más de una cuenta local; resuélvelos en el panel.")
    for table, key in (("biostar_employees", "biostar_user_id"), ("biostar_events", "event_id")):
        if table not in tables:
            continue
        pk = inspect(conn).get_pk_constraint(table)
        if "tenant_id" in pk["constrained_columns"]:
            continue  # created by create_all with the new key
        if postgres:
            conn.execute(text(f'ALTER TABLE {table} DROP CONSTRAINT "{pk["name"]}"'))
            conn.execute(text(f"ALTER TABLE {table} ADD PRIMARY KEY (tenant_id, {key})"))
        else:
            _rebuild_sqlite_table(conn, table)
    if "app_users" in tables:
        conn.execute(text(f"DROP INDEX IF EXISTS {UNIQUE_BIOSTAR_LINK_INDEX}"))
        conn.execute(text("DROP INDEX IF EXISTS ix_app_users_biostar_user_id"))
        if postgres:
            conn.execute(text("ALTER TABLE app_users DROP CONSTRAINT IF EXISTS app_users_biostar_user_id_key"))
        conn.execute(text("CREATE INDEX IF NOT EXISTS ix_app_users_biostar_user_id ON app_users (biostar_user_id)"))
        conn.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS uq_app_users_tenant_biostar ON app_users (tenant_id, biostar_user_id)"))
    ref = " REFERENCES tenants (id)" if postgres else ""
    _add_columns(conn, {"biostar_event_cursor": [("tenant_id", f"INTEGER NOT NULL DEFAULT {DEFAULT_TENANT_ID}{ref}")]})
    if "biostar_event_cursor" in tables:
        conn.execute(text("CREATE INDEX IF NOT EXISTS ix_biostar_event_cursor_tenant_id ON biostar_event_cursor (tenant_id)"))


def _m0011_schedules(conn: Connection) -> None:
    """Groups and holidays are new tables (create_all); the directory gets the group and its own schedule."""
    _add_columns(conn, {"biostar_employees": [("group_id", "INTEGER"), ("schedule", "JSON"), ("schedule_since", "DATE")]})


def _m0012_legal_evidence(conn: Connection) -> None:
    """legal_texts is a new table (create_all); each acceptance gets its document, text hash, IP and browser."""
    _add_columns(conn, {"privacy_acceptances": [
        ("document", "VARCHAR(20) NOT NULL DEFAULT 'aviso'"), ("text_sha256", "VARCHAR(64)"), ("ip", "VARCHAR(64)"),
        ("user_agent", "VARCHAR(300)"), ("who", "VARCHAR(400)")]})


PANEL_EMAIL_INDEX = "uq_app_users_panel_email"


def _m0013_unique_panel_email(conn: Connection) -> None:
    """Panel users sign in with their e-mail: the database itself keeps it unique, so two sign-ups at the same instant
    can't both pass the check in the code (and then lock each other out)."""
    columns = {c["name"] for c in inspect(conn).get_columns("app_users")} if inspect(conn).has_table("app_users") else set()
    if not {"email", "role"} <= columns:
        return  # a very old or partial table: create_all and the earlier migrations bring these columns first
    panel = "role IN ('ADMIN', 'SUPERVISOR')"  # Enum(Role) stores the member names
    repeated = conn.execute(text(f"SELECT lower(email) FROM app_users WHERE email IS NOT NULL AND {panel} "
                                 "GROUP BY lower(email) HAVING COUNT(*) > 1")).scalars().all()
    if repeated:
        raise MigrationDeferred("Estas cuentas del panel comparten correo y ninguna puede entrar con él: "
                                f"{', '.join(repeated[:10])}. Cambia el correo de una de ellas y reinicia el servicio.")
    conn.execute(text(f"CREATE UNIQUE INDEX IF NOT EXISTS {PANEL_EMAIL_INDEX} ON app_users (lower(email)) "
                      f"WHERE email IS NOT NULL AND {panel}"))


MIGRATIONS: list[tuple[str, str, Callable[[Connection], None]]] = [
    ("0001", "Un empleado de BioStar X solo puede vincularse a una cuenta", _m0001_unique_biostar_link),
    ("0002", "Índice de checadas por empleado y fecha", _m0002_punch_lookup_index),
    ("0003", "Roles con permisos, verificación en dos pasos y bitácora de seguridad", _m0003_security_columns),
    ("0004", "Sesiones móviles revocables, protección de códigos y conciliación uno a uno", _m0004_consolidation),
    ("0005", "Activación de la app móvil con código QR y renovación de sesión tolerante a fallas de red", _m0005_mobile_activation),
    ("0006", "Llave del teléfono para firmar checadas con huella, rostro o PIN", _m0006_device_keys),
    ("0007", "Varias empresas en una instalación: los datos actuales pasan a la empresa principal", _m0007_tenants),
    ("0008", "Usuarios y roles personalizados por empresa", _m0008_users_and_roles_per_company),
    ("0009", "Directorio de empleados propio; BioStar X opcional por empresa", _m0009_own_directory),
    ("0010", "Cada empresa con su propio BioStar X", _m0010_biostar_per_company),
    ("0011", "Grupos de personal y horarios", _m0011_schedules),
    ("0012", "Constancia de aceptación de términos y avisos, con el texto exacto aceptado", _m0012_legal_evidence),
    ("0013", "Correo único para las cuentas del panel, garantizado por la base de datos", _m0013_unique_panel_email),
]


@contextmanager
def _transaction(engine: Engine):
    """A real transaction that also covers DDL.

    PostgreSQL rolls back DDL natively. Python's sqlite3 driver auto-commits
    before DDL in its legacy mode, so for SQLite we drive BEGIN/COMMIT/ROLLBACK
    ourselves with the driver in autocommit mode.
    """
    if engine.dialect.name != "sqlite":
        with engine.begin() as conn:
            yield conn
        return
    with engine.connect() as conn:
        raw = conn.connection.driver_connection
        previous = raw.isolation_level
        raw.isolation_level = None
        try:
            conn.exec_driver_sql("BEGIN")
            try:
                yield conn
            except BaseException:
                conn.exec_driver_sql("ROLLBACK")
                raise
            conn.exec_driver_sql("COMMIT")
        finally:
            conn.rollback()  # clear SQLAlchemy's own autobegin state (no-op on the driver)
            raw.isolation_level = previous


def _applied(engine: Engine) -> set[str]:
    if "schema_migrations" not in inspect(engine).get_table_names():
        return set()
    with engine.connect() as conn:
        return {row[0] for row in conn.execute(text("SELECT version FROM schema_migrations"))}


def _has_data(engine: Engine) -> bool:
    if "app_users" not in inspect(engine).get_table_names():
        return False
    with engine.connect() as conn:
        return bool(conn.execute(text("SELECT COUNT(*) FROM app_users")).scalar())


def run_migrations(engine: Engine, *, backup: Callable[[], dict] | None = None, app_version: str = "") -> dict:
    applied = _applied(engine)
    pending = [m for m in MIGRATIONS if m[0] not in applied]
    result = {"applied": [], "deferred": [], "backup": None, "unique_biostar_link": "0001" in applied, "duplicates": []}
    if not pending:
        return result
    if backup and _has_data(engine):
        try:
            result["backup"] = backup()
        except Exception as exc:  # a failed backup must not silently allow risky DDL
            raise RuntimeError(f"No se pudo respaldar la base antes de actualizarla: {exc}") from exc
    for version, description, fn in pending:
        try:
            with _transaction(engine) as conn:
                fn(conn)
                conn.execute(text("INSERT INTO schema_migrations (version, description, applied_at, app_version) "
                                  "VALUES (:v, :d, :t, :a)"),
                             {"v": version, "d": description, "t": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f"), "a": app_version})
            result["applied"].append(version)
            LOGGER.info("Migración %s aplicada: %s", version, description)
        except MigrationDeferred as exc:
            result["deferred"].append({"version": version, "reason": str(exc)})
            LOGGER.error("Migración %s pospuesta: %s", version, exc)
        except Exception as exc:
            raise RuntimeError(
                f"Falló la migración {version} ({description}): {exc}. La base quedó sin ese cambio. "
                f"Respaldo previo: {(result['backup'] or {}).get('file', 'no disponible')}."
            ) from exc
    result["unique_biostar_link"] = "0001" in applied or "0001" in result["applied"]
    if not result["unique_biostar_link"]:
        result["duplicates"] = find_duplicate_biostar_links(engine)
    return result


def apply_schema_upgrades(engine: Engine) -> dict:
    """Backward-compatible entry point (no backup); used by tests and tools."""
    from app.db import Base
    from app import models  # noqa: F401
    Base.metadata.create_all(engine, tables=[Base.metadata.tables["schema_migrations"]])
    return run_migrations(engine)

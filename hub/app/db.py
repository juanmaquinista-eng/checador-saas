from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker, DeclarativeBase
from app.config import settings


class Base(DeclarativeBase):
    pass


IS_SQLITE = settings.database_url.startswith("sqlite")
connect_args = {"check_same_thread": False, "timeout": 30} if IS_SQLITE else {}
# 0.7.2: the pool matches the 40 request threads, so a burst of check-ins waits for CPU, never for a connection.
IN_MEMORY = IS_SQLITE and (settings.database_url in ("sqlite://", "sqlite:///:memory:") or "mode=memory" in settings.database_url)
pool_args = {} if IN_MEMORY else {"pool_size": 20, "max_overflow": 30, "pool_timeout": 60}
engine = create_engine(settings.database_url, pool_pre_ping=True, future=True, connect_args=connect_args, **pool_args)


if IS_SQLITE:
    @event.listens_for(engine, "connect")
    def _sqlite_pragmas(dbapi_connection, _record):
        """WAL lets reports read while punches are written; busy_timeout makes writers queue instead of failing."""
        cursor = dbapi_connection.cursor()
        try:
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.execute("PRAGMA synchronous=NORMAL")
            cursor.execute("PRAGMA busy_timeout=30000")
        finally:
            cursor.close()
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()

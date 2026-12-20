from sqlalchemy import create_engine, event
from app.config import settings

engine = create_engine(settings.normalized_database_url, pool_pre_ping=True, pool_size=5, max_overflow=10)

# A saturated request pool must not make Render's health probe wait for a
# connection indefinitely. The probe needs only one read-only DB connection.
if engine.dialect.name == "postgresql":
    health_engine = create_engine(
        engine.url,
        pool_size=1,
        max_overflow=0,
        pool_timeout=1,
        connect_args={"connect_timeout": 2, "options": "-c statement_timeout=1500"},
    )
else:
    health_engine = engine

if engine.dialect.name == "sqlite":
    # Local/test runs only (production is PostgreSQL): the collector's SQL uses NOW().
    @event.listens_for(engine, "connect")
    def _sqlite_now(dbapi_conn, _record):
        from datetime import datetime, timezone
        dbapi_conn.create_function("NOW", 0, lambda: datetime.now(timezone.utc).isoformat(sep=" "))


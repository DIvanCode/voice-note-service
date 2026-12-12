"""PostgreSQL connection and transaction-safe versioned SQL migrations."""
import os
from pathlib import Path
import psycopg
from psycopg.rows import dict_row


def connect():
    db = psycopg.connect(os.environ["DATABASE_URL"], row_factory=dict_row, connect_timeout=5)
    try:
        db.execute("SET statement_timeout = '10s'")
        db.execute("SET TIME ZONE 'UTC'")
        return db
    except Exception:
        db.close()
        raise


def migrate():
    with connect() as db:
        db.execute("SELECT pg_advisory_xact_lock(786542190)")
        db.execute("CREATE TABLE IF NOT EXISTS schema_migrations (version text PRIMARY KEY)")
        applied = {r["version"] for r in db.execute("SELECT version FROM schema_migrations")}
        for path in sorted(Path(__file__).with_name("migrations").glob("*.sql")):
            if path.name not in applied:
                db.execute(path.read_text(encoding="utf-8"))
                db.execute("INSERT INTO schema_migrations(version) VALUES (%s)", (path.name,))

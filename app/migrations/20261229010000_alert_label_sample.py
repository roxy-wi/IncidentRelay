"""Support newest-first label samples on an existing PostgreSQL alert history."""

from contextlib import contextmanager

from app.db import init_database
from app.migrations.introspection import is_postgres


INDEX = "alert_last_seen_id"


def _index_state(db):
    """Resolve the exact index in the schema of the visible alert table."""
    return db.execute_sql(
        """
        SELECT i.indisvalid, quote_ident(n.nspname) || '.' || quote_ident(c.relname)
        FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE i.indrelid = 'alert'::regclass AND c.relname = %s
        """,
        (INDEX,),
    ).fetchone()


@contextmanager
def prepare_upgrade(db):
    """Build outside the migration transaction so ingestion can continue."""
    if not is_postgres(db):
        yield
        return

    # PostgreSQL reports an in-progress concurrent build as invalid too.
    # Do not let a second migration process mistake it for a failed build.
    locked = db.execute_sql(
        "SELECT pg_try_advisory_lock(hashtext(%s))", (INDEX,)
    ).fetchone()[0]
    if not locked:
        raise RuntimeError(f"Another process is building {INDEX}")
    try:
        state = _index_state(db)
        if state and not state[0]:
            db.execute_sql(f"DROP INDEX CONCURRENTLY IF EXISTS {state[1]}")
        db.execute_sql(
            f"CREATE INDEX CONCURRENTLY IF NOT EXISTS {INDEX} "
            "ON alert (last_seen_at DESC, id DESC) INCLUDE (group_id, team_id)"
        )
        yield
    finally:
        db.execute_sql("SELECT pg_advisory_unlock(hashtext(%s))", (INDEX,))


def upgrade():
    """Only mark the migration applied once the index is usable."""
    db = init_database()
    if not is_postgres(db):
        return
    state = _index_state(db)
    if not state or not state[0]:
        raise RuntimeError(f"Missing or invalid PostgreSQL index {INDEX}")


def downgrade():
    """Remove only the PostgreSQL sampling index."""
    db = init_database()
    if is_postgres(db):
        state = _index_state(db)
        if state:
            db.execute_sql(f"DROP INDEX IF EXISTS {state[1]}")

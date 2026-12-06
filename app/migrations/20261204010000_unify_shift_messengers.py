"""Move the Mattermost shift preference into the shared messenger list."""

import json

from peewee import Table

from app.db import init_database
from app.migrations.introspection import column_exists, is_postgres


LEGACY_COLUMN = "notify_oncall_shift_start_mattermost"


def _transfer(db, *, to_list):
    """Move each preference without replacing other messenger selections."""
    users = Table("user", ("id", "shift_messengers", LEGACY_COLUMN)).bind(db)
    legacy = getattr(users, LEGACY_COLUMN)
    base = users.select(users.id, users.shift_messengers, legacy).order_by(users.id).limit(500).tuples()
    query = base
    while batch := list(query):
        for user_id, raw, legacy_enabled in batch:
            methods = json.loads(raw) if raw is not None else None
            if methods is None:
                methods = []
            if not isinstance(methods, list) or not all(isinstance(method, str) for method in methods):
                raise ValueError(f"Invalid shift_messengers for user {user_id}")
            selected = list(dict.fromkeys(method for method in methods if method != "mattermost"))
            if to_list and legacy_enabled:
                selected.append("mattermost")
            changes = {users.shift_messengers: json.dumps(selected)}
            if not to_list:
                changes[legacy] = "mattermost" in methods
            users.update(changes).where(users.id == user_id).execute()
        query = base.where(users.id > batch[-1][0])


def upgrade():
    """Commit the backfill and column removal together."""
    db = init_database()
    with db.atomic():
        if is_postgres(db):
            db.execute_sql('LOCK TABLE "user" IN ACCESS EXCLUSIVE MODE')
        if column_exists(db, "user", LEGACY_COLUMN):
            _transfer(db, to_list=True)
            # Native DROP COLUMN preserves foreign keys referencing the user table on SQLite.
            db.execute_sql(f'ALTER TABLE "user" DROP COLUMN {LEGACY_COLUMN}')


def downgrade():
    """Restore the separate switch from the current selection, including later edits."""
    db = init_database()
    with db.atomic():
        if is_postgres(db):
            db.execute_sql('LOCK TABLE "user" IN ACCESS EXCLUSIVE MODE')
        if not column_exists(db, "user", LEGACY_COLUMN):
            db.execute_sql(f'ALTER TABLE "user" ADD COLUMN {LEGACY_COLUMN} BOOLEAN NOT NULL DEFAULT TRUE')
            _transfer(db, to_list=False)

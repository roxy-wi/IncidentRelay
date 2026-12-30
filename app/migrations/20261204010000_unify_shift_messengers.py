"""Move the Mattermost shift preference into the shared messenger list."""

import json
from contextlib import contextmanager

from peewee import SqliteDatabase, Table
from playhouse.migrate import SqliteMigrator, migrate

from app.db import init_database
from app.migrations.introspection import (
    column_exists,
    ddl_transaction,
    is_mysql,
    is_postgres,
)

LEGACY_COLUMN = "notify_oncall_shift_start_mattermost"


def _needs_sqlite_rebuild(db):
    return isinstance(db, SqliteDatabase) and db.server_version < (3, 35, 0)


@contextmanager
def prepare_upgrade(db):
    """Prevent DROP TABLE from cascading into user memberships during a legacy rebuild."""
    disable_foreign_keys = _needs_sqlite_rebuild(db) and db.foreign_keys
    if disable_foreign_keys:
        if db.connection().in_transaction:
            raise RuntimeError("The SQLite user table rebuild must start outside an existing transaction")
        db.foreign_keys = False
    try:
        yield
    finally:
        if disable_foreign_keys:
            db.foreign_keys = True


def _drop_legacy_column(db):
    if not _needs_sqlite_rebuild(db):
        table = "`user`" if is_mysql(db) else '"user"'
        db.execute_sql(f"ALTER TABLE {table} DROP COLUMN {LEGACY_COLUMN}")
        return

    # Peewee uses this name for its replacement table. Do not overwrite an existing one.
    if db.table_exists("user__tmp__"):
        raise RuntimeError("Cannot rebuild the user table: user__tmp__ already exists")

    # Keep views referencing "user" valid across the swap. Peewee recreates indexes, but not triggers.
    triggers = db.execute_sql("SELECT sql FROM sqlite_master WHERE type='trigger' AND tbl_name='user'").fetchall()
    legacy_alter_table = db.pragma("legacy_alter_table")
    try:
        db.pragma("legacy_alter_table", True)
        migrate(SqliteMigrator(db).drop_column("user", LEGACY_COLUMN, legacy=True))
    finally:
        db.pragma("legacy_alter_table", legacy_alter_table)
    for (sql,) in triggers:
        db.execute_sql(sql)
    violation = db.execute_sql("PRAGMA foreign_key_check").fetchone()
    if violation:
        raise ValueError(f"Foreign key violation after rebuilding the user table: {violation}")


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
    with prepare_upgrade(db), ddl_transaction(db):
        if is_postgres(db):
            db.execute_sql('LOCK TABLE "user" IN ACCESS EXCLUSIVE MODE')
        if column_exists(db, "user", LEGACY_COLUMN):
            _transfer(db, to_list=True)
            _drop_legacy_column(db)


def downgrade():
    """Restore the separate switch from the current selection, including later edits."""
    db = init_database()
    with db.atomic():
        if is_postgres(db):
            db.execute_sql('LOCK TABLE "user" IN ACCESS EXCLUSIVE MODE')
        if not column_exists(db, "user", LEGACY_COLUMN):
            db.execute_sql(f'ALTER TABLE "user" ADD COLUMN {LEGACY_COLUMN} BOOLEAN NOT NULL DEFAULT TRUE')
            _transfer(db, to_list=False)

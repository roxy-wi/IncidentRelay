"""Distinguish a committed MAX link reply from an incoming command."""

from playhouse.migrate import migrate

from app.db import init_database
from app.migrations.introspection import get_columns
from app.modules.db.migrator import get_migrator
from app.modules.db.models import MaxBotUpdate


def upgrade():
    db = init_database()
    table = MaxBotUpdate._meta.table_name
    if "reply_pending" not in {column.name for column in get_columns(db, table)}:
        db.execute_sql(f"ALTER TABLE {table} ADD COLUMN reply_pending BOOLEAN NOT NULL DEFAULT FALSE")


def downgrade():
    db = init_database()
    table = MaxBotUpdate._meta.table_name
    if "reply_pending" in {column.name for column in get_columns(db, table)}:
        migrate(get_migrator(db).drop_column(table, "reply_pending"))

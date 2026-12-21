"""Persist an oversized single-update pause across worker restarts."""

from playhouse.migrate import migrate

from app.db import init_database
from app.migrations.introspection import column_exists
from app.modules.db.migrator import get_migrator
from app.modules.db.models import MaxBotCursor


def upgrade():
    db = init_database()
    table = MaxBotCursor._meta.table_name
    if not column_exists(db, table, "paused_oversize"):
        db.execute_sql(f'ALTER TABLE "{table}" ADD COLUMN paused_oversize BOOLEAN NOT NULL DEFAULT FALSE')


def downgrade():
    db = init_database()
    table = MaxBotCursor._meta.table_name
    if column_exists(db, table, "paused_oversize"):
        migrate(get_migrator(db).drop_column(table, "paused_oversize"))

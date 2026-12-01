"""Distinguish a committed MAX link reply from an incoming command."""

from peewee import BooleanField
from playhouse.migrate import migrate

from app.db import init_database
from app.migrations.introspection import get_columns
from app.modules.db.migrator import get_migrator
from app.modules.db.models import MaxBotUpdate


def upgrade():
    db = init_database()
    table = MaxBotUpdate._meta.table_name
    if "reply_pending" not in {column.name for column in get_columns(db, table)}:
        migrate(get_migrator(db).add_column(table, "reply_pending", BooleanField(default=False)))


def downgrade():
    db = init_database()
    table = MaxBotUpdate._meta.table_name
    if "reply_pending" in {column.name for column in get_columns(db, table)}:
        migrate(get_migrator(db).drop_column(table, "reply_pending"))

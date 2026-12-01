"""Distinguish an undisclosed MAX author from the assigned system admin."""

from peewee import BooleanField
from playhouse.migrate import migrate

from app.db import init_database
from app.migrations.introspection import get_columns
from app.modules.db.migrator import get_migrator
from app.modules.db.models import AlertComment


def upgrade():
    db = init_database()
    table = AlertComment._meta.table_name
    if "author_is_fallback" not in {column.name for column in get_columns(db, table)}:
        migrate(get_migrator(db).add_column(table, "author_is_fallback", BooleanField(default=False)))


def downgrade():
    db = init_database()
    table = AlertComment._meta.table_name
    if "author_is_fallback" in {column.name for column in get_columns(db, table)}:
        migrate(get_migrator(db).drop_column(table, "author_is_fallback"))

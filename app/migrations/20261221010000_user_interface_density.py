"""Store the optional table density without rewriting existing accounts."""

from peewee import CharField, SqliteDatabase
from playhouse.migrate import migrate

from app.db import init_database
from app.migrations.introspection import column_exists
from app.modules.db.migrator import get_migrator
from app.modules.db.models import User


def upgrade() -> None:
    """Keep the former spacing for all existing accounts."""
    db = init_database()
    table = User._meta.table_name
    if not column_exists(db, table, "interface_density"):
        field = CharField(null=True, max_length=16)
        migrate(get_migrator(db).add_column(table, "interface_density", field))


def downgrade() -> None:
    """Avoid rebuilding the user table on SQLite without DROP COLUMN."""
    db = init_database()
    table = User._meta.table_name
    if not column_exists(db, table, "interface_density"):
        return
    if isinstance(db, SqliteDatabase) and db.server_version < (3, 35, 0):
        User.update(interface_density=None).bind(db).execute()
        return
    migrate(get_migrator(db).drop_column(table, "interface_density"))

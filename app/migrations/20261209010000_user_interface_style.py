"""Store the optional interface style independently of the color mode."""

from peewee import CharField, SqliteDatabase
from playhouse.migrate import migrate

from app.db import init_database
from app.migrations.introspection import column_exists
from app.modules.db.migrator import get_migrator
from app.modules.db.models import User


def upgrade() -> None:
    """Keep existing accounts on the classic interface."""
    db = init_database()
    table = User._meta.table_name
    if not column_exists(db, table, "interface_style"):
        field = CharField(null=True, max_length=32)
        migrate(get_migrator(db).add_column(table, "interface_style", field))


def downgrade() -> None:
    """Remove only the interface style preference."""
    db = init_database()
    table = User._meta.table_name
    if not column_exists(db, table, "interface_style"):
        return
    if isinstance(db, SqliteDatabase) and db.server_version < (3, 35, 0):
        # A table rebuild can cascade to memberships. Older releases ignore this
        # nullable column, and a subsequent upgrade can reuse it.
        User.update(interface_style=None).bind(db).execute()
        return
    migrate(get_migrator(db).drop_column(table, "interface_style"))

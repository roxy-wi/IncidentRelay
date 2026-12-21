"""Store the default interface style for each access group."""

from peewee import SqliteDatabase

from app.db import init_database
from app.migrations.introspection import column_exists


def upgrade():
    """Leave existing groups on the application default."""
    db = init_database()
    if not column_exists(db, "oncall_group", "default_interface_style"):
        db.execute_sql("ALTER TABLE oncall_group ADD COLUMN default_interface_style VARCHAR(32)")


def downgrade():
    """Clear the preference without rebuilding groups on older SQLite versions."""
    db = init_database()
    if column_exists(db, "oncall_group", "default_interface_style"):
        if isinstance(db, SqliteDatabase) and db.server_version < (3, 35, 0):
            db.execute_sql("UPDATE oncall_group SET default_interface_style = NULL")
        else:
            db.execute_sql("ALTER TABLE oncall_group DROP COLUMN default_interface_style")

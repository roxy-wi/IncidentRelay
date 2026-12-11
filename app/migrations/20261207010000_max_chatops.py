"""MAX identity, durable update inbox and shared bot polling cursors."""

from peewee import CharField, DateTimeField
from playhouse.migrate import migrate

from app.db import init_database
from app.migrations.introspection import get_columns, get_indexes
from app.modules.db.migrator import get_migrator
from app.modules.db.models import MaxBotCursor, MaxBotUpdate, User


def upgrade():
    db = init_database()
    table = User._meta.table_name
    if "max_chatops_user_id" not in {column.name for column in get_columns(db, table)}:
        migrate(get_migrator(db).add_column(table, "max_chatops_user_id", CharField(null=True, unique=True)))
    for name, field in (("max_link_token_hash", CharField(null=True)), ("max_link_expires_at", DateTimeField(null=True))):
        if name not in {column.name for column in get_columns(db, table)}:
            migrate(get_migrator(db).add_column(table, name, field))
    db.create_tables([MaxBotCursor, MaxBotUpdate], safe=True)


def downgrade():
    db = init_database()
    db.drop_tables([MaxBotUpdate, MaxBotCursor], safe=True)
    table = User._meta.table_name
    # SQLite's native DROP COLUMN refuses columns still referenced by an
    # explicit unique index. Remove only this migration's identity index.
    for index in get_indexes(db, table):
        if list(index.columns) == ["max_chatops_user_id"]:
            migrate(get_migrator(db).drop_index(table, index.name))
    for name in ("max_chatops_user_id", "max_link_token_hash", "max_link_expires_at"):
        if name in {column.name for column in get_columns(db, table)}:
            migrate(get_migrator(db).drop_column(table, name))

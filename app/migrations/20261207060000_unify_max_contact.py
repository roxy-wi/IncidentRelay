"""Use the delivery address as the MAX identity after verified linking."""

from peewee import BooleanField, CharField, SqliteDatabase, Table
from playhouse.migrate import migrate

from app.db import init_database
from app.migrations.introspection import column_exists, get_indexes
from app.modules.db.migrator import get_migrator


users = Table("user", ("max_user_id", "max_chatops_user_id", "max_user_verified"))


def _retire_column(db, name):
    migrator = get_migrator(db)
    for index in get_indexes(db, "user"):
        if name in index.columns:
            migrate(migrator.drop_index("user", index.name))
    if isinstance(db, SqliteDatabase) and db.server_version < (3, 35, 0):
        # A table rebuild can cascade into memberships. Leave an empty unused
        # column on SQLite versions that cannot drop it in place.
        users.update({getattr(users, name): None}).execute(db)
    else:
        migrate(migrator.drop_column("user", name))


def upgrade():
    db = init_database()
    migrator = get_migrator(db)
    if not column_exists(db, "user", "max_user_verified"):
        migrate(migrator.add_column("user", "max_user_verified", BooleanField(null=True)))
    if not any(
        list(index.columns) == ["max_user_id", "max_user_verified"] and index.unique
        for index in get_indexes(db, "user")
    ):
        migrate(migrator.add_index("user", ("max_user_id", "max_user_verified"), True))
    if column_exists(db, "user", "max_chatops_user_id"):
        # A verified binding wins over a different, unverified delivery address.
        users.update(max_user_id=users.max_chatops_user_id, max_user_verified=True).where(
            users.max_chatops_user_id.is_null(False)
        ).execute(db)
        _retire_column(db, "max_chatops_user_id")


def downgrade():
    db = init_database()
    migrator = get_migrator(db)
    if not column_exists(db, "user", "max_chatops_user_id"):
        migrate(migrator.add_column("user", "max_chatops_user_id", CharField(null=True)))
    if not any(list(i.columns) == ["max_chatops_user_id"] and i.unique for i in get_indexes(db, "user")):
        migrate(migrator.add_index("user", ("max_chatops_user_id",), True))
    if column_exists(db, "user", "max_user_verified"):
        users.update(max_chatops_user_id=users.max_user_id).where(users.max_user_verified == True).execute(db)
        _retire_column(db, "max_user_verified")

"""Opt-in MAX channel comments, durable delivery and source attribution."""

from peewee import CharField
from playhouse.migrate import migrate

from app.db import init_database
from app.migrations.introspection import get_columns
from app.modules.db.migrator import get_migrator
from app.modules.db.models import AlertComment, MaxCommentDelivery


def upgrade():
    db = init_database()
    table = AlertComment._meta.table_name
    if "source" not in {column.name for column in get_columns(db, table)}:
        migrate(get_migrator(db).add_column(table, "source", CharField(default="web", max_length=16)))
    db.create_tables([MaxCommentDelivery], safe=True)


def downgrade():
    db = init_database()
    db.drop_tables([MaxCommentDelivery], safe=True)
    table = AlertComment._meta.table_name
    if "source" in {column.name for column in get_columns(db, table)}:
        migrate(get_migrator(db).drop_column(table, "source"))

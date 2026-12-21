"""Keep authenticated polling provenance separate from untrusted update JSON."""

from playhouse.migrate import migrate

from app.db import init_database
from app.migrations.introspection import get_columns
from app.modules.db.migrator import get_migrator
from app.modules.db.models import MaxBotUpdate


def upgrade():
    db = init_database()
    table = MaxBotUpdate._meta.table_name
    if "ingestion_source" not in {column.name for column in get_columns(db, table)}:
        db.execute_sql(f"ALTER TABLE {table} ADD COLUMN ingestion_source VARCHAR(16) NOT NULL DEFAULT 'webhook'")


def downgrade():
    db = init_database()
    table = MaxBotUpdate._meta.table_name
    if "ingestion_source" in {column.name for column in get_columns(db, table)}:
        migrate(get_migrator(db).drop_column(table, "ingestion_source"))

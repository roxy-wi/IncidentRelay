"""Index team names within each group for alert label routing."""

from playhouse.migrate import migrate

from app.db import init_database
from app.migrations.introspection import index_exists
from app.modules.db.migrator import get_migrator


def upgrade():
    """Add the lookup index to existing team catalogs."""
    db = init_database()
    if not index_exists(db, "team", "team_group_id_name"):
        migrate(get_migrator(db).add_index("team", ("group_id", "name")))


def downgrade():
    """Remove the lookup index."""
    db = init_database()
    if index_exists(db, "team", "team_group_id_name"):
        migrate(get_migrator(db).drop_index("team", "team_group_id_name"))

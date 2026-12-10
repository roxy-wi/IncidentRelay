"""Store the optional incident coordinator team imported for a service."""

from app.db import init_database
from app.migrations.introspection import is_postgres
from app.modules.db.models import CmdbCoordinatorTeam


def upgrade():
    """Existing services continue to inherit their configured coordinator."""
    init_database().create_tables([CmdbCoordinatorTeam], safe=True)


def downgrade():
    """Protect imported assignments when rolling back."""
    db = init_database()
    with db.atomic():
        if is_postgres(db):
            db.execute_sql("LOCK TABLE cmdb_coordinator_team IN ACCESS EXCLUSIVE MODE")
        if CmdbCoordinatorTeam.select().exists():
            raise RuntimeError("Downgrade would discard imported coordinator teams")
        db.drop_tables([CmdbCoordinatorTeam])

"""Create the installation-wide settings singleton."""

from app.db import init_database
from app.migrations.introspection import ddl_transaction
from app.modules.db.models import SystemSettings


def upgrade():
    """Start with Change intake disabled and background processing enabled."""
    with ddl_transaction(init_database()):
        SystemSettings.create_table(safe=True)
        SystemSettings.insert(id=1).on_conflict_ignore().execute()


def downgrade():
    """Remove system settings when rolling back this migration."""
    SystemSettings.drop_table(safe=True)

"""Preserve source Incidents and their canonical merge destinations."""

from app.db import init_database
from app.modules.db.models import IncidentMerge


def upgrade():
    init_database().create_tables([IncidentMerge], safe=True)


def downgrade():
    db = init_database()
    if db.table_exists(IncidentMerge) and IncidentMerge.select().exists():
        raise RuntimeError("Restore the pre-merge backup to roll back Incident merges")
    db.drop_tables([IncidentMerge], safe=True)

"""Store incident proposals without declaring historical incidents."""

from app.db import init_database
from app.modules.db.models import IncidentDraft


def upgrade():
    init_database().create_tables([IncidentDraft], safe=True)


def downgrade():
    db = init_database()
    if db.table_exists(IncidentDraft) and IncidentDraft.select().exists():
        raise RuntimeError("Cannot drop stored Incident drafts")
    db.drop_tables([IncidentDraft], safe=True)

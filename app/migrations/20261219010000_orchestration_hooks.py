"""Schedule opted-in actions for new and updated AlertGroups."""

from app.db import init_database
from app.modules.db.models import OrchestrationHook


def upgrade():
    init_database().create_tables([OrchestrationHook], safe=True)


def downgrade():
    db = init_database()
    if db.table_exists(OrchestrationHook._meta.table_name) and OrchestrationHook.select().exists():
        raise RuntimeError("Cannot drop stored orchestration hooks")
    db.drop_tables([OrchestrationHook], safe=True)

"""Add optional coordinator settings and preserve the duty selected at declaration."""

from app.db import init_database
from app.migrations.introspection import column_exists, ddl_transaction, is_postgres
from app.modules.db.models import AlertGroupCoordinator, CoordinatorSetting


def upgrade():
    """Leave existing settings, alert groups and incident snapshots empty."""
    db = init_database()
    with ddl_transaction(db):
        db.create_tables([CoordinatorSetting, AlertGroupCoordinator], safe=True)
        if not column_exists(db, "incident", "coordinator"):
            db.execute_sql("ALTER TABLE incident ADD COLUMN coordinator TEXT")


def downgrade():
    """Refuse to discard configured duties or historical assignments."""
    db = init_database()
    with db.atomic():
        if is_postgres(db):
            db.execute_sql("LOCK TABLE coordinator_setting, alert_group_coordinator, incident IN ACCESS EXCLUSIVE MODE")
        for table, condition in (("coordinator_setting", "1=1"),
                                 ("alert_group_coordinator", "1=1"),
                                 ("incident", "coordinator IS NOT NULL")):
            if db.execute_sql(f"SELECT 1 FROM {table} WHERE {condition} LIMIT 1").fetchone():
                raise RuntimeError("Downgrade would discard incident coordinator data")
        db.execute_sql("ALTER TABLE incident DROP COLUMN coordinator")
        db.drop_tables([CoordinatorSetting, AlertGroupCoordinator])

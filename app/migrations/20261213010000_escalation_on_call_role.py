"""Support escalation to a team duty and retain the recipients of the active step."""

from app.db import init_database
from app.migrations.introspection import column_exists, ddl_transaction, is_postgres


def upgrade():
    """Leave existing policies and alert assignments unchanged."""
    db = init_database()
    with ddl_transaction(db):
        if not column_exists(db, "escalation_policy_rule", "target_on_call_role"):
            db.execute_sql(
                "ALTER TABLE escalation_policy_rule ADD COLUMN target_on_call_role VARCHAR(64)"
            )
        if not column_exists(db, "alert_group", "escalation_recipient_ids"):
            db.execute_sql("ALTER TABLE alert_group ADD COLUMN escalation_recipient_ids TEXT")


def downgrade():
    """Refuse to discard role targets or pending recipient snapshots."""
    db = init_database()
    with ddl_transaction(db):
        if is_postgres(db):
            db.execute_sql("LOCK TABLE escalation_policy_rule, alert_group IN ACCESS EXCLUSIVE MODE")
        if db.execute_sql(
            "SELECT 1 FROM escalation_policy_rule WHERE target_type = 'on_call_role' LIMIT 1"
        ).fetchone() or db.execute_sql(
            "SELECT 1 FROM alert_group WHERE escalation_recipient_ids IS NOT NULL LIMIT 1"
        ).fetchone():
            raise RuntimeError("Downgrade would discard on-call escalation data")
        db.execute_sql("ALTER TABLE alert_group DROP COLUMN escalation_recipient_ids")
        db.execute_sql("ALTER TABLE escalation_policy_rule DROP COLUMN target_on_call_role")

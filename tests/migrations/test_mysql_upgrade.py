"""Exercise additive migrations skipped when bootstrap creates current models."""

from importlib import import_module

import pytest
from peewee import MySQLDatabase

from app.migrations.introspection import column_exists
from app.modules.db.models import (
    AlertGroup,
    ChangeAlertGroupCorrelation,
    ChangeEvent,
    ChangeJob,
    EscalationPolicyRule,
    NotificationTemplate,
    Service,
)
from tests.factories import create_group, create_service, create_team
from tests.migrations.schema import migration_schema


def test_mysql_upgrade_from_legacy_columns(db, monkeypatch):
    """Run each upgrade inside the runner's transaction, including a retry."""
    if not isinstance(db, MySQLDatabase):
        pytest.skip("MySQL DDL and job upsert regression")

    models = [
        AlertGroup, ChangeAlertGroupCorrelation, ChangeEvent, ChangeJob,
        EscalationPolicyRule, NotificationTemplate,
    ]
    with migration_schema(db, models):
        service = create_service(create_team(create_group()))
        db.execute_sql(
            "ALTER TABLE service DROP COLUMN change_correlation_enabled, "
            "DROP COLUMN change_correlation_exclusions"
        )
        db.execute_sql("ALTER TABLE escalation_policy_rule DROP COLUMN target_on_call_role")
        db.execute_sql("ALTER TABLE alert_group DROP COLUMN escalation_recipient_ids")
        db.execute_sql("CREATE TABLE service_event (id INT PRIMARY KEY, service_id INT)")
        db.execute_sql("CREATE TABLE notificationchannel (id INT PRIMARY KEY)")
        db.execute_sql("INSERT INTO service_event VALUES (1, %s)", (service.id,))

        for name in (
            "20261103010000_change_correlations",
            "20261104020000_change_service_timeline",
            "20261130010000_notification_templates",
            "20261213010000_escalation_on_call_role",
        ):
            migration = import_module("app.migrations." + name)
            if name.endswith("_change_service_timeline"):
                def fail_request(*args):
                    raise RuntimeError("interrupted after DDL")

                with monkeypatch.context() as patch:
                    patch.setattr(migration.changes_repo, "request_job", fail_request)
                    with pytest.raises(RuntimeError, match="interrupted after DDL"), db.atomic():
                        migration.upgrade()
                assert column_exists(db, "service_event", "change_event_id")
                assert not ChangeJob.select().exists()
            for _ in range(2):
                with db.atomic():
                    migration.upgrade()

        restored = Service.get_by_id(service.id)
        assert not restored.change_correlation_enabled
        assert restored.change_correlation_exclusions == []
        assert column_exists(db, "alert_group", "escalation_recipient_ids")
        assert column_exists(db, "escalation_policy_rule", "target_on_call_role")
        rows = db.execute_sql("SELECT service_id, change_event_id FROM service_event").fetchall()
        assert list(rows) == [(service.id, None)]
        for table, column, target in (
            ("service_event", "change_event_id", "change_event"),
            ("notificationchannel", "template_id", "notification_template"),
        ):
            assert any(fk.column == column and fk.dest_table == target for fk in db.get_foreign_keys(table))
        assert ChangeJob.get(ChangeJob.job_type == "discover_graph").requested_generation == 1

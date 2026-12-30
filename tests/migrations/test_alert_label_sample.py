"""Check the PostgreSQL-only recency index after the full migration chain."""

import importlib

import pytest
from peewee import PostgresqlDatabase

from app.migrations.introspection import index_exists
from app.modules.db.models import Alert
from tests.alerts.test_alert_search import add_alert, make_group


def test_label_sample_index_upgrade_retry_and_rollback(db):
    migration = importlib.import_module(
        "app.migrations.20261229010000_alert_label_sample"
    )
    postgres = isinstance(db, PostgresqlDatabase)
    assert index_exists(db, "alert", migration.INDEX) == postgres
    child = add_alert(make_group(), labels={"env": "before"})
    migration.downgrade()
    assert not index_exists(db, "alert", migration.INDEX)
    if postgres:
        with pytest.raises(RuntimeError, match="Missing or invalid"):
            migration.upgrade()
    for _ in range(2):
        with migration.prepare_upgrade(db), db.atomic():
            migration.upgrade()
        assert index_exists(db, "alert", migration.INDEX) == postgres
        assert Alert.get_by_id(child.id).labels == {"env": "before"}

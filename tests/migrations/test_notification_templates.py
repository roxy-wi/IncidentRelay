from importlib import import_module

import pytest
from peewee import SqliteDatabase

from app.migrations.introspection import column_exists, is_postgres
from app.modules.db.models import NotificationChannel, NotificationTemplate
from tests.factories import create_channel, create_group, create_team


def test_upgrade_existing_channel_and_repeat_without_rewriting_config(db):
    migration = import_module("app.migrations.20261130010000_notification_templates")
    tenant = create_group()
    team = create_team(tenant)
    config = {"html_template": "<h1>{title}</h1>"}
    channel = create_channel(tenant, team, channel_type="email", config=config)
    migration.downgrade()
    try:
        assert column_exists(db, NotificationChannel._meta.table_name, "template_id") == (not is_postgres(db))
        migration.upgrade()
        migration.upgrade()
        stored = NotificationChannel.get_by_id(channel.id)
        assert stored.config == config and stored.template_id is None
        NotificationTemplate.create(team=team, name="Shared", kind="message", body="{{ title }}")
        with pytest.raises(RuntimeError, match="before downgrading"):
            migration.downgrade()
    finally:
        migration.upgrade()


def test_existing_sqlite_schema_gains_nullable_restricted_reference(tmp_path, monkeypatch):
    migration = import_module("app.migrations.20261130010000_notification_templates")
    db = SqliteDatabase(tmp_path / "pre-templates.db", pragmas={"foreign_keys": 1})
    monkeypatch.setattr(migration, "init_database", lambda: db)
    with db, db.bind_ctx([NotificationTemplate], bind_refs=False, bind_backrefs=False):
        db.execute_sql("CREATE TABLE team (id INTEGER PRIMARY KEY)")
        db.execute_sql("INSERT INTO team VALUES (1)")
        db.execute_sql("CREATE TABLE notificationchannel (id INTEGER PRIMARY KEY, name TEXT)")
        db.execute_sql("INSERT INTO notificationchannel VALUES (7, 'existing')")
        migration.upgrade()
        migration.upgrade()
        assert db.execute_sql("SELECT name, template_id FROM notificationchannel WHERE id=7").fetchone() == (
            "existing",
            None,
        )
        refs = db.get_foreign_keys("notificationchannel")
        assert any(ref.column == "template_id" and ref.dest_table == "notification_template" for ref in refs)

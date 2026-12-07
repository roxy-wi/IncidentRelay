import json
from importlib import import_module

import pytest
from peewee import SqliteDatabase

from app.db import database_proxy
from app.migrations.introspection import column_exists
from app.modules.db.migrations import MigrationError, apply_migration
from app.modules.db.models import Migration, User, UserGroup
from tests.factories import create_group, create_user


migration = import_module("app.migrations.20261204010000_unify_shift_messengers")
legacy = "notify_oncall_shift_start_mattermost"


def test_shift_preferences_migrate_and_roll_back_without_losing_user_choices(db):
    group = create_group()
    cases = [
        (None, True, ["mattermost"]),
        (None, False, []),
        (["telegram", "slack", "max"], True, ["telegram", "slack", "max", "mattermost"]),
        (["mattermost", "max", "max"], False, ["max"]),
        (["mattermost", "mattermost"], True, ["mattermost"]),
    ]
    users = [create_user(group=group) for _ in cases]
    memberships = [m.id for m in UserGroup.select().where(UserGroup.group == group)]
    User.update(deleted=True).where(User.id == users[-1].id).execute()
    param = db.param
    with migration.prepare_upgrade(db), db.atomic() as tx:
        db.execute_sql(f'ALTER TABLE "user" ADD COLUMN {legacy} BOOLEAN NOT NULL DEFAULT TRUE')
        for user, (methods, enabled, _) in zip(users, cases, strict=True):
            db.execute_sql(f'UPDATE "user" SET shift_messengers = {param}, {legacy} = {param} WHERE id = {param}',
                           (json.dumps(methods) if methods is not None else None, enabled, user.id))

        migration.upgrade()
        assert not column_exists(db, "user", legacy)
        for user, (_, _, wanted) in zip(users, cases, strict=True):
            assert User.get_by_id(user.id).shift_messengers == wanted
        assert UserGroup.select().where(UserGroup.id.in_(memberships)).count() == len(users)

        # A later profile edit must survive both a repeated upgrade and a downgrade.
        User.update(shift_messengers=["slack"]).where(User.id == users[0].id).execute()
        migration.upgrade()
        assert User.get_by_id(users[0].id).shift_messengers == ["slack"]
        migration.downgrade()
        migration.downgrade()
        for user, wanted in zip(users, [["slack"]] + [case[2] for case in cases[1:]], strict=True):
            methods, enabled = db.execute_sql(
                f'SELECT shift_messengers, {legacy} FROM "user" WHERE id = {param}', (user.id,)
            ).fetchone()
            assert bool(enabled) == ("mattermost" in wanted)
            assert json.loads(methods) == [m for m in wanted if m != "mattermost"]
        migration.upgrade()
        assert User.get_by_id(users[0].id).shift_messengers == ["slack"]
        tx.rollback()


def test_invalid_list_in_later_batch_rolls_back_and_can_be_retried(db):
    with migration.prepare_upgrade(db), db.atomic() as tx:
        first = create_user()
        for start in range(0, 500, 25):
            User.insert_many([{"username": f"shift-user-{i}"} for i in range(start, start + 25)]).execute()
        invalid = create_user()
        db.execute_sql(f'ALTER TABLE "user" ADD COLUMN {legacy} BOOLEAN NOT NULL DEFAULT TRUE')
        User.update(shift_messengers=["telegram"]).where(User.id == first.id).execute()
        User.update(shift_messengers={"invalid": True}).where(User.id == invalid.id).execute()
        with pytest.raises(ValueError, match="Invalid shift_messengers"):
            migration.upgrade()
        assert column_exists(db, "user", legacy)
        assert User.get_by_id(first.id).shift_messengers == ["telegram"]
        User.update(shift_messengers=[]).where(User.id == invalid.id).execute()
        migration.upgrade()
        assert not column_exists(db, "user", legacy)
        assert User.get_by_id(first.id).shift_messengers == ["telegram", "mattermost"]
        assert User.get_by_id(invalid.id).shift_messengers == ["mattermost"]
        tx.rollback()


def test_legacy_sqlite_runner_preserves_references_and_retries_atomically(monkeypatch):
    db = SqliteDatabase(":memory:", pragmas={"foreign_keys": 1})
    monkeypatch.setattr(db, "server_version", (3, 34, 1))
    monkeypatch.setattr(database_proxy, "obj", db)
    with db.connection_context():
        db.execute_sql('CREATE TABLE "user" (id INTEGER PRIMARY KEY, username TEXT, '
                       f'shift_messengers TEXT, {legacy} BOOLEAN)')
        db.execute_sql('CREATE UNIQUE INDEX user_username ON "user"(username)')
        db.execute_sql('CREATE VIEW usernames AS SELECT username FROM "user"')
        db.execute_sql('CREATE TABLE membership (user_id INTEGER REFERENCES "user"(id) ON DELETE CASCADE)')
        db.execute_sql('CREATE TABLE renamed (name TEXT)')
        db.execute_sql('CREATE TRIGGER rename_user AFTER UPDATE OF username ON "user" '
                       'BEGIN INSERT INTO renamed VALUES (NEW.username); END')
        db.execute_sql('INSERT INTO "user" VALUES (17, ?, ?, 1)', ("alice", '["slack"]'))
        db.execute_sql("INSERT INTO membership VALUES (17)")

        # Fail after the rebuild, when the runner tries to record the migration.
        with monkeypatch.context() as patch:
            def fail_record(**kwargs):
                raise RuntimeError("cannot record migration")

            patch.setattr(Migration, "create", fail_record)
            with pytest.raises(MigrationError, match="cannot record migration"):
                apply_migration(migration.__file__)
        assert db.foreign_keys == 1
        assert db.pragma("legacy_alter_table") == 0
        assert column_exists(db, "user", legacy)
        assert db.execute_sql('SELECT shift_messengers FROM "user"').fetchone() == ('["slack"]',)
        assert not Migration.select().exists()

        apply_migration(migration.__file__)
        apply_migration(migration.__file__)
        assert db.foreign_keys == 1
        assert db.pragma("legacy_alter_table") == 0
        assert not column_exists(db, "user", legacy)
        assert json.loads(db.execute_sql('SELECT shift_messengers FROM "user" WHERE id=17').fetchone()[0]) == [
            "slack", "mattermost",
        ]
        assert db.execute_sql("SELECT user_id FROM membership").fetchall() == [(17,)]
        assert db.execute_sql("PRAGMA foreign_key_check").fetchall() == []
        assert any(index.name == "user_username" and index.unique for index in db.get_indexes("user"))
        db.execute_sql('UPDATE "user" SET username=? WHERE id=17', ("alice2",))
        assert db.execute_sql("SELECT username FROM usernames").fetchall() == [("alice2",)]
        assert db.execute_sql("SELECT name FROM renamed").fetchall() == [("alice2",)]
        assert Migration.select().count() == 1

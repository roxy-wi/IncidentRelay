from importlib import import_module

from peewee import SqliteDatabase


def test_verified_identity_wins_without_promoting_shared_delivery_addresses(monkeypatch):
    migration = import_module("app.migrations.20261207060000_unify_max_contact")
    db = SqliteDatabase(":memory:")
    monkeypatch.setattr(migration, "init_database", lambda: db)
    with db:
        db.execute_sql('CREATE TABLE "user" (id INTEGER PRIMARY KEY, max_user_id TEXT, max_chatops_user_id TEXT)')
        db.execute_sql('CREATE UNIQUE INDEX verified_old ON "user" (max_chatops_user_id)')
        db.execute_sql("""INSERT INTO "user" VALUES
            (1, '10', '20'), (2, '10', NULL), (3, '10', NULL), (4, NULL, '30')""")
        migration.upgrade()
        migration.upgrade()
        assert db.execute_sql(
            'SELECT max_user_id, max_user_verified FROM "user" ORDER BY id'
        ).fetchall() == [("20", True), ("10", None), ("10", None), ("30", True)]
        migration.downgrade()
        assert db.execute_sql(
            'SELECT max_chatops_user_id FROM "user" ORDER BY id'
        ).fetchall() == [("20",), (None,), (None,), ("30",)]

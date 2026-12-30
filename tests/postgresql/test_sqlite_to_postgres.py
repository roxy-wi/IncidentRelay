"""Exercise the operator's migration command against a real PostgreSQL database."""

import os
import sqlite3
import subprocess
import sys
import uuid
from contextlib import closing
from pathlib import Path

import pytest
from peewee import PostgresqlDatabase, SqliteDatabase

from app.modules.db.models import AlertGroup, AlertGroupEpisode, Group, IncidentDraft, Team, User
from app.settings import Config


ROOT = Path(__file__).resolve().parents[2]
pytestmark = pytest.mark.postgresql


@pytest.fixture
def destination(db):
    name = "ir_transfer_" + uuid.uuid4().hex
    db.execute_sql(f'CREATE DATABASE "{name}"')
    target = PostgresqlDatabase(
        name, user=Config.DB_USER, password=Config.DB_PASSWORD,
        host=Config.DB_HOST, port=Config.DB_PORT or 5432,
    )
    try:
        yield target
    finally:
        if not target.is_closed():
            target.close()
        db.execute_sql(f'DROP DATABASE "{name}"')


def run_python(*args, backend, database):
    return subprocess.run(
        [sys.executable, *args], cwd=ROOT, text=True, capture_output=True,
        env={**os.environ, "INCIDENTRELAY__DATABASE__TYPE": backend,
             "INCIDENTRELAY__DATABASE__NAME": str(database)},
        check=False,
    )


@pytest.fixture
def source(tmp_path):
    path = tmp_path / "ir source.db"
    setup = run_python("manage.py", "migrate", backend="sqlite", database=path)
    assert setup.returncode == 0, setup.stderr
    return path


def test_transfer_preserves_data_and_rolls_back_on_invalid_reference(source, destination):
    title = "Сбой\tAPI\r\n" + r"\N"
    sqlite = SqliteDatabase(source)
    models = [AlertGroup, AlertGroupEpisode, Group, User]
    with sqlite, sqlite.bind_ctx(models, bind_refs=False, bind_backrefs=False):
        User.create(username="compact", interface_density="compact")
        User.create(username="default")
        for index in range(300):
            Group.create(slug=f"group-{index}", name=f"Group {index}")
        group = AlertGroup.create(id=42, source="test", group_key_hash="hash", group_key="key",
                                  title=title, severity="", acknowledged_at=None, silenced=True)
        episode = AlertGroupEpisode.create(id=7, alert_group=group, ordinal=1)
        # An old SQLite installation with FK enforcement off can contain dangling IDs.
        AlertGroup.update(current_episode=999).where(AlertGroup.id == group.id).execute()

    def transfer():
        return run_python("tools/migrate_sqlite_to_postgres.py", str(source),
                          backend="postgresql", database=destination.database)

    failed = transfer()
    assert failed.returncode != 0 and "FOREIGN_KEY_VIOLATION" in failed.stderr
    assert destination.get_tables() == []
    assert destination.execute_sql("SELECT to_regclass('alert_last_seen_id')").fetchone() == (None,)
    with closing(sqlite3.connect(source)) as repair, repair:
        repair.execute("UPDATE alert_group SET current_episode_id = ? WHERE id = 42", (episode.id,))

    copied = transfer()
    assert copied.returncode == 0, copied.stderr
    assert copied.stdout.strip() == "Migration complete."
    assert destination.execute_sql("""
        SELECT indisvalid FROM pg_index
        WHERE indrelid = 'alert'::regclass AND indexrelid = 'alert_last_seen_id'::regclass
    """).fetchone() == (True,)
    with destination.bind_ctx([User], bind_refs=False, bind_backrefs=False):
        assert User.get(User.username == "compact").interface_density == "compact"
        assert User.get(User.username == "default").interface_density is None
    assert destination.execute_sql("SELECT count(*) FROM oncall_group").fetchone() == (300,)
    assert destination.execute_sql("""
        SELECT g.title, g.severity, g.acknowledged_at, g.silenced, e.alert_group_id, e.uid::text
        FROM alert_group g JOIN alert_group_episode e ON g.current_episode_id = e.id
        WHERE g.id = 42
    """).fetchone() == (title, "", None, True, 42, str(episode.uid))
    assert destination.execute_sql(
        "SELECT nextval(pg_get_serial_sequence('alert_group', 'id'))"
    ).fetchone() == (43,)
    assert destination.execute_sql(
        "SELECT nextval(pg_get_serial_sequence('team', 'id'))"
    ).fetchone() == (1,)

    repeated = transfer()
    assert repeated.returncode != 0 and "not empty" in repeated.stderr
    assert destination.execute_sql("SELECT count(*) FROM alert_group").fetchone() == (1,)


def test_transfer_preserves_incident_draft_uuid_and_advances_team_sequence(source, destination):
    sqlite = SqliteDatabase(source)
    models = [Group, Team, AlertGroup, AlertGroupEpisode, IncidentDraft]
    with sqlite, sqlite.bind_ctx(models, bind_refs=False, bind_backrefs=False):
        owner = Group.create(slug="operations", name="Operations")
        team = Team.create(id=27, group=owner, slug="database", name="Database")
        group = AlertGroup.create(source="test", group_key_hash="hash", group_key="key",
                                  title="Replication delay", severity="critical", team=team)
        episode = AlertGroupEpisode.create(alert_group=group, ordinal=1)
        draft = IncidentDraft.create(
            alert_group=group, episode_id=episode.id, owner_group=owner, team=team,
            title=group.title, priority_slug="p1", origin={"source": "orchestration"},
        )

    result = run_python("tools/migrate_sqlite_to_postgres.py", str(source),
                        backend="postgresql", database=destination.database)

    assert result.returncode == 0, result.stderr
    assert destination.execute_sql(
        "SELECT id::text, alert_group_id, episode_id, team_id, state FROM incident_draft"
    ).fetchall() == [(str(draft.id), group.id, episode.id, team.id, "pending")]
    assert destination.execute_sql(
        "SELECT nextval(pg_get_serial_sequence('team', 'id'))"
    ).fetchone() == (28,)


def test_connection_options_select_postgres_with_sqlite_config(tmp_path, source, destination, monkeypatch):
    with closing(sqlite3.connect(source)) as connection, connection:
        migration_count = connection.execute("SELECT count(*) FROM migration").fetchone()

    # Force the CLI to supply each setting, including overriding a mounted secret.
    with monkeypatch.context() as env:
        env.setenv("INCIDENTRELAY__DATABASE__HOST", "wrong-host.invalid")
        env.setenv("INCIDENTRELAY__DATABASE__PORT", "1")
        env.setenv("INCIDENTRELAY__DATABASE__USER", "wrong-user")
        env.delenv("INCIDENTRELAY__DATABASE__PASSWORD", raising=False)
        env.setenv("INCIDENTRELAY__DATABASE__PASSWORD__FILE", str(tmp_path / "absent"))
        copied = run_python(
            "tools/migrate_sqlite_to_postgres.py", str(source),
            "--pg-database", destination.database, "--pg-host", Config.DB_HOST,
            "--pg-port", str(Config.DB_PORT or 5432), "--pg-user", Config.DB_USER,
            "--pg-password", Config.DB_PASSWORD, backend="sqlite", database=source,
        )
        code, error = copied.returncode, copied.stderr
        assert code == 0, error
    assert destination.execute_sql("SELECT count(*) FROM migration").fetchone() == migration_count

    # Override only the database name; the connection uses the configured credentials.
    repeated = run_python("tools/migrate_sqlite_to_postgres.py", str(source), "--pg-database", destination.database,
                          backend="postgresql", database="unused_database")
    assert repeated.returncode != 0 and "not empty" in repeated.stderr


def test_transfer_preserves_pg_stat_statements_views(source, destination):
    destination.execute_sql("CREATE EXTENSION pg_stat_statements WITH SCHEMA public")
    view_ids = """
        SELECT 'public.pg_stat_statements'::regclass::oid,
               'public.pg_stat_statements_info'::regclass::oid
    """
    original_ids = destination.execute_sql(view_ids).fetchone()

    result = run_python("tools/migrate_sqlite_to_postgres.py", str(source),
                        backend="postgresql", database=destination.database)

    assert result.returncode == 0, result.stderr
    assert destination.execute_sql(view_ids).fetchone() == original_ids
    with closing(sqlite3.connect(source)) as connection:
        expected = connection.execute("SELECT count(*) FROM migration").fetchone()
    assert destination.execute_sql("SELECT count(*) FROM migration").fetchone() == expected


@pytest.mark.parametrize("existing_object", [
    "CREATE TABLE monitor.pg_stat_statements AS SELECT 42 AS value",
    "CREATE VIEW monitor.pg_stat_statements AS SELECT 42 AS value",
])
def test_transfer_rejects_non_extension_relations(source, destination, existing_object):
    destination.execute_sql("CREATE EXTENSION pg_stat_statements WITH SCHEMA public")
    destination.execute_sql("CREATE SCHEMA monitor")
    destination.execute_sql(existing_object)

    result = run_python("tools/migrate_sqlite_to_postgres.py", str(source),
                        backend="postgresql", database=destination.database)

    assert result.returncode != 0 and "not empty" in result.stderr
    assert destination.execute_sql("SELECT value FROM monitor.pg_stat_statements").fetchone() == (42,)
    assert destination.execute_sql("SELECT to_regclass('public.migration')").fetchone() == (None,)


@pytest.mark.parametrize(("flags", "message"), [
    (["--pg-port", "65536"], "--pg-port must be between"),
    (["--pg-database", ""], "--pg-database requires a database name"),
    (["--pg-host", "localhost"], "Pass --pg-database NAME"),
])
def test_invalid_destination_arguments(tmp_path, flags, message):
    source = tmp_path / "missing.db"
    result = run_python("tools/migrate_sqlite_to_postgres.py", str(source), *flags, backend="sqlite", database=source)
    assert result.returncode != 0
    assert message in result.stderr

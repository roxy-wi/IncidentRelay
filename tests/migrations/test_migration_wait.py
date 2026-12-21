"""Exercise startup checks without creating or applying migrations in readers."""

import sys
from unittest.mock import Mock

import pytest
from peewee import SqliteDatabase

from app import migrate as cli
from app.modules.db.models import Migration
from app.services import readiness


def test_wait_does_not_initialize_empty_sqlite(tmp_path, monkeypatch):
    database = SqliteDatabase(tmp_path / "startup.db")
    monkeypatch.setattr(readiness, "init_database", lambda: database)
    with database.bind_ctx([Migration]):
        with pytest.raises(TimeoutError, match="cannot read migration history"):
            readiness.wait_for_migrations(timeout=0)
        assert database.is_closed()
        with database.connection_context():
            assert database.get_tables() == []


def test_wait_only_finishes_after_pending_migration_is_recorded(tmp_path, monkeypatch):
    database = SqliteDatabase(tmp_path / "startup.db")
    monkeypatch.setattr(readiness, "init_database", lambda: database)
    monkeypatch.setattr(readiness, "get_migration_files", lambda: ["20260101000000_test.py"])

    def finish_migration(_seconds):
        assert database.is_closed()
        with database.connection_context():
            Migration.create(name="20260101000000_test")

    with database.bind_ctx([Migration]):
        with database.connection_context():
            database.create_tables([Migration])
        with pytest.raises(TimeoutError, match="1 pending"):
            readiness.wait_for_migrations(timeout=0)
        monkeypatch.setattr(readiness.time, "sleep", finish_migration)
        readiness.wait_for_migrations()
        assert database.is_closed()


def test_wait_retries_database_errors_without_logging_credentials(monkeypatch, capsys):
    probe = Mock(side_effect=[
        readiness.ReadinessProbeResult(database_error=RuntimeError("private-connection-string")),
        readiness.ReadinessProbeResult(database_ok=True),
    ])
    monkeypatch.setattr(readiness, "run_readiness_probe", probe)
    monkeypatch.setattr(readiness.time, "sleep", lambda _seconds: None)
    readiness.wait_for_migrations()
    assert probe.call_count == 2
    output = capsys.readouterr().out
    assert "database unavailable" in output
    assert "private-connection-string" not in output


def test_wait_cli_exits_nonzero_when_migrations_never_finish(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["migrate.py", "wait"])
    monkeypatch.setattr(cli, "wait_for_migrations", Mock(side_effect=TimeoutError("schema not ready")))
    monkeypatch.setattr(cli, "init_database", Mock(side_effect=AssertionError("unexpected connection")))
    with pytest.raises(SystemExit, match="schema not ready"):
        cli.main()

"""Verify constraints installed by a full migration run across supported databases."""

from datetime import datetime

import pytest
from peewee import IntegrityError, MySQLDatabase, OperationalError

from app.modules.db.migrations import (
    get_applied_migrations,
    get_migration_files,
    migrate,
)
from app.modules.db.models import (
    AlertGroupEpisode,
    ApiToken,
    BrowserPushSubscription,
    ChangeIntegration,
    Incident,
    IncidentResponder,
    Rotation,
)
from tests.alerts.test_alert_search import make_group
from tests.factories import create_group, create_team, create_user, unique


def test_bootstrap_is_complete_and_repeatable(db, capsys):
    """The migrated_database fixture must install every migration exactly once."""
    expected = {name.removesuffix(".py") for name in get_migration_files()}
    assert set(get_applied_migrations()) == expected
    migrate()
    assert "No pending migrations" in capsys.readouterr().out


def test_subscription_uniqueness_uses_entire_endpoint(db):
    user = create_user()
    prefix = "https://example.test/" + "a" * 3100
    fields = dict(user=user, p256dh="fixture", auth="fixture")
    BrowserPushSubscription.create(endpoint=prefix + "a", **fields)
    BrowserPushSubscription.create(endpoint=prefix + "A", **fields)
    with pytest.raises(IntegrityError), db.atomic():
        BrowserPushSubscription.create(endpoint=prefix + "a", **fields)


def test_open_episode_is_unique_per_group(db):
    group = make_group()
    episode = AlertGroupEpisode.create(alert_group=group, ordinal=1)
    with pytest.raises(IntegrityError), db.atomic():
        AlertGroupEpisode.create(alert_group=group, ordinal=2)
    episode.state = "resolved"
    episode.save()
    AlertGroupEpisode.create(alert_group=group, ordinal=2)


def test_active_rotation_name_can_be_reused_after_deletion(db):
    fields = dict(
        team=create_team(create_group()), name="Primary", start_at=datetime(2026, 1, 1)
    )
    for _ in range(2):
        rotation = Rotation.create(**fields)
        with pytest.raises(IntegrityError), db.atomic():
            Rotation.create(**fields)
        rotation.deleted = True
        rotation.save()


def test_only_one_accepted_incident_commander(db):
    incident = Incident.create(team=create_team(create_group()), title="Test")
    fields = dict(incident=incident, role="commander", target_type="user")
    IncidentResponder.create(target_user=create_user(), status="accepted", **fields)
    other = create_user()
    IncidentResponder.create(target_user=other, status="requested", **fields)
    with pytest.raises(IntegrityError), db.atomic():
        IncidentResponder.create(target_user=other, status="accepted", **fields)


def test_token_cannot_have_both_an_integration_and_user(db):
    integration = ChangeIntegration.create(name="Test")
    # PyMySQL surfaces CHECK violations as error 3819, not IntegrityError.
    error = OperationalError if isinstance(db, MySQLDatabase) else IntegrityError
    with pytest.raises(error) as failure, db.atomic():
        ApiToken.create(
            change_integration=integration,
            user=create_user(),
            name="Test",
            token_prefix="fixture",
            token_hash=unique("fixture"),
        )
    if isinstance(db, MySQLDatabase):
        assert failure.value.args[0] == 3819

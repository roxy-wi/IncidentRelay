"""Exercise an in-place upgrade of populated legacy schedules on either database."""

from datetime import timedelta
from importlib import import_module

import pytest
from peewee import IntegrityError

from app.migrations.introspection import column_exists
from app.modules.common import utc_now
from app.modules.db.models import (
    DirectorySyncBinding, DirectorySyncShift, DirectorySyncSource, OnCallRole,
    Rotation, RotationLayer, RotationLayerMember, RotationOverride,
)
from app.modules.on_call_roles import BUILTIN_ROLES
from app.services.oncall import get_current_oncall_user
from tests.factories import create_group, create_rotation, create_rotation_override, create_team, create_user


def test_upgrade_preserves_schedules_and_retries_and_guards_rollback(db):
    migration = import_module("app.migrations.20261207010000_on_call_roles")
    group = create_group()
    team, archived_team, empty_team = [create_team(group) for _ in range(3)]
    scheduled, substitute = [create_user(group=group) for _ in range(2)]
    now = utc_now()
    active = create_rotation(team, users=[scheduled], start_at=now - timedelta(days=1))
    create_rotation_override(active, substitute, starts_at=now - timedelta(hours=1), ends_at=now + timedelta(hours=1))
    archived = create_rotation(archived_team)
    Rotation.update(enabled=False, deleted=True).where(Rotation.id == archived.id).execute()
    imported = create_rotation(team)
    source = DirectorySyncSource.create(group=group, name="Directory")
    DirectorySyncBinding.create(source=source, kind="rotation", external_id="schedule", local_id=imported.id)
    DirectorySyncShift.create(source=source, rotation=imported, external_id="shift", user=scheduled,
                              starts_at=now - timedelta(hours=2), ends_at=now + timedelta(hours=2))

    def schedule_data():
        tables = (RotationLayer, RotationLayerMember, RotationOverride, DirectorySyncBinding, DirectorySyncShift)
        return [list(model.select().order_by(model.id).dicts()) for model in tables]

    before = schedule_data()
    assert get_current_oncall_user(active, now).id == substitute.id
    coordinator_migration = import_module("app.migrations.20261208010000_incident_coordinator")
    coordinator_migration.downgrade()
    try:
        migration.downgrade()
        migration.downgrade()
        assert not column_exists(db, "rotation", "on_call_role")
    finally:
        migration.upgrade()
        coordinator_migration.upgrade()
    migration.upgrade()
    for owner in (team, archived_team, empty_team):
        assert set(OnCallRole.select(OnCallRole.slug).where(OnCallRole.team == owner).scalars()) == set(BUILTIN_ROLES)
    assert list(Rotation.select(Rotation.id, Rotation.on_call_role).order_by(Rotation.id).tuples()) == [
        (active.id, "primary"), (archived.id, "primary"), (imported.id, "primary"),
    ]
    assert Rotation.get_by_id(archived.id).deleted
    assert schedule_data() == before
    assert get_current_oncall_user(Rotation.get_by_id(active.id), now).id == substitute.id
    Rotation.update(on_call_role="secondary").where(Rotation.id == active.id).execute()
    migration.upgrade()
    assert Rotation.get_by_id(active.id).on_call_role == "secondary"
    with pytest.raises(RuntimeError, match="non-primary"):
        migration.downgrade()

    # Even direct imports cannot reference a duty owned only by another team.
    OnCallRole.create(team=empty_team, slug="custom", name="Custom")
    with pytest.raises(IntegrityError), db.atomic():
        Rotation.update(on_call_role="custom").where(Rotation.id == active.id).execute()
    with pytest.raises(IntegrityError), db.atomic():
        OnCallRole.delete().where(OnCallRole.team == team, OnCallRole.slug == "secondary").execute()
    Rotation.update(on_call_role="primary").where(Rotation.id == active.id).execute()
    with pytest.raises(RuntimeError, match="custom|discard"):
        migration.downgrade()

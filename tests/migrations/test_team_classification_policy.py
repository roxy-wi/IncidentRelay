"""Verify the upgrade of existing teams and the guarded rollback."""

from importlib import import_module

import pytest

from app.migrations.introspection import column_exists
from app.modules.db.models import Team, TeamUser
from tests.factories import add_user_to_team, create_group, create_team, create_user


def test_upgrade_preserves_teams_and_members_and_downgrade_guards_policy(db):
    migration = import_module("app.migrations.20261129010000_team_classification_policy")
    team = create_team(create_group())
    member = add_user_to_team(team, create_user(group=team.group))
    policy_column = next(c for c in db.get_columns("team") if c.name == "classification_policy")
    assert "optional" in str(policy_column.default)
    try:
        migration.downgrade()
        migration.downgrade()
        assert not column_exists(db, "team", "classification_policy")
    finally:
        migration.upgrade()
    migration.upgrade()
    assert Team.get_by_id(team.id).classification_policy == "optional"
    assert TeamUser.get_by_id(member.id).team_id == team.id

    team.classification_policy = "required_before_manual_close"
    team.save(only=[Team.classification_policy])
    with pytest.raises(RuntimeError, match="optional"):
        migration.downgrade()
    assert Team.get_by_id(team.id).classification_policy == "required_before_manual_close"

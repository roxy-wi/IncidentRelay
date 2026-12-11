from importlib import import_module

import pytest

from app.modules.db.models import Incident, IncidentMerge
from tests.factories import create_group, create_team


def test_incident_merge_migration_is_repeatable_and_protects_history(db):
    migration = import_module("app.migrations.20261201010000_incident_merge")
    with db.atomic() as transaction:
        try:
            migration.downgrade()
            migration.downgrade()
            assert not db.table_exists(IncidentMerge)
            migration.upgrade()
            migration.upgrade()
            team = create_team(create_group())
            source = Incident.create(team=team, title="Merged incident")
            target = Incident.create(team=team, title="Canonical incident")
            IncidentMerge.create(source=source, merged_into=target)
            with pytest.raises(RuntimeError, match="pre-merge backup"):
                migration.downgrade()
            assert IncidentMerge.get_by_id(source.id).merged_into_id == target.id
        finally:
            transaction.rollback()

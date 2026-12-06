from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event

import pytest

from app.db import database_proxy
from app.modules.db import incident_core_repo
from app.modules.db.models import AlertGroup, IncidentAlertGroupLink
from app.services.incidents import core
from app.services.alerts import group_state
from tests.factories import add_user_to_team, create_group, create_team, create_user, unique


pytestmark = pytest.mark.postgresql


def _alert_group(team):
    key = unique("incident-link-race")
    return AlertGroup.create(
        team=team,
        source="manual",
        group_key_hash=key,
        group_key=key,
        title="Concurrent link target",
    )


def test_concurrent_link_allows_only_one_open_incident(db):
    if "postgres" not in db.__class__.__name__.lower():
        pytest.skip("PostgreSQL row-lock concurrency test")

    group = create_group()
    team = create_team(group)
    actor = create_user(group=group)
    add_user_to_team(team, actor, role="responder")

    alert_group = _alert_group(team)
    first = core.create_incident(
        team_id=team.id,
        title="First incident",
        user_id=actor.id,
    )
    second = core.create_incident(
        team_id=team.id,
        title="Second incident",
        user_id=actor.id,
    )

    barrier = Barrier(2)

    def attempt(incident_id):
        database = database_proxy.obj
        with database.connection_context():
            barrier.wait(timeout=10)
            try:
                link = core.link_alert_group(
                    incident_id,
                    alert_group.id,
                    user_id=actor.id,
                )
                return ("linked", link.incident_id)
            except core.IncidentConflictError:
                return ("conflict", incident_id)

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(attempt, (first.id, second.id)))

    assert sorted(result[0] for result in results) == ["conflict", "linked"]

    active_links = list(
        IncidentAlertGroupLink.select().where(
            IncidentAlertGroupLink.alert_group == alert_group.id,
            IncidentAlertGroupLink.removed_at.is_null(True),
        )
    )
    assert len(active_links) == 1

    active = incident_core_repo.active_link_for_group(alert_group.id)
    assert active is not None
    assert active.incident_id in {first.id, second.id}


def test_merge_during_incident_edit_can_be_retried(db):
    team = create_team(create_group())
    target, source = _alert_group(team), _alert_group(team)
    incident = core.create_incident(team_id=team.id, title="Linked incident")
    original = core.link_alert_group(incident.id, source.id, relation_type="primary")

    def attempt_merge():
        with database_proxy.obj.connection_context():
            return group_state.merge_alert_groups(target.id, [source.id])

    with ThreadPoolExecutor(max_workers=1) as executor:
        with incident_core_repo.incident_transaction(incident.id):
            with pytest.raises(core.IncidentConflictError, match="Retry the merge"):
                executor.submit(attempt_merge).result(timeout=10)
    assert incident_core_repo.active_link(incident.id, source.id).id == original.id
    attempt_merge()
    assert incident_core_repo.active_link(incident.id, target.id).relation_type == "primary"


def test_link_waiting_for_merge_cannot_reattach_merged_source(db, monkeypatch):
    team = create_team(create_group())
    target, source = _alert_group(team), _alert_group(team)
    incident = core.create_incident(team_id=team.id, title="Concurrent declaration")
    reached_group = Event()
    lock_group = incident_core_repo.lock_alert_group

    def observed_lock(group_id):
        reached_group.set()
        return lock_group(group_id)

    def attempt_link():
        with database_proxy.obj.connection_context():
            return core.link_alert_group(incident.id, source.id)

    with ThreadPoolExecutor(max_workers=1) as executor:
        with incident_core_repo.write_transaction():
            lock_group(source.id)
            monkeypatch.setattr(incident_core_repo, "lock_alert_group", observed_lock)
            future = executor.submit(attempt_link)
            assert reached_group.wait(10)
            group_state.merge_alert_groups(target.id, [source.id])
        with pytest.raises(core.IncidentConflictError, match="has been merged"):
            future.result(timeout=10)
    assert incident_core_repo.active_link_for_group(source.id) is None

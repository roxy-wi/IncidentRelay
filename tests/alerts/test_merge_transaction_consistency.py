"""Technical merges preserve Incident associations, alert history and atomicity."""

import pytest

from app.modules.db import incident_core_repo, tokens_repo
from app.modules.db.models import (
    Alert, AlertGroup, AlertGroupMerge, AuditLog, Incident, IncidentAlertGroupLink, IncidentEvent,
)
from app.modules.token_hashing import hash_token
from app.services.alerts import group_state
from app.services.incidents import core
from app.services.incidents.manual import create_manual_alert_group
from tests.factories import create_group, create_route, create_team, unique


def _group(team, route):
    return AlertGroup.create(
        team=team,
        route=route,
        source=route.source,
        group_key=unique("merge-key"),
        group_key_hash=unique("merge-hash"),
        title="Merge candidate",
        message="test",
        severity="critical",
        status="firing",
        alert_count=0,
        firing_count=0,
        common_labels={},
        label_values={},
        payload_summary={},
    )


def test_merge_rolls_back_when_saving_merge_record_fails(db, monkeypatch):
    team = create_team(create_group())
    route = create_route(team)
    target = _group(team, route)
    source = _group(team, route)
    incident = Incident.create(team=team, title="Linked")
    link = core.link_alert_group(incident.id, source.id, relation_type="primary")
    # Even without a child Alert, source.status and merged_into must roll back.

    def fail_create(*args, **kwargs):
        raise RuntimeError("merge-record-write-failed")

    monkeypatch.setattr(AlertGroupMerge, "create", fail_create)

    with pytest.raises(RuntimeError, match="merge-record-write-failed"):
        group_state.merge_alert_groups(
            target_group_id=target.id,
            source_group_ids=[source.id],
            user_id=None,
            reason="test rollback",
        )

    source = AlertGroup.get_by_id(source.id)
    assert source.status == "firing"
    assert source.merged_into_id is None
    assert AlertGroupMerge.select().count() == 0
    assert incident_core_repo.active_link(incident.id, source.id).id == link.id
    assert incident_core_repo.active_link(incident.id, target.id) is None
    assert Incident.get_by_id(incident.id).row_version == incident.row_version
    assert Alert.select().where(Alert.group == source.id).count() == 0


@pytest.fixture
def merge_case():
    team = create_team(create_group())
    target, first, second = [
        create_manual_alert_group({"team_id": team.id, "title": title, "notify": False})
        for title in ("Target", "First source", "Second source")
    ]
    incident = Incident.create(team=team, title="Incident")
    return target, first, second, incident


def merge_request(client, headers, target, *sources):
    return client.post(f"/api/alert-groups/{target.id}/merge", headers=headers,
                       json={"source_group_ids": [group.id for group in sources]})


@pytest.mark.parametrize(("target_type", "first_type", "second_type", "expected"), [
    (None, "symptom", "duplicate", "symptom"),
    (None, "related", "primary", "primary"),
    ("duplicate", "symptom", "related", "duplicate"),
    ("related", "primary", "symptom", "primary"),
    ("primary", "symptom", "duplicate", "primary"),
])
def test_merge_reconciles_links_once(client, admin_headers, admin_user, merge_case,
                                    target_type, first_type, second_type, expected):
    target, first, second, incident = merge_case
    old_target = core.link_alert_group(incident.id, target.id, relation_type=target_type) if target_type else None
    originals = [
        core.link_alert_group(incident.id, group.id, relation_type=kind)
        for group, kind in ((first, first_type), (second, second_type))
    ]
    for _ in range(2):
        response = merge_request(client, admin_headers, target, second, first, second)
        assert response.status_code == 200, response.json
    link, = incident_core_repo.list_active_links(incident.id)
    assert (link.alert_group_id, link.relation_type) == (target.id, expected)
    if old_target:
        assert link.id == old_target.id
    for original in originals:
        historical = IncidentAlertGroupLink.get_by_id(original.id)
        assert historical.alert_group_id == original.alert_group_id
        assert historical.removed_by_id == admin_user.id and historical.removed_at
    assert Incident.get_by_id(incident.id).row_version == incident.row_version + 1
    assert IncidentEvent.select().where(IncidentEvent.event_type == "incident_group_links_merged").count() == 1
    for action in ("alert_group.merge", "incident.group_links_merge"):
        assert AuditLog.select().where(AuditLog.action == action).count() == 1
    assert Alert.select().where(Alert.group == target.id).count() == 3


@pytest.mark.parametrize("target_linked", [False, True])
def test_different_open_incidents_reject_whole_batch(client, admin_headers, merge_case, target_linked):
    target, first, second, incident = merge_case
    other = Incident.create(team=target.team_id, title="Independent", workflow_status="resolved")
    first_group = target if target_linked else first
    core.link_alert_group(incident.id, first_group.id)
    core.link_alert_group(other.id, second.id)

    response = merge_request(client, admin_headers, target, first, second)
    assert response.status_code == 409
    assert response.json["message"] == "Selected alert groups belong to different open incidents"
    for group in (target, first, second):
        assert AlertGroup.get_by_id(group.id).merged_into_id is None
        assert Alert.select().where(Alert.group == group.id).count() == 1
    assert not AlertGroupMerge.select().exists()
    assert not AuditLog.select().where(AuditLog.action == "alert_group.merge").exists()
    assert incident_core_repo.active_link(incident.id, first_group.id)
    assert incident_core_repo.active_link(other.id, second.id)


@pytest.mark.parametrize("terminal", ["closed", "cancelled"])
def test_only_current_open_links_move(client, admin_headers, merge_case, terminal):
    target, source, _, incident = merge_case
    old = Incident.create(team=target.team_id, title="Historical", workflow_status=terminal)
    history = incident_core_repo.create_link(incident=old, alert_group=source, relation_type="related")
    core.link_alert_group(incident.id, source.id, relation_type="symptom")
    assert merge_request(client, admin_headers, target, source).status_code == 200
    assert incident_core_repo.active_link(old.id, source.id).id == history.id
    assert incident_core_repo.active_link(incident.id, target.id).relation_type == "symptom"
    if terminal == "closed":
        with pytest.raises(core.IncidentConflictError, match="merged alert group"):
            core.transition_incident(old.id, "investigating", expected_version=old.row_version)
    with pytest.raises(core.IncidentConflictError, match="has been merged"):
        core.link_alert_group(incident.id, source.id)


def test_moving_a_link_requires_incident_write_and_attributes_token(client, admin_user, merge_case):
    target, source, _, incident = merge_case
    core.link_alert_group(incident.id, source.id)
    raw = unique("merge-token")
    token = tokens_repo.create_token(name="Merge", token_prefix=raw[:12], token_hash=hash_token(raw),
                                     scopes=["alerts:write"], user=admin_user.id)
    headers = {"Authorization": f"Bearer {raw}"}
    assert merge_request(client, headers, target, source).status_code == 403
    assert incident_core_repo.active_link(incident.id, source.id)
    assert AlertGroup.get_by_id(source.id).merged_into_id is None
    token.scopes = ["alerts:write", "incidents:write"]
    token.save()
    assert merge_request(client, headers, target, source).status_code == 200
    audit = AuditLog.get(AuditLog.action == "incident.group_links_merge")
    assert (audit.user_id, audit.api_token_id) == (admin_user.id, token.id)


def test_target_link_alone_stays_in_place_without_incident_write(client, admin_user, merge_case):
    target, source, _, incident = merge_case
    original = core.link_alert_group(incident.id, target.id, relation_type="duplicate")
    raw = unique("alert-only")
    tokens_repo.create_token(name="Merge", token_prefix=raw[:12], token_hash=hash_token(raw),
                             scopes=["alerts:write"], user=admin_user.id)
    assert merge_request(client, {"Authorization": f"Bearer {raw}"}, target, source).status_code == 200
    assert incident_core_repo.active_link(incident.id, target.id).id == original.id
    assert Incident.get_by_id(incident.id).row_version == incident.row_version


def test_retry_repairs_a_link_left_on_a_previously_merged_source(client, admin_headers, merge_case):
    target, source, _, incident = merge_case
    assert merge_request(client, admin_headers, target, source).status_code == 200
    legacy = incident_core_repo.create_link(incident=incident, alert_group=source, relation_type="symptom")
    assert merge_request(client, admin_headers, target, source).status_code == 200
    assert IncidentAlertGroupLink.get_by_id(legacy.id).removed_at is not None
    assert incident_core_repo.active_link(incident.id, target.id).relation_type == "symptom"
    assert AlertGroupMerge.select().count() == 1


def test_merge_refuses_to_transfer_a_link_across_teams(client, admin_headers, merge_case):
    target, source, _, incident = merge_case
    incident.team = create_team(create_group())
    incident.save()
    legacy = incident_core_repo.create_link(incident=incident, alert_group=source)
    assert merge_request(client, admin_headers, target, source).status_code == 403
    assert incident_core_repo.active_link(incident.id, source.id).id == legacy.id
    assert AlertGroup.get_by_id(source.id).merged_into_id is None

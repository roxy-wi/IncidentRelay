"""Operational splits preserve the source, technical history and team boundaries."""

import pytest

from app.login import create_access_token
from app.modules.db import incident_core_repo as repo
from app.modules.db import tokens_repo
from app.modules.db.models import (
    Alert, AlertGroup, AuditLog, Incident, IncidentAlertGroupLink, IncidentComment, IncidentEvent, IncidentService,
)
from app.services.incidents import core
from app.services.incidents.split import split_incident
from app.services.integrations.auth import hash_token
from tests.factories import (
    add_user_to_team, create_alert, create_group, create_impact_alert_group, create_route, create_service,
    create_team, create_user, unique,
)


@pytest.fixture
def selection(db):
    team = create_team(create_group())
    service = create_service(team)
    source = Incident.create(team=team, title="Original", service=service)
    signal = create_impact_alert_group(team=team, service=service)
    core.link_alert_group(source.id, signal.id, relation_type="primary")
    IncidentService.create(incident=source, service=service)
    return source, {"title": "Separate outage", "alert_group_ids": [signal.id], "service_ids": [service.id]}


def _preview(client, source, headers, data):
    return client.post(f"/api/incidents/{source.id}/split/preview", headers=headers, json=data)


def _confirm(client, source, headers, data, plan):
    return client.post(f"/api/incidents/{source.id}/split", headers=headers,
                       json={**data, "preview_token": plan["preview_token"]})


def test_split_moves_only_selected_links_and_preserves_history(client, selection, admin_headers, admin_user):
    source, data = selection
    service = create_service(source.team)
    other = create_impact_alert_group(team=source.team, service=service)
    kept = core.link_alert_group(source.id, other.id, relation_type="symptom")
    kept_service = IncidentService.create(incident=source, service=service)
    comment = IncidentComment.create(incident=source, user=admin_user, body="Investigation")
    signal = AlertGroup.get_by_id(data["alert_group_ids"][0])
    original = repo.active_link(source.id, signal.id)
    alert = create_alert(create_route(source.team))
    alert.group = signal
    alert.save()
    before = Alert.get_by_id(alert.id).__data__
    plan = _preview(client, source, admin_headers, data).get_json()
    assert [row["id"] for row in plan["alert_groups"]] == [signal.id]
    assert plan["alert_groups"][0]["relation_type"] == "primary"
    assert [row["id"] for row in plan["services"]] == [source.service_id]
    assert plan["target"] == {"title": data["title"], "team_id": source.team_id}
    assert Incident.select().count() == 1
    assert repo.active_link(source.id, signal.id).id == original.id

    response = _confirm(client, source, admin_headers, data, plan)
    assert response.status_code == 201, response.get_json()
    target = Incident.get_by_id(response.get_json()["target_incident_id"])
    assert (target.team_id, target.title, target.workflow_status) == (source.team_id, data["title"], "declared")
    assert target.service_id is None
    current = Incident.get_by_id(source.id)
    assert current.row_version == source.row_version + 1
    assert (current.workflow_status, current.service_id) == (source.workflow_status, source.service_id)
    assert IncidentComment.get_by_id(comment.id).incident_id == source.id
    assert IncidentAlertGroupLink.get_by_id(original.id).removed_by_id == admin_user.id
    assert repo.active_primary_link(target.id).alert_group_id == signal.id
    assert repo.active_link_for_group(other.id).id == kept.id
    assert IncidentService.get_by_id(kept_service.id).incident_id == source.id
    assert IncidentService.get(IncidentService.service == source.service_id).incident_id == target.id
    assert Alert.select().count() == 1
    assert Alert.get_by_id(alert.id).__data__ == before
    assert AlertGroup.get_by_id(signal.id).__data__ == signal.__data__
    for item, event in ((source, "incident_split_to"), (target, "incident_split_from")):
        row = IncidentEvent.get(IncidentEvent.incident == item, IncidentEvent.event_type == event)
        assert row.user_id == admin_user.id and row.data == response.get_json()
        activity = client.get(f"/api/incidents/{item.id}/activity", headers=admin_headers).get_json()
        assert next(e for e in activity if e["event_type"] == event)["data"] == row.data
    assert _confirm(client, source, admin_headers, data, plan).status_code == 409
    assert Incident.select().count() == 2
    audits = list(AuditLog.select().where(AuditLog.action == "incident.split"))
    assert sorted(row.object_id for row in audits) == [source.id, target.id]
    for row in audits:
        assert row.user_id == admin_user.id
        assert row.data["alert_group_ids"] == [signal.id]
        assert row.data["service_ids"] == [source.service_id]


@pytest.mark.parametrize("change", [
    {"title": " "}, {"alert_group_ids": [], "service_ids": []},
    {"alert_group_ids": [1, 1]}, {"service_ids": [True]}, {"service_ids": [0]},
])
def test_invalid_split_selection(client, selection, admin_headers, change):
    source, data = selection
    assert _preview(client, source, admin_headers, {**data, **change}).status_code == 400
    assert client.post(f"/api/incidents/{source.id}/split", headers=admin_headers, json=data).status_code == 400
    assert Incident.select().count() == 1


@pytest.mark.parametrize("change", ["title", "selection", "relation", "relink", "service", "closed", "merged"])
def test_split_rejects_stale_preview(client, selection, admin_headers, change):
    source, data = selection
    plan = _preview(client, source, admin_headers, data).get_json()
    group_id = data["alert_group_ids"][0]
    link = repo.active_link(source.id, group_id)
    if change == "title":
        data["title"] = "Unconfirmed title"
    elif change == "selection":
        data["service_ids"] = []
    elif change == "relation":
        link.relation_type = "related"
        link.save()
    elif change == "relink":
        repo.remove_link(link.id)
        core.link_alert_group(source.id, group_id, relation_type="primary")
    elif change == "service":
        IncidentService.delete().where(IncidentService.incident == source).execute()
    elif change == "closed":
        source.workflow_status = "closed"
        source.save()
    elif change == "merged":
        AlertGroup.update(status="merged").where(AlertGroup.id == group_id).execute()
    assert _confirm(client, source, admin_headers, data, plan).status_code == 409
    assert Incident.select().count() == 1
    assert repo.active_link(source.id, group_id)
    assert not AuditLog.select().where(AuditLog.action == "incident.split").exists()


def test_split_checks_service_permissions_and_token_scope(client, selection, admin_user):
    source, data = selection
    user = create_user(group=source.team.group)
    jwt, _ = create_access_token(user)
    headers = {"Authorization": f"Bearer {jwt}"}
    assert _preview(client, source, headers, data).status_code == 403
    add_user_to_team(source.team, user, role="responder")
    restricted = create_service(create_team(create_group()))
    IncidentService.create(incident=source, service=restricted)
    denied = _preview(client, source, headers, {**data, "service_ids": [restricted.id]})
    assert denied.status_code == 403 and restricted.name not in denied.get_json()["message"]
    secret = unique("split-token")
    token = tokens_repo.create_token(name="Split", token_prefix=secret[:12], token_hash=hash_token(secret),
                                     scopes=["incidents:write"], team=source.team_id, user=admin_user.id)
    scoped = {"Authorization": f"Bearer {secret}"}
    assert _preview(client, source, scoped, {**data, "service_ids": [restricted.id]}).status_code == 403
    plan = _preview(client, source, scoped, data).get_json()
    token.scopes = ["incidents:read"]
    token.save()
    assert _confirm(client, source, scoped, data, plan).status_code == 403
    assert Incident.select().count() == 1
    # A restricted, unselected service does not prevent a permitted service-only split.
    del data["alert_group_ids"]
    plan = _preview(client, source, headers, data).get_json()
    assert _confirm(client, source, headers, data, plan).status_code == 201
    assert repo.active_primary_link(source.id)
    assert IncidentService.get(IncidentService.service == restricted).incident_id == source.id


def test_split_checks_selected_service_again_at_confirmation(client, selection):
    source, data = selection
    user = create_user(group=source.team.group)
    add_user_to_team(source.team, user, role="responder")
    jwt, _ = create_access_token(user)
    headers = {"Authorization": f"Bearer {jwt}"}
    plan = _preview(client, source, headers, data).get_json()
    service = source.service
    service.team = create_team(create_group())
    service.save()
    denied = _confirm(client, source, headers, data, plan)
    assert denied.status_code == 403
    assert Incident.select().count() == 1
    assert repo.active_primary_link(source.id)


def test_split_rejects_foreign_or_conflicting_groups(client, selection, admin_headers):
    source, data = selection
    other = create_team(create_group())
    foreign = create_impact_alert_group(team=other, service=create_service(other))
    selected = {**data, "alert_group_ids": [foreign.id]}
    assert _preview(client, source, admin_headers, selected).status_code == 409
    IncidentAlertGroupLink.create(incident=source, alert_group=foreign)
    assert _preview(client, source, admin_headers, selected).status_code == 403
    another = Incident.create(team=source.team, title="Already linked")
    IncidentAlertGroupLink.create(incident=another, alert_group=data["alert_group_ids"][0])
    assert _preview(client, source, admin_headers, data).status_code == 409


def test_split_rolls_back_creation_and_both_transfers_on_audit_failure(selection, admin_user, monkeypatch):
    source, data = selection
    plan = split_incident(source.id, user=admin_user, **data)
    audit = core._audit

    def fail_target(action, incident, **details):
        if action == "incident.split" and incident.id != source.id:
            raise RuntimeError("audit unavailable")
        return audit(action, incident, **details)

    monkeypatch.setattr(core, "_audit", fail_target)
    with pytest.raises(RuntimeError, match="audit unavailable"):
        split_incident(source.id, user=admin_user, preview_token=plan["preview_token"], **data)
    assert Incident.select().count() == 1
    assert Incident.get_by_id(source.id).row_version == source.row_version
    assert repo.active_primary_link(source.id).id == plan["alert_groups"][0]["source_link_id"]
    assert IncidentService.get().incident_id == source.id
    assert not IncidentEvent.select().where(IncidentEvent.event_type.startswith("incident_split")).exists()
    assert not AuditLog.select().where(AuditLog.action == "incident.split").exists()

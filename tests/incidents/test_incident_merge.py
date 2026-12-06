import pytest

from app.login import create_access_token
from app.modules.db import incident_core_repo as repo
from app.modules.db import tokens_repo
from app.modules.db.models import (
    AlertGroup, AuditLog, Incident, IncidentAlertGroupLink, IncidentComment, IncidentEvent,
    IncidentMerge, IncidentResponder, IncidentService,
)
from app.services.incidents import core
from app.services.incidents.merge import merge_incidents
from app.services.integrations.auth import hash_token
from tests.factories import add_user_to_team, create_group, create_service, create_team, create_user, unique


def _group(team):
    key = unique("merge")
    return AlertGroup.create(team=team, source="manual", group_key=key, group_key_hash=key, title=key)


@pytest.fixture
def incidents(db):
    team = create_team(create_group())
    return Incident.create(team=team, title="Duplicate report"), Incident.create(team=team, title="Canonical report")


def _preview(client, source, target, headers):
    return client.post(f"/api/incidents/{source.id}/merge/preview", headers=headers, json={"target_incident_id": target.id})


def _confirm(client, source, target, headers, plan, **values):
    return client.post(f"/api/incidents/{source.id}/merge", headers=headers, json={
        "target_incident_id": target.id, "preview_token": plan["preview_token"], **values,
    })


def test_merge_moves_links_explains_primary_conflict_and_retains_history(client, incidents, admin_headers, admin_user):
    source, target = incidents
    primary, other_primary, symptom = (_group(source.team) for _ in range(3))
    original = core.link_alert_group(source.id, primary.id, relation_type="primary")
    core.link_alert_group(source.id, symptom.id, relation_type="symptom")
    core.link_alert_group(target.id, other_primary.id, relation_type="primary")
    shared, extra = create_service(source.team), create_service(source.team)
    IncidentService.create(incident=source, service=shared)
    kept = IncidentService.create(incident=target, service=shared)
    Incident.update(service=extra).where(Incident.id == source.id).execute()
    comment = IncidentComment.create(incident=source, author=admin_user, body="Source notes")
    invitation = IncidentResponder.create(incident=source, target_type="team", target_team=source.team)

    preview = _preview(client, source, target, admin_headers)
    assert preview.status_code == 200, preview.get_json()
    plan = preview.get_json()
    assert plan["primary_conflict"] == {"source_id": primary.id, "target_id": other_primary.id}
    assert [(row["id"], row["result_type"]) for row in plan["alert_groups"]] == [
        (primary.id, "related"), (symptom.id, "symptom"),
    ]
    assert [(row["id"], row["already_linked"]) for row in plan["services"]] == [(shared.id, True), (extra.id, False)]
    assert plan["pending_request_count"] == 1
    rejected = _confirm(client, source, target, admin_headers, plan)
    assert rejected.status_code == 409
    assert "primary" in rejected.get_json()["message"]
    assert repo.active_link(source.id, primary.id).id == original.id

    result = _confirm(client, source, target, admin_headers, plan, keep_target_primary=True)
    assert result.status_code == 200, result.get_json()
    assert result.get_json()["merged_into_id"] == target.id
    assert repo.active_primary_link(target.id).alert_group_id == other_primary.id
    assert repo.active_link_for_group(primary.id).relation_type == "related"
    assert repo.active_link_for_group(symptom.id).incident_id == target.id
    assert repo.active_link_for_group(symptom.id).relation_type == "symptom"
    assert IncidentAlertGroupLink.get_by_id(original.id).removed_by_id == admin_user.id
    assert list(IncidentService.select(IncidentService.service).where(IncidentService.incident == target)
                .order_by(IncidentService.service).scalars()) == [shared.id, extra.id]
    assert IncidentService.get_by_id(kept.id).incident_id == target.id
    assert not IncidentService.select().where(IncidentService.incident == source).exists()
    assert IncidentResponder.get_by_id(invitation.id).status == "expired"
    assert AlertGroup.get_by_id(primary.id).status == primary.status
    assert IncidentComment.get_by_id(comment.id).incident_id == source.id
    assert _confirm(client, source, target, admin_headers, plan, keep_target_primary=True).status_code == 409
    assert AuditLog.select().where(AuditLog.action == "incident.merge").count() == 2
    for incident, kind in ((source, "incident_merged_into"), (target, "incident_merged_from")):
        event = IncidentEvent.get(IncidentEvent.incident == incident, IncidentEvent.event_type == kind)
        assert event.user_id == admin_user.id
        assert event.data == {"source_incident_id": source.id, "target_incident_id": target.id}

    url = f"/api/incidents/{source.id}"
    detail = client.get(url, headers=admin_headers).get_json()
    assert detail["workflow_status"] == "closed"
    assert detail["merged_into_id"] == target.id
    assert client.get(url + "/comments", headers=admin_headers).get_json()[0]["body"] == "Source notes"
    assert client.post(url + "/comments", json={"body": "late"}, headers=admin_headers).status_code == 409
    assert client.post(url + "/reopen", json={"row_version": detail["row_version"]}, headers=admin_headers).status_code == 409


def test_merge_rechecks_links_after_preview_and_follows_chain(client, incidents, admin_headers):
    source, target = incidents
    third = Incident.create(team=source.team, title="Final canonical")
    plan = _preview(client, source, target, admin_headers).get_json()
    signal = _group(source.team)
    core.link_alert_group(source.id, signal.id, relation_type="primary")
    stale = _confirm(client, source, target, admin_headers, plan)
    assert stale.status_code == 409
    assert "out of date" in stale.get_json()["message"]
    assert repo.active_link_for_group(signal.id).incident_id == source.id
    for left, right in ((source, target), (target, third)):
        fresh = _preview(client, left, right, admin_headers).get_json()
        assert fresh["primary_conflict"] is None
        assert _confirm(client, left, right, admin_headers, fresh).status_code == 200
        assert repo.active_primary_link(right.id).alert_group_id == signal.id
    assert client.get(f"/api/incidents/{source.id}", headers=admin_headers).get_json()["merged_into_id"] == third.id
    assert IncidentEvent.get(IncidentEvent.incident == source, IncidentEvent.event_type == "incident_merged_into").data[
        "target_incident_id"] == target.id


def test_merge_rejects_inaccessible_incidents_and_new_out_of_scope_service(client, incidents, admin_headers):
    source, target = incidents
    user = create_user(group=source.team.group)
    token, _ = create_access_token(user)
    headers = {"Authorization": f"Bearer {token}"}
    assert _preview(client, source, target, headers).status_code == 403
    add_user_to_team(source.team, user, role="responder")
    preview = _preview(client, source, target, headers)
    assert preview.status_code == 200, preview.get_json()
    other_team = create_team(create_group())
    unrelated = Incident.create(team=other_team, title="Restricted")
    assert _preview(client, source, unrelated, headers).status_code == 403
    assert _preview(client, source, unrelated, admin_headers).status_code == 403
    service = create_service(other_team)
    IncidentService.create(incident=source, service=service)
    assert _confirm(client, source, target, headers, preview.get_json()).status_code == 403
    denied = _preview(client, source, target, headers)
    assert denied.status_code == 403
    assert service.name not in denied.get_json()["message"]
    assert not IncidentMerge.select().exists()


def test_merge_rejects_invalid_target_and_missing_confirmation(client, incidents, admin_headers):
    source, target = incidents
    assert _preview(client, source, source, admin_headers).status_code == 400
    assert client.post(f"/api/incidents/{source.id}/merge", headers=admin_headers,
                       json={"target_incident_id": target.id}).status_code == 400
    for status in ("closed", "cancelled"):
        Incident.update(workflow_status=status).where(Incident.id == target.id).execute()
        assert _preview(client, source, target, admin_headers).status_code == 409


def test_bounded_admin_token_cannot_transfer_another_teams_service(client, incidents, admin_user):
    source, target = incidents
    secret = unique("merge-token")
    token = tokens_repo.create_token(name="Merge", token_prefix=secret[:12], token_hash=hash_token(secret),
                                     scopes=["incidents:write"], team=source.team_id, user=admin_user.id)
    headers = {"Authorization": f"Bearer {secret}"}
    preview = _preview(client, source, target, headers)
    assert preview.status_code == 200, preview.get_json()
    service = create_service(create_team(source.team.group))
    link = IncidentService.create(incident=source, service=service)
    assert _confirm(client, source, target, headers, preview.get_json()).status_code == 403
    link.delete_instance()
    token.scopes = ["incidents:read"]
    token.save()
    assert _confirm(client, source, target, headers, preview.get_json()).status_code == 403
    assert not IncidentMerge.select().exists()


def test_shared_legacy_signal_is_consolidated_but_a_third_open_incident_blocks_merge(client, incidents, admin_headers):
    source, target = incidents
    third = Incident.create(team=source.team, title="Third incident")
    signal = _group(source.team)
    core.link_alert_group(source.id, signal.id, relation_type="primary")
    duplicate = IncidentAlertGroupLink.create(incident=target, alert_group=signal, relation_type="related")
    conflicting = IncidentAlertGroupLink.create(incident=third, alert_group=signal)
    assert _preview(client, source, target, admin_headers).status_code == 409
    repo.remove_link(conflicting.id, user_id=None)
    plan = _preview(client, source, target, admin_headers).get_json()
    assert plan["primary_conflict"] is None
    assert _confirm(client, source, target, admin_headers, plan).status_code == 200
    assert [link.id for link in repo.list_active_links(target.id)] == [duplicate.id]
    assert repo.active_primary_link(target.id).id == duplicate.id


def test_audit_failure_rolls_back_entire_merge(incidents, admin_user, monkeypatch):
    source, target = incidents
    signal = _group(source.team)
    original = core.link_alert_group(source.id, signal.id)
    plan = merge_incidents(source.id, target.id, user=admin_user)
    audit = core._audit

    def fail_second(action, incident, **details):
        if incident.id == target.id:
            raise RuntimeError("audit unavailable")
        return audit(action, incident, **details)

    monkeypatch.setattr(core, "_audit", fail_second)
    with pytest.raises(RuntimeError, match="audit unavailable"):
        merge_incidents(source.id, target.id, user=admin_user, preview_token=plan["preview_token"])
    assert Incident.get_by_id(source.id).workflow_status == source.workflow_status
    assert Incident.get_by_id(target.id).row_version == target.row_version
    assert repo.active_link_for_group(signal.id).id == original.id
    assert not IncidentMerge.select().exists()
    assert not IncidentEvent.select().where(IncidentEvent.event_type.startswith("incident_merged")).exists()
    assert not AuditLog.select().where(AuditLog.action == "incident.merge").exists()

import pytest

from app.login import create_access_token
from app.modules.db import incident_core_repo
from app.modules.db.models import AlertGroup, AuditLog, Incident, IncidentEvent
from app.services.incidents import core
from tests.factories import add_user_to_team, create_group, create_team, create_user, unique


def _headers(user):
    token, _ = create_access_token(user)
    return {"Authorization": f"Bearer {token}"}


def _alert_group(team):
    key = unique("incident-link-api")
    return AlertGroup.create(
        team=team,
        source="manual",
        group_key_hash=key,
        group_key=key,
        title="Linked technical signal",
    )


@pytest.mark.parametrize("relation_type", ["primary", "related", "symptom", "duplicate"])
def test_link_is_visible_from_incident_and_alert_group_api(client, db, relation_type):
    group = create_group()
    team = create_team(group)
    user = create_user(group=group)
    add_user_to_team(team, user, role="responder")
    headers = _headers(user)

    alert_group = _alert_group(team)
    incident = core.create_incident(
        team_id=team.id,
        title="Operational incident",
        user_id=user.id,
    )

    linked = client.post(
        f"/api/incidents/{incident.id}/alert-groups",
        json={"alert_group_id": alert_group.id, "relation_type": relation_type},
        headers=headers,
    )
    assert linked.status_code == 201, linked.get_json()
    assert linked.get_json()["alert_group_id"] == alert_group.id

    incident_links = client.get(
        f"/api/incidents/{incident.id}/alert-groups",
        headers=headers,
    )
    assert incident_links.status_code == 200, incident_links.get_json()
    assert len(incident_links.get_json()) == 1
    assert incident_links.get_json()[0]["alert_group"]["id"] == alert_group.id

    alert_link = client.get(
        f"/api/alert-groups/{alert_group.id}/incident",
        headers=headers,
    )
    assert alert_link.status_code == 200, alert_link.get_json()
    payload = alert_link.get_json()
    assert payload["relation_type"] == relation_type
    assert payload["incident"]["id"] == incident.id
    assert payload["incident"]["title"] == "Operational incident"


def test_edit_preserves_link_identity_and_audits_each_change_once(client, db):
    team = create_team(create_group())
    actor = create_user(group=team.group)
    add_user_to_team(team, actor, role="responder")
    headers = _headers(actor)
    group = _alert_group(team)
    incident = Incident.create(team=team, title="Service outage")
    creator = create_user(group=team.group)
    link = core.link_alert_group(incident.id, group.id, relation_type="primary", user_id=creator.id)
    path = f"/api/incidents/{incident.id}/alert-groups/{group.id}"
    version = incident.row_version
    previous_type = "primary"
    for new_type in ("symptom", "duplicate", "related", "primary"):
        payload = {"link_id": link.id, "row_version": version, "relation_type": new_type}
        response = client.patch(path, headers=headers, json=payload)
        assert response.status_code == 200, response.get_json()
        changed = response.get_json()
        assert changed["id"] == link.id
        assert changed["relation_type"] == new_type
        assert changed["incident_row_version"] == version + 1
        assert changed["linked_by_id"] == creator.id
        current = incident_core_repo.active_link(incident.id, group.id)
        assert current.linked_at == link.linked_at
        audit = AuditLog.select().order_by(AuditLog.id.desc()).get()
        assert audit.action == "incident.group_relation_change"
        event = IncidentEvent.select().order_by(IncidentEvent.id.desc()).get()
        assert event.event_type == "incident_group_relation_changed"
        assert event.user_id == audit.user_id == actor.id
        assert event.data == {"alert_group_id": group.id, "link_id": link.id, "from": previous_type, "to": new_type}
        assert audit.data == {**event.data, "source": "api"}
        assert client.patch(path, headers=headers, json=payload).status_code == 409
        version = changed["incident_row_version"]
        same = client.patch(path, headers=headers, json={**payload, "row_version": version})
        assert same.status_code == 200
        assert same.get_json()["incident_row_version"] == version
        previous_type = new_type
    assert IncidentEvent.select().where(IncidentEvent.event_type == "incident_group_relation_changed").count() == 4
    assert AuditLog.select().where(AuditLog.action == "incident.group_relation_change").count() == 4


def test_edit_rejects_invalid_primary_stale_link_and_terminal_incident(client, db, admin_user):
    team = create_team(create_group())
    incident = Incident.create(team=team, title="Link conflicts")
    primary = _alert_group(team)
    group = _alert_group(team)
    core.link_alert_group(incident.id, primary.id, relation_type="primary")
    link = core.link_alert_group(incident.id, group.id)
    headers = _headers(admin_user)
    path = f"/api/incidents/{incident.id}/alert-groups/{group.id}"
    payload = {"row_version": incident.row_version, "link_id": link.id, "relation_type": "primary"}
    assert client.patch(path, headers=headers, json=payload).status_code == 409
    assert client.patch(path, headers=headers, json={**payload, "relation_type": "bad"}).status_code == 400
    for field in payload:
        incomplete = payload.copy()
        del incomplete[field]
        assert client.patch(path, headers=headers, json=incomplete).status_code == 400
    core.unlink_alert_group(incident.id, group.id)
    payload["relation_type"] = "symptom"
    assert client.patch(path, headers=headers, json=payload).status_code == 404
    replacement = core.link_alert_group(incident.id, group.id)
    assert client.patch(path, headers=headers, json=payload).status_code == 409
    payload["link_id"] = replacement.id
    for status in ("closed", "cancelled"):
        Incident.update(workflow_status=status).where(Incident.id == incident.id).execute()
        assert client.patch(path, headers=headers, json=payload).status_code == 409
    assert incident_core_repo.active_link(incident.id, group.id).relation_type == "related"
    assert Incident.get_by_id(incident.id).row_version == incident.row_version


def test_link_preview_conflicts_preserve_the_current_link_and_history(client, admin_headers):
    team = create_team(create_group())
    group = _alert_group(team)
    incident = Incident.create(team=team, title="Database outage")
    collection = f"/api/incidents/{incident.id}/alert-groups"
    target = f"{collection}/{group.id}"
    payload = {"alert_group_id": group.id, "relation_type": "symptom", "row_version": incident.row_version}
    current = core.update_incident(incident.id, expected_version=incident.row_version, title="Updated outage")
    assert client.post(collection, json=payload, headers=admin_headers).status_code == 409
    assert incident_core_repo.active_link(incident.id, group.id) is None

    payload["row_version"] = current.row_version
    created = client.post(collection, json=payload, headers=admin_headers)
    assert created.status_code == 201
    observed = {"link_id": created.json["id"], "row_version": current.row_version}
    assert client.post(collection, json=payload, headers=admin_headers).json["id"] == observed["link_id"]
    assert client.post(collection, json={**payload, "relation_type": "primary"}, headers=admin_headers).status_code == 409
    assert client.delete(target, query_string={**observed, "row_version": 1}, headers=admin_headers).status_code == 409
    assert client.delete(target, query_string={**observed, "link_id": "invalid"}, headers=admin_headers).status_code == 400
    removed = client.delete(target, query_string=observed, headers=admin_headers)
    assert removed.status_code == 200 and removed.json["link"]["active"] is False

    replacement = core.link_alert_group(incident.id, group.id, relation_type="duplicate")
    assert client.delete(target, query_string=observed, headers=admin_headers).status_code == 409
    assert incident_core_repo.active_link(incident.id, group.id).id == replacement.id
    assert AlertGroup.get_by_id(group.id).status == group.status
    assert IncidentEvent.select().where(IncidentEvent.event_type == "incident_group_linked").count() == 2
    assert AuditLog.select().where(AuditLog.action == "incident.group_unlink").count() == 1


def test_link_preview_rejects_group_merged_after_selection(client, admin_headers):
    team = create_team(create_group())
    group = _alert_group(team)
    incident = Incident.create(team=team, title="Database outage")
    payload = {"alert_group_id": group.id, "row_version": incident.row_version}
    AlertGroup.update(status="merged", merged_into=_alert_group(team)).where(AlertGroup.id == group.id).execute()

    response = client.post(f"/api/incidents/{incident.id}/alert-groups", headers=admin_headers, json=payload)

    assert response.status_code == 409
    assert response.json["message"] == "the selected alert group has been merged"
    assert incident_core_repo.active_link(incident.id, group.id) is None
    assert IncidentEvent.select().count() == AuditLog.select().count() == 0


def test_alert_group_incident_endpoint_returns_null_after_unlink(client, db):
    group = create_group()
    team = create_team(group)
    user = create_user(group=group)
    add_user_to_team(team, user, role="responder")
    headers = _headers(user)

    alert_group = _alert_group(team)
    incident = core.create_incident(
        team_id=team.id,
        title="Operational incident",
        user_id=user.id,
    )
    core.link_alert_group(incident.id, alert_group.id, user_id=user.id)
    core.unlink_alert_group(incident.id, alert_group.id, user_id=user.id)

    response = client.get(
        f"/api/alert-groups/{alert_group.id}/incident",
        headers=headers,
    )
    assert response.status_code == 200, response.get_json()
    assert response.get_json() is None


@pytest.mark.parametrize("method", ["patch", "delete"])
def test_responder_permission_is_rechecked_inside_link_mutation(client, db, monkeypatch, method):
    team = create_team(create_group())
    actor = create_user(group=team.group, group_role="viewer")
    membership = add_user_to_team(team, actor, role="responder")
    incident = Incident.create(team=team, title="Permission change")
    group = _alert_group(team)
    link = core.link_alert_group(incident.id, group.id)
    original_lock = incident_core_repo.lock_incident

    def lock_after_demotion(incident_id):
        membership.role = "viewer"
        membership.save()
        return original_lock(incident_id)

    monkeypatch.setattr(incident_core_repo, "lock_incident", lock_after_demotion)
    path = f"/api/incidents/{incident.id}/alert-groups/{group.id}"
    observed = {"link_id": link.id, "row_version": incident.row_version}
    if method == "patch":
        response = client.patch(path, headers=_headers(actor), json={**observed, "relation_type": "symptom"})
    else:
        response = client.delete(path, headers=_headers(actor), query_string=observed)
    assert response.status_code == 403
    assert incident_core_repo.active_link(incident.id, group.id).relation_type == "related"


def test_link_rejects_alert_group_outside_user_team_scope(client, db):
    own_group = create_group()
    own_team = create_team(own_group)
    foreign_group = create_group()
    foreign_team = create_team(foreign_group)

    user = create_user(group=own_group)
    add_user_to_team(own_team, user, role="responder")
    headers = _headers(user)

    incident = core.create_incident(
        team_id=own_team.id,
        title="Operational incident",
        user_id=user.id,
    )
    foreign_alert_group = _alert_group(foreign_team)

    response = client.post(
        f"/api/incidents/{incident.id}/alert-groups",
        json={
            "alert_group_id": foreign_alert_group.id,
            "relation_type": "related",
        },
        headers=headers,
    )

    assert response.status_code == 403
    assert incident_core_repo.active_link(
        incident.id,
        foreign_alert_group.id,
    ) is None


def test_foreign_team_user_cannot_read_or_unlink_incident_links(client, db):
    own_group = create_group()
    own_team = create_team(own_group)
    foreign_group = create_group()
    foreign_team = create_team(foreign_group)

    owner = create_user(group=own_group)
    add_user_to_team(own_team, owner, role="responder")

    foreign_user = create_user(group=foreign_group)
    add_user_to_team(foreign_team, foreign_user, role="responder")
    foreign_headers = _headers(foreign_user)

    alert_group = _alert_group(own_team)
    incident = core.create_incident(
        team_id=own_team.id,
        title="Operational incident",
        user_id=owner.id,
    )
    core.link_alert_group(
        incident.id,
        alert_group.id,
        user_id=owner.id,
    )

    list_response = client.get(
        f"/api/incidents/{incident.id}/alert-groups",
        headers=foreign_headers,
    )
    assert list_response.status_code == 403

    unlink_response = client.delete(
        f"/api/incidents/{incident.id}/alert-groups/{alert_group.id}",
        headers=foreign_headers,
    )
    assert unlink_response.status_code == 403

    assert incident_core_repo.active_link(
        incident.id,
        alert_group.id,
    ) is not None


def test_incident_detail_and_link_list_hide_foreign_team_signals(client, db):
    """A readable Incident does not imply visibility of its technical sources."""
    from app.modules.db.models import IncidentAlertGroupLink

    own_group = create_group()
    own_team = create_team(own_group)
    foreign_group = create_group()
    foreign_team = create_team(foreign_group)
    viewer = create_user(group=own_group, group_role="viewer")
    add_user_to_team(own_team, viewer, role="responder")
    headers = _headers(viewer)
    incident = core.create_incident(team_id=own_team.id, title="Mixed-team incident")
    own_signal = _alert_group(own_team)
    private_signal = _alert_group(foreign_team)
    private_signal.title = "Confidential foreign team's alert"
    private_signal.save()
    IncidentAlertGroupLink.create(incident=incident, alert_group=own_signal, relation_type="related")
    IncidentAlertGroupLink.create(incident=incident, alert_group=private_signal, relation_type="related")

    for endpoint in (f"/api/incidents/{incident.id}",
                     f"/api/incidents/{incident.id}/alert-groups"):
        response = client.get(endpoint, headers=headers)
        assert response.status_code == 200, response.get_json()
        payload = response.get_json()
        links = payload["alert_groups"] if isinstance(payload, dict) else payload
        assert [link["alert_group_id"] for link in links] == [own_signal.id]
        assert "Confidential foreign team's alert" not in response.get_data(as_text=True)


def test_incident_link_operations_reject_foreign_team_and_unscoped_signals(client, db):
    from app.modules.db.models import IncidentAlertGroupLink

    own_group = create_group()
    own_team = create_team(own_group)
    foreign_group = create_group()
    foreign_team = create_team(foreign_group)
    operator = create_user(group=own_group, group_role="viewer")
    add_user_to_team(own_team, operator, role="responder")
    headers = _headers(operator)
    incident = core.create_incident(team_id=own_team.id, title="Cross-team restriction")
    private_signal = _alert_group(foreign_team)
    unscoped = _alert_group(own_team)
    unscoped.team = None
    unscoped.save()

    for signal in (private_signal, unscoped):
        link_response = client.post(
            f"/api/incidents/{incident.id}/alert-groups",
            json={"alert_group_id": signal.id, "relation_type": "related"},
            headers=headers,
        )
        assert link_response.status_code in (403, 404), link_response.get_json()
        link = IncidentAlertGroupLink.create(incident=incident, alert_group=signal, relation_type="related")
        edit = client.patch(
            f"/api/incidents/{incident.id}/alert-groups/{signal.id}", headers=headers,
            json={"link_id": link.id, "row_version": incident.row_version, "relation_type": "symptom"},
        )
        assert edit.status_code == 403
        unlink_response = client.delete(
            f"/api/incidents/{incident.id}/alert-groups/{signal.id}", headers=headers,
        )
        assert unlink_response.status_code in (403, 404), unlink_response.get_json()
        assert IncidentAlertGroupLink.select().where(
            IncidentAlertGroupLink.incident == incident.id,
            IncidentAlertGroupLink.alert_group == signal.id,
            IncidentAlertGroupLink.removed_at.is_null(True),
        ).exists()


def test_incident_activity_does_not_expose_foreign_team_comments(client, db):
    from app.modules.db.models import AlertComment, IncidentAlertGroupLink

    own_group = create_group()
    own_team = create_team(own_group)
    foreign_group = create_group()
    foreign_team = create_team(foreign_group)
    viewer = create_user(group=own_group, group_role="viewer")
    add_user_to_team(own_team, viewer, role="responder")
    incident = core.create_incident(team_id=own_team.id, title="Activity scope")
    private_signal = _alert_group(foreign_team)
    IncidentAlertGroupLink.create(incident=incident, alert_group=private_signal, relation_type="related")
    AlertComment.create(group=private_signal, user=viewer, body="FOREIGN_CONFIDENTIAL_ACTIVITY")

    response = client.get(f"/api/incidents/{incident.id}/activity", headers=_headers(viewer))
    assert response.status_code == 200, response.get_json()
    assert "FOREIGN_CONFIDENTIAL_ACTIVITY" not in response.get_data(as_text=True)
    assert all(entry.get("source_id") != private_signal.id or
               entry.get("source_type") != "AlertGroup" for entry in response.get_json())

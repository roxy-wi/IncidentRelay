"""Drafts remain proposals until an authorized responder makes a decision."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from importlib import import_module
from threading import Barrier
from unittest.mock import patch

import pytest

from app.login import create_access_token
from app.modules.common import utc_now
from app.modules.db.models import (
    AlertEvent, AlertGroup, AlertGroupReview, AlertRoute, AuditLog, Incident, IncidentAlertGroupLink, IncidentDraft,
    IncidentEvent, IncidentNotificationDelivery, IncidentStakeholder, OrchestrationExecution,
)
from app.services.alerts.lifecycle import upsert_alert
from app.services.incidents import core
from app.services.orchestration.pending import process_due_pending_events
from app.services.orchestration.simulator import simulate_event
from tests.factories import add_user_to_team, create_group, create_route, create_service, create_team, create_user
from tests.orchestration.test_orchestration_runtime import _always, _incident_result, _incident_signal, _publish
from tests.security.test_token_authorization import personal_token


def _setup(*extra, mode="active"):
    team = create_team(create_group())
    service = create_service(team)
    route = create_route(team, service=service, group_by=["host"])
    rule = _publish(team.group, _always([{"type": "create_incident_draft"}, *extra]), mode=mode)
    return rule, _incident_signal(route)


def _url(draft, decision="confirm"):
    return f"/api/alert-groups/{draft.alert_group_id}/incident-drafts/{draft.id}/{decision}"


def test_draft_confirmation_is_explicit_atomic_and_retry_safe(client, admin_headers, admin_user):
    rule, signal = _setup({"type": "declare_incident"})
    preview = simulate_event(rule.id, signal, version_id=rule.active_version_id)
    assert preview["selected"]["incident_automation"] == "would_draft"
    assert not IncidentDraft.select().exists()
    initial = upsert_alert(dict(signal))
    assert _incident_result() == {"outcome": "drafted", "incident_id": None}
    assert upsert_alert(dict(signal)).group_id == initial.group_id
    assert _incident_result()["outcome"] == "draft_pending"
    assert IncidentDraft.select().count() == 1
    draft = IncidentDraft.get()
    assert draft.origin["version_id"] == rule.active_version_id
    assert draft.state == "pending" and draft.incident_id is None
    assert not Incident.select().exists() and not IncidentAlertGroupLink.select().exists()
    assert not IncidentEvent.select().exists() and not IncidentStakeholder.select().exists()
    assert not IncidentNotificationDelivery.select().exists()
    assert client.get("/api/incidents", headers=admin_headers).json["items"] == []
    detail = f"/api/alert-groups/{initial.group_id}"
    proposed = client.get(detail, headers=admin_headers).json["incident_draft"]
    assert proposed["id"] == str(draft.id) and proposed["title"] == signal["title"]
    assert "origin" not in proposed
    data = {"title": "Payment outage", "priority": "p1", "description": "Investigate"}
    with patch("app.services.incidents.drafts.notify_stakeholders") as notify:
        response = client.post(_url(draft), headers=admin_headers, json=data)
        assert response.status_code == 200, response.json
        assert client.post(_url(draft), headers=admin_headers, json=data).json == response.json
        notify.assert_called_once()
    assert client.post(_url(draft, "dismiss"), headers=admin_headers).status_code == 409
    assert client.get(detail, headers=admin_headers).json["incident_draft"] is None
    assert Incident.select().count() == 1 and IncidentAlertGroupLink.select().count() == 1
    incident = Incident.get()
    assert response.json["incident_id"] == incident.id
    assert incident.title == data["title"] and incident.priority.slug == "p1"
    assert incident.description == data["description"] and incident.declared_by_id == admin_user.id
    assert incident.team_id == initial.group.team_id and incident.service_id == initial.group.service_id
    assert IncidentAlertGroupLink.get().relation_type == "primary"
    assert AlertGroup.get_by_id(initial.group_id).status == "firing"
    assert IncidentDraft.get().decided_by_id == admin_user.id
    assert AuditLog.get(AuditLog.action == "incident.draft.confirmed").user_id == admin_user.id
    assert AuditLog.get(AuditLog.action == "incident.draft.created").user_id is None
    assert AlertEvent.select().where(AlertEvent.event_type == "incident_draft_created").count() == 1


def test_dismissal_survives_repeats_and_queue_is_filtered_before_pagination(client, admin_headers):
    _, signal = _setup()
    first = upsert_alert(dict(signal))
    draft = IncidentDraft.get()
    second = upsert_alert({**signal, "dedup_key": "second", "labels": {"host": "second"}})
    assert first.group_id != second.group_id
    url = "/api/alert-groups?incident_draft=1&page_size=1&sort=id&order=asc"
    page = client.get(url, headers=admin_headers).json
    assert page["pagination"]["total_items"] == 2 and page["items"][0]["has_incident_draft"]
    for _ in range(2):
        response = client.post(_url(draft, "dismiss"), headers=admin_headers)
        assert response.status_code == 200 and response.json["state"] == "dismissed"
    assert client.post(_url(draft), headers=admin_headers).status_code == 409
    upsert_alert(signal)
    assert _incident_result()["outcome"] == "draft_dismissed"
    page = client.get(url, headers=admin_headers).json
    assert page["pagination"]["total_items"] == 1 and page["items"][0]["id"] == second.group_id
    assert AuditLog.select().where(AuditLog.action == "incident.draft.dismissed").count() == 1
    assert not Incident.select().exists()


@pytest.mark.parametrize("reason", ["resolved", "linked", "similar"])
def test_confirm_rechecks_current_state(client, admin_headers, reason):
    _, signal = _setup()
    result = upsert_alert(dict(signal))
    draft = IncidentDraft.get()
    if reason == "resolved":
        upsert_alert({**signal, "status": "resolved"})
    elif reason == "linked":
        core.create_incident_from_alert_group(result.group_id, title="Manual")
    else:
        core.create_incident(team_id=draft.team_id, service_id=draft.service_id, title=draft.title)
    response = client.post(_url(draft), headers=admin_headers)
    assert response.status_code == 409, response.json
    assert Incident.select().count() == int(reason != "resolved")
    if reason != "similar":
        assert not client.get("/api/alert-groups?incident_draft=1", headers=admin_headers).json["items"]


def test_draft_permissions_and_token_bounds(client, admin_user):
    _, signal = _setup()
    upsert_alert(signal)
    draft = IncidentDraft.get()
    viewer = create_user(group=draft.team.group, group_role="viewer")
    add_user_to_team(draft.team, viewer, "viewer")
    auth = {"Authorization": f"Bearer {create_access_token(viewer)[0]}"}
    for decision in ("confirm", "dismiss"):
        assert client.post(_url(draft, decision), headers=auth).status_code == 403
    limited, _ = personal_token(admin_user, scopes=["alerts:read", "alerts:write"])
    assert client.get("/api/alert-groups?incident_draft=1", headers=limited).status_code == 403
    assert client.get(f"/api/alert-groups/{draft.alert_group_id}", headers=limited).json["incident_draft"] is None
    assert client.post(_url(draft), headers=limited).status_code == 403
    assert not Incident.select().exists()
    allowed, _ = personal_token(admin_user, scopes=["alerts:write", "incidents:write"])
    assert client.post(_url(draft), headers=allowed).status_code == 200


@pytest.mark.parametrize("mode", ["pause", "shadow", "suppress", "similar"])
def test_draft_creation_follows_orchestration_and_similarity_checks(db, mode):
    extra = {"pause": [{"type": "pause", "seconds": 30}], "suppress": [{"type": "suppress"}]}
    _, signal = _setup(*extra.get(mode, []), mode="shadow" if mode == "shadow" else "active")
    if mode == "similar":
        route = AlertRoute.get_by_id(signal["forced_route_id"])
        core.create_incident(team_id=route.team_id, service_id=route.service_id, title=signal["title"])
    upsert_alert(signal)
    assert not IncidentDraft.select().exists()
    if mode == "pause":
        assert process_due_pending_events(now=utc_now() + timedelta(minutes=2))["activated"] == 1
        assert IncidentDraft.select().count() == 1
    if mode == "shadow":
        assert "incident_automation" not in OrchestrationExecution.get().trace_json


@pytest.mark.parametrize(("matching", "planned", "outcome"), [
    (0, "would_draft", "drafted"),
    (1, "would_link", "linked"),
    (2, "ambiguous", "ambiguous"),
])
def test_draft_with_attachment_and_classification_requires_a_real_link(db, matching, planned, outcome):
    rule, signal = _setup(
        {"type": "attach_to_open_incident"},
        {"type": "set_alert_group_classification", "classification": "incident"},
    )
    route = AlertRoute.get_by_id(signal["forced_route_id"])
    for _ in range(matching):
        core.create_incident(team_id=route.team_id, service_id=route.service_id, title=signal["title"])
    preview = simulate_event(rule.id, signal, version_id=rule.active_version_id)
    assert preview["selected"]["incident_automation"] == planned
    assert preview["selected"]["classification_automation"]["outcome"] == (
        "would_classify" if matching == 1 else "link_required"
    )
    upsert_alert(signal)
    assert _incident_result()["outcome"] == outcome
    assert IncidentDraft.select().exists() == (matching == 0)
    assert IncidentAlertGroupLink.select().exists() == (matching == 1)
    assert AlertGroupReview.select().exists() == (matching == 1)
    assert Incident.select().count() == matching


def test_draft_for_reassigned_service_is_no_longer_actionable(client, admin_headers):
    _, signal = _setup()
    upsert_alert(signal)
    draft = IncidentDraft.get()
    service = draft.service
    service.team = create_team(draft.team.group)
    service.save()
    assert not client.get("/api/alert-groups?incident_draft=1", headers=admin_headers).json["items"]
    assert client.get(f"/api/alert-groups/{draft.alert_group_id}", headers=admin_headers).json["incident_draft"] is None
    for action in ("confirm", "dismiss"):
        assert client.post(_url(draft, action), headers=admin_headers).status_code == 409
    assert not Incident.select().exists()


def test_responder_can_confirm_without_service_and_other_teams_cannot(client):
    team = create_team(create_group())
    _publish(team.group, _always([{"type": "create_incident_draft"}]))
    upsert_alert(_incident_signal(create_route(team)))
    draft = IncidentDraft.get()
    responder = create_user(group=team.group, group_role="viewer")
    add_user_to_team(team, responder, "responder")
    wrong_team = create_team(team.group)
    add_user_to_team(wrong_team, responder, "responder")
    limited, _ = personal_token(responder, team=wrong_team)
    assert client.post(_url(draft), headers=limited).status_code == 403
    assert not client.get("/api/alert-groups?incident_draft=1", headers=limited).json["items"]
    auth = {"Authorization": f"Bearer {create_access_token(responder)[0]}"}
    assert client.get("/api/alert-groups?incident_draft=1", headers=auth).json["items"][0]["has_incident_draft"]
    assert client.post(_url(draft), headers=auth, json={"title": "   "}).status_code == 400
    assert client.post(_url(draft), headers=auth).status_code == 200
    incident = Incident.get()
    assert incident.service_id is None and incident.declared_by_id == responder.id


def test_draft_migration_preserves_data(db):
    migration = import_module("app.migrations.20261218010000_incident_drafts")
    migration.downgrade()
    migration.upgrade()
    migration.upgrade()
    _, signal = _setup()
    upsert_alert(signal)
    with pytest.raises(RuntimeError, match="stored Incident drafts"):
        migration.downgrade()
    assert IncidentDraft.select().count() == 1


def test_failed_audit_rolls_back_incident_and_decision(client, admin_headers):
    _, signal = _setup()
    upsert_alert(signal)
    draft = IncidentDraft.get()
    with patch("app.services.incidents.drafts.record_audit", side_effect=RuntimeError("audit failed")), \
            patch("app.services.incidents.drafts.notify_stakeholders") as notify:
        assert client.post(_url(draft), headers=admin_headers, json={}).status_code == 500
        notify.assert_not_called()
    assert IncidentDraft.get().state == "pending"
    assert not Incident.select().exists() and not IncidentAlertGroupLink.select().exists()
    assert not AuditLog.select().where(AuditLog.action == "incident.declare").exists()
    assert not AlertEvent.select().where(AlertEvent.event_type == "incident_draft_confirmed").exists()
    assert client.post(_url(draft), headers=admin_headers, json={}).status_code == 200


def test_reopened_group_requires_its_own_draft_confirmation(client, admin_headers):
    _, signal = _setup({"type": "set_grouping", "reopen_window_seconds": 300})
    first = upsert_alert(dict(signal))
    stale = IncidentDraft.get()
    upsert_alert({**signal, "status": "resolved"})
    assert upsert_alert(dict(signal)).group_id == first.group_id
    current = IncidentDraft.get(IncidentDraft.id != stale.id)
    assert current.episode_id != stale.episode_id
    assert client.post(_url(stale), headers=admin_headers).status_code == 409
    assert client.post(_url(stale, "dismiss"), headers=admin_headers).status_code == 409
    assert client.post(_url(current), headers=admin_headers).status_code == 200


@pytest.mark.parametrize("same_draft", [True, False])
def test_simultaneous_confirmations_create_one_incident(app, admin_headers, same_draft):
    _, signal = _setup()
    upsert_alert(dict(signal))
    first = IncidentDraft.get()
    second = first
    if not same_draft:
        upsert_alert({**signal, "dedup_key": "second", "labels": {"host": "second"}})
        second = IncidentDraft.get(IncidentDraft.id != first.id)
    barrier = Barrier(2)

    def submit(url):
        with app.test_client() as client:
            barrier.wait(timeout=10)
            response = client.post(url, headers=admin_headers, json={})
            return response.status_code, response.json.get("incident_id")

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = [pool.submit(submit, _url(draft)) for draft in (first, second)]
        responses = [future.result(timeout=15) for future in results]
    assert sorted(status for status, _ in responses) == [200, 200 if same_draft else 409]
    assert {pk for status, pk in responses if status == 200} == {Incident.get().id}
    assert Incident.select().count() == IncidentAlertGroupLink.select().count() == 1
    assert AuditLog.select().where(AuditLog.action == "incident.draft.confirmed").count() == 1

from concurrent.futures import ThreadPoolExecutor
from importlib import import_module
from threading import Barrier
from unittest.mock import patch

import pytest

from app.login import create_access_token
from app.api.openapi.spec import build_openapi_spec
from app.modules.db import tokens_repo
from app.modules.db.models import AlertEvent, AlertGroup, AlertGroupReview, AuditLog, Incident, IncidentAlertGroupLink
from app.modules.token_hashing import hash_token
from tests.factories import add_user_to_team, create_group, create_team, create_user, unique


def signal(team):
    key = unique("classification")
    return AlertGroup.create(team=team, source="manual", group_key=key, group_key_hash=key, title=key)


def path(group):
    return f"/api/alert-groups/{group.id}/classification"


def headers(user):
    return {"Authorization": f"Bearer {create_access_token(user)[0]}"}


def team_token(user, team, *scopes):
    raw = unique("classification-token")
    token = tokens_repo.create_api_token(
        "review", raw[:8], hash_token(raw), list(scopes), user_id=user.id, team_id=team.id,
    )
    return {"Authorization": f"Bearer {raw}"}, token


@pytest.mark.parametrize("outcome", ["false_positive", "known_issue", "no_action_required",
                                    "planned_activity", "test_alert", "other"])
def test_optional_review_records_author_time_and_history(client, admin_user, admin_headers, outcome):
    admin_user.color = "#274b7a"
    admin_user.save()
    group = signal(create_team(create_group()))
    url = path(group)
    assert client.get(url, headers=admin_headers).get_json()["version"] == 0
    data = {"classification": outcome, "version": 0, "note": "Initial review"}
    saved = client.put(url, headers=admin_headers, json=data)
    assert saved.status_code == 200, saved.get_json()
    review = saved.get_json()
    assert review["classified_by_id"] == admin_user.id
    assert review["classified_by_color"] == admin_user.color
    assert review["classified_at"].endswith("Z")
    assert review["version"] == 1
    assert client.put(url, headers=admin_headers, json={**data, "version": 1}).get_json() == review
    stale = client.put(url, headers=admin_headers, json=data)
    assert stale.status_code == 409
    assert (stale.json["error"], stale.json["reason"]) == ("conflict", "version_changed")
    changed = client.put(url, headers=admin_headers, json={**data, "version": 1, "note": "Updated"}).get_json()
    detail = client.get(f"/api/alert-groups/{group.id}", headers=admin_headers).get_json()
    assert detail["review"] == changed
    assert detail["status"] == group.status
    stale_clear = client.delete(url + "?version=1", headers=admin_headers)
    assert stale_clear.status_code == 409
    assert stale_clear.json["reason"] == "version_changed"
    cleared = client.delete(url + "?version=2", headers=admin_headers).get_json()
    assert cleared["classification"] is cleared["classified_at"] is cleared["classified_by_id"] is None
    assert cleared["classified_by_color"] is None
    assert cleared["version"] == 3
    assert client.delete(url + "?version=3", headers=admin_headers).get_json() == cleared
    assert [e.event_type for e in AlertEvent.select().order_by(AlertEvent.id)] == [
        "alert_classification_set", "alert_classification_changed", "alert_classification_cleared",
    ]
    assert [a.action for a in AuditLog.select().order_by(AuditLog.id)] == [
        "alert_group.classification.set", "alert_group.classification.changed", "alert_group.classification.cleared",
    ]


def test_inbox_classification_filters_before_pagination_and_respects_team_access(client):
    team = create_team(create_group())
    user = create_user(group=team.group, group_role="viewer")
    add_user_to_team(team, user, "viewer")
    auth = headers(user)
    new, reviewed, cleared, known = [signal(team) for _ in range(4)]
    foreign = signal(create_team(create_group()))
    AlertGroupReview.create(group=reviewed, classification="false_positive", note="Review note")
    AlertGroupReview.create(group=cleared, classification=None, version=2)
    AlertGroupReview.create(group=known, classification="known_issue")
    AlertGroupReview.create(group=foreign, classification="false_positive")
    known.status = "resolved"
    known.save()

    def inbox(query=""):
        response = client.get("/api/alert-groups?sort=id&order=asc" + query, headers=auth)
        assert response.status_code == 200, response.get_json()
        return response.get_json()

    def outcomes(page):
        return [(item["id"], item["classification"]) for item in page["items"]]

    assert outcomes(inbox()) == [
        (new.id, None), (reviewed.id, "false_positive"), (cleared.id, None), (known.id, "known_issue"),
    ]
    assert outcomes(inbox("&classification=none")) == [(new.id, None), (cleared.id, None)]
    both = inbox("&classification=known_issue,false_positive")
    assert outcomes(both) == [(reviewed.id, "false_positive"), (known.id, "known_issue")]
    assert both["summary"]["resolved"] == 1
    assert outcomes(inbox("&classification=known_issue,false_positive&status=resolved")) == [
        (known.id, "known_issue"),
    ]
    page = inbox("&classification=none&classification=false_positive&page=2&page_size=1")
    assert outcomes(page) == [(reviewed.id, "false_positive")]
    assert page["pagination"]["total_items"] == page["summary"]["total"] == 3
    assert page["pagination"]["total_pages"] == 3
    assert "review" not in page["items"][0]
    assert "Review note" not in str(page["items"][0])
    assert client.get("/api/alert-groups?classification=unknown", headers=auth).status_code == 400


def test_required_policy_blocks_manual_resolution_until_reviewed(client, admin_headers, classification_prompt):
    team = create_team(create_group())
    team.classification_policy = "required_before_manual_close"
    team.save()
    group = signal(team)
    resolve = f"/api/alert-groups/{group.id}/resolve"
    with patch("app.services.alerts.actions.update_alert_messages") as notify:
        blocked = client.post(resolve, headers=admin_headers)
        assert blocked.status_code == 409 and blocked.json["error"] == "classification_required"
        assert blocked.json["message"] == classification_prompt
        assert AlertGroup.get_by_id(group.id).status == "firing"
        assert not AlertEvent.select().exists()
        assert not AuditLog.select().where(AuditLog.action == "alert_group.resolve").exists()
        notify.assert_not_called()
        assert client.put(path(group), headers=admin_headers,
                          json={"version": 0, "classification": "known_issue"}).status_code == 200
        assert client.post(resolve, headers=admin_headers).json["status"] == "resolved"
        assert client.delete(path(group) + "?version=1", headers=admin_headers).json["review_required"]
        assert client.post(resolve, headers=admin_headers).status_code == 200
        notify.assert_called_once()


def test_off_policy_preserves_existing_assessment_and_allows_unclassified_resolution(client, admin_headers):
    team = create_team(create_group())
    group = signal(team)
    assert client.put(path(group), headers=admin_headers, json={"version": 0, "classification": "other"}).status_code == 200
    team.classification_policy = "off"
    team.save()
    existing = client.get(path(group), headers=admin_headers).json
    assert existing["classification"] == "other" and not existing["can_classify"]
    disabled = client.delete(path(group) + "?version=1", headers=admin_headers)
    assert disabled.status_code == 409
    assert disabled.json["reason"] == "disabled"
    assert client.put(path(group), headers=admin_headers, json={"version": 1, "classification": "test_alert"}).status_code == 409
    unclassified = signal(team)
    assert client.post(f"/api/alert-groups/{unclassified.id}/resolve", headers=admin_headers).status_code == 200
    assert not client.get(path(unclassified), headers=admin_headers).json["review_required"]


def test_review_queue_filters_before_pagination_without_exposing_other_teams(client):
    team = create_team(create_group())
    foreign = create_team(create_group())
    reader = create_user(group=team.group, group_role="viewer")
    add_user_to_team(team, reader, "viewer")
    for owner in (team, foreign):
        owner.classification_policy = "required_before_manual_close"
        owner.save()
    pending, cleared, classified, hidden = (signal(owner) for owner in (team, team, team, foreign))
    signal(team)  # An active group has no pending post-resolution review.
    for group in (pending, cleared, classified, hidden):
        group.status = "resolved"
        group.save()
    AlertGroupReview.create(group=cleared, version=2)
    AlertGroupReview.create(group=classified, classification="known_issue")
    url = "/api/alert-groups?classification=review_required&sort=id&order=asc&page_size=1"
    page = client.get(url, headers=headers(reader)).json
    assert page["pagination"]["total_items"] == page["summary"]["resolved"] == 2
    assert page["items"][0]["id"] == pending.id and page["items"][0]["review_required"] is True
    assert client.get(url + "&page=2", headers=headers(reader)).json["items"][0]["id"] == cleared.id
    team.classification_policy = "optional"
    team.save()
    assert client.get(url, headers=headers(reader)).json["items"] == []


def test_duplicate_requires_a_readable_canonical_target(client, admin_headers):
    own, other = create_team(create_group()), create_team(create_group())
    a, b = signal(own), signal(other)
    responder = create_user(group=own.group, group_role="viewer")
    add_user_to_team(own, responder, "responder")
    data = {"version": 0, "classification": "duplicate"}
    for invalid in ({}, {"incident_id": 12, "canonical_group_id": b.id}):
        assert client.put(path(a), headers=admin_headers, json={**data, **invalid}).status_code == 400
    self_target = client.put(path(a), headers=admin_headers, json={**data, "canonical_group_id": a.id})
    assert self_target.status_code == 400
    assert self_target.json["reason"] == "self_target"
    choice = {**data, "canonical_group_id": b.id}
    assert client.put(path(a), headers=headers(responder), json=choice).status_code == 404
    assert client.put(path(a), headers=admin_headers, json=choice).get_json()["canonical_group_id"] == b.id
    assert client.get(path(a), headers=headers(responder)).get_json()["canonical_group_id"] is None
    rejected = client.put(path(b), headers=admin_headers, json={**data, "canonical_group_id": a.id})
    assert rejected.status_code == 400
    assert (rejected.json["error"], rejected.json["reason"]) == ("validation_error", "target_is_duplicate")
    assert not AlertGroupReview.select().where(AlertGroupReview.group == b.id).exists()
    incident = Incident.create(team=other, title="Canonical")
    in_use = client.put(path(b), headers=admin_headers, json={**data, "incident_id": incident.id})
    assert in_use.status_code == 409
    assert in_use.json["reason"] == "canonical_in_use"
    changed = client.put(path(a), headers=admin_headers, json={**data, "version": 1, "incident_id": incident.id})
    assert changed.get_json()["incident_id"] == incident.id
    assert not IncidentAlertGroupLink.select().exists()
    assert client.get(path(a), headers=headers(responder)).get_json()["incident_id"] is None


def test_permissions_and_incident_token_scope(client, db):
    team = create_team(create_group())
    group = signal(team)
    user = create_user(group=team.group, group_role="viewer")
    add_user_to_team(team, user, "viewer")
    data = {"version": 0, "classification": "known_issue"}
    assert not client.get(path(group), headers=headers(user)).get_json()["can_classify"]
    assert client.put(path(group), headers=headers(user), json=data).status_code == 403
    editor = create_user(group=team.group, group_role="editor")
    assert client.put(path(group), headers=headers(editor), json=data).status_code == 200
    add_user_to_team(team, editor, "responder")
    scoped, token = team_token(editor, team, "alerts:write", "incidents:read")
    incident = Incident.create(team=team, title="Existing")
    response = client.put(path(group), headers=scoped, json={
        "version": 1, "classification": "incident", "incident_id": incident.id,
    })
    assert response.status_code == 403
    assert not IncidentAlertGroupLink.select().exists()
    assert client.put(path(group), headers=scoped, json={**data, "version": 1, "note": "Token review"}).status_code == 200
    audit = AuditLog.get(AuditLog.action == "alert_group.classification.changed")
    assert audit.user_id == editor.id and audit.api_token_id == token.id
    assert audit.data["source"] == "api"
    outside = signal(create_team(team.group))
    assert client.put(path(outside), headers=scoped, json=data).status_code == 403
    authorized, _ = team_token(editor, team, "alerts:write", "incidents:read", "incidents:write")
    linked = client.put(path(group), headers=authorized, json={
        "version": 2, "classification": "incident", "incident_id": incident.id,
    })
    assert linked.status_code == 200 and linked.json["incident_id"] == incident.id
    assert IncidentAlertGroupLink.get().alert_group_id == group.id


@pytest.mark.parametrize("via_review", [True, False], ids=["classification", "declaration"])
def test_incident_declaration_requires_both_write_scopes(client, via_review):
    team = create_team(create_group())
    source = signal(team)
    responder = create_user(group=team.group, group_role="viewer")
    add_user_to_team(team, responder, "responder")
    url = f"/api/alert-groups/{source.id}"

    def declare(auth):
        if via_review:
            return client.put(path(source), headers=auth, json={
                "version": 0, "classification": "incident", "create_incident": True,
            })
        return client.post(url + "/create-incident", headers=auth, json={})

    for scopes in (("alerts:write", "incidents:read"), ("incidents:write",)):
        auth, _ = team_token(responder, team, *scopes)
        assert declare(auth).status_code == 403
        assert not Incident.select().exists()
        assert not IncidentAlertGroupLink.select().exists()
        assert not AlertGroupReview.select().exists()
        assert not AlertEvent.select().exists()
        assert not AuditLog.select().where(AuditLog.action == "incident.declare").exists()

    auth, _ = team_token(responder, team, "alerts:write", "incidents:write")
    response = declare(auth)
    assert response.status_code == (200 if via_review else 201), response.json
    link = IncidentAlertGroupLink.get()
    assert link.alert_group_id == source.id and link.incident_id == Incident.get().id
    if via_review:
        assert response.json["incident_id"] is None  # The write scopes do not grant read access.
    for scope in ("alerts:read", "incidents:read"):
        auth, _ = team_token(responder, team, scope)
        assert client.get(url + "/incident", headers=auth).status_code == 403
    auth, _ = team_token(responder, team, "alerts:read", "incidents:read")
    assert client.get(url + "/incident", headers=auth).json["incident"]["id"] == link.incident_id


@pytest.mark.parametrize("revoked", ["incident_scope", "responder_role"])
def test_declaration_rechecks_authority_before_writing(client, monkeypatch, revoked):
    from app.views import alerts_view

    team = create_team(create_group())
    group = signal(team)
    actor = create_user(group=team.group, group_role="viewer")
    membership = add_user_to_team(team, actor, "responder")
    auth, token = team_token(actor, team, "alerts:write", "incidents:write")
    create = alerts_view.create_incident_from_alert_group

    def revoke_then_create(*args, **kwargs):
        if revoked == "incident_scope":
            token.scopes = ["alerts:write"]
            token.save(only=["scopes"])
        else:
            membership.active = False
            membership.save(only=["active"])
        return create(*args, **kwargs)

    monkeypatch.setattr(alerts_view, "create_incident_from_alert_group", revoke_then_create)
    response = client.post(f"/api/alert-groups/{group.id}/create-incident", headers=auth, json={})
    assert response.status_code == 403
    assert not Incident.select().exists()
    assert not IncidentAlertGroupLink.select().exists()
    assert not AuditLog.select().where(AuditLog.action == "incident.declare").exists()


@pytest.mark.parametrize("target_field", ["canonical_group_id", "incident_id"])
@pytest.mark.parametrize("admin", [False, True], ids=["responder", "admin"])
def test_duplicate_target_respects_token_bounds_even_if_user_can_read_both_teams(client, target_field, admin):
    tenant = create_group()
    own, other = create_team(tenant), create_team(tenant)
    actor = create_user(group=tenant, group_role="viewer", is_admin=admin)
    for team in (own, other):
        add_user_to_team(team, actor, "responder")
    source = signal(own)
    if target_field == "incident_id":
        visible, outside = (Incident.create(team=t, title="Canonical") for t in (own, other))
    else:
        visible, outside = signal(own), signal(other)
    assessment = {"classification": "duplicate", target_field: outside.id}
    saved = client.put(path(source), headers=headers(actor), json={**assessment, "version": 0})
    assert saved.status_code == 200 and saved.json[target_field] == outside.id

    auth, _ = team_token(actor, own, "alerts:read", "alerts:write", "incidents:read")
    assert client.get(path(source), headers=auth).json[target_field] is None
    assert client.get(f"/api/alert-groups/{source.id}", headers=auth).json["review"][target_field] is None
    assert client.put(path(source), headers=auth, json={**assessment, "version": 1}).status_code == 404
    assert AlertGroupReview.get().version == 1
    assert AlertEvent.select().count() == 1
    saved = client.put(path(source), headers=auth, json={**assessment, target_field: visible.id, "version": 1})
    assert saved.status_code == 200 and saved.json[target_field] == visible.id


def test_active_incident_link_checks_current_team_of_both_objects(client):
    tenant = create_group()
    original, current = create_team(tenant), create_team(tenant)
    actor = create_user(group=tenant, group_role="viewer", is_admin=True)
    source = signal(original)
    incident = Incident.create(team=original, title="Original team incident")
    IncidentAlertGroupLink.create(alert_group=source, incident=incident)
    AlertGroup.update(team=current).where(AlertGroup.id == source.id).execute()
    url = f"/api/alert-groups/{source.id}/incident"
    for team, status in ((original, 403), (current, 200)):
        auth, _ = team_token(actor, team, "alerts:read", "incidents:read")
        response = client.get(url, headers=auth)
        assert response.status_code == status
        if status == 200:
            assert response.json is None
    assert client.get(url, headers=headers(actor)).json["incident"]["id"] == incident.id
    AlertGroup.update(team=None).where(AlertGroup.id == source.id).execute()
    auth, _ = team_token(actor, original, "alerts:read", "incidents:read")
    assert client.get(url, headers=auth).status_code == 403
    assert client.get(url, headers=headers(actor)).json["incident"]["id"] == incident.id


def test_incident_selection_creation_and_rollback(client, admin_headers):
    team = create_team(create_group())
    group = signal(team)
    missing_target = client.put(path(group), headers=admin_headers, json={"version": 0, "classification": "incident"})
    assert missing_target.status_code == 400
    data = {"version": 0, "classification": "incident", "create_incident": True}
    with (
        patch("app.services.alerts.classification.record_audit", side_effect=RuntimeError("audit failed")) as audit,
        patch("app.services.alerts.classification.notify_stakeholders") as notify,
    ):
        response = client.put(path(group), headers=admin_headers, json=data)
        assert response.status_code == 500, response.get_json()
        audit.assert_called_once()
        notify.assert_not_called()
    assert not Incident.select().exists()
    assert not AlertGroupReview.select().exists()
    assert not AlertEvent.select().exists()
    created = client.put(path(group), headers=admin_headers, json=data)
    assert created.status_code == 200, created.get_json()
    incident_id = created.get_json()["incident_id"]
    assert IncidentAlertGroupLink.get().relation_type == "primary"
    assert client.put(path(group), headers=admin_headers, json=data).status_code == 409
    already_linked = client.put(path(group), headers=admin_headers, json={**data, "version": 1})
    assert already_linked.status_code == 409
    assert already_linked.json["reason"] == "already_linked"
    assert Incident.select().count() == 1
    foreign = signal(create_team(create_group()))
    wrong_team = client.put(path(foreign), headers=admin_headers, json={
        "version": 0, "classification": "incident", "incident_id": incident_id,
    })
    assert wrong_team.status_code == 400
    assert wrong_team.json["reason"] == "incident_team"
    second = signal(team)
    attached = client.put(path(second), headers=admin_headers, json={
        "version": 0, "classification": "incident", "incident_id": incident_id,
    })
    assert attached.status_code == 200
    assert client.delete(path(second) + "?version=1", headers=admin_headers).status_code == 200
    assert IncidentAlertGroupLink.select().where(IncidentAlertGroupLink.removed_at.is_null()).count() == 2


def test_two_reviewers_writing_the_same_version(app, admin_headers):
    group = signal(create_team(create_group()))
    barrier = Barrier(2)

    def submit(outcome):
        with app.test_client() as client:
            barrier.wait(timeout=10)
            return client.put(path(group), headers=admin_headers, json={
                "classification": outcome, "version": 0,
            }).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(submit, ["test_alert", "false_positive"])) == [200, 409]
    assert AlertGroupReview.get().version == 1
    assert AlertEvent.select().count() == 1


def test_review_migration_preserves_existing_groups_and_assessments(client, admin_headers):
    migration = import_module("app.migrations.20261125010000_alert_group_review")
    group = signal(create_team(create_group()))
    migration.downgrade()
    migration.upgrade()
    migration.upgrade()
    assert AlertGroup.get_by_id(group.id).status == group.status
    assert not AlertGroupReview.select().exists()
    client.put(path(group), headers=admin_headers, json={"classification": "other", "version": 0})
    with pytest.raises(RuntimeError, match="stored AlertGroup reviews"):
        migration.downgrade()
    assert AlertGroupReview.get().classification == "other"


def test_concurrent_duplicate_targets_cannot_form_a_cycle(app, admin_headers):
    team = create_team(create_group())
    a, b = signal(team), signal(team)
    barrier = Barrier(2)

    def classify(pair):
        group, target = pair
        with app.test_client() as client:
            barrier.wait(timeout=10)
            return client.put(path(group), headers=admin_headers, json={
                "version": 0, "classification": "duplicate", "canonical_group_id": target.id,
            }).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(classify, [(a, b), (b, a)])) == [200, 400]
    assert AlertGroupReview.select().count() == AlertEvent.select().count() == 1


def test_classification_openapi_matches_detail_contract():
    paths = build_openapi_spec()["paths"]
    resource = paths["/api/alert-groups/{alert_id}/classification"]
    read_schema = resource["get"]["responses"]["200"]["content"]["application/json"]["schema"]
    detail = paths["/api/alert-groups/{alert_id}"]["get"]["responses"]["200"]["content"]["application/json"]["schema"]
    assert detail["properties"]["review"] == read_schema
    update = resource["put"]["requestBody"]["content"]["application/json"]["schema"]
    assert update["required"] == ["version", "classification"]
    assert len(update["properties"]["classification"]["enum"]) == 8
    assert "409" in resource["delete"]["responses"]

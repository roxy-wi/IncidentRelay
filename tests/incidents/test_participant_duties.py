"""Incident assignments across on-call teams and atomic group selection."""

from datetime import datetime, timedelta

import pytest

from app.login import create_access_token
from app.modules.db import tokens_repo
from app.modules.db.models import AuditLog, Incident, IncidentEvent, IncidentResponder, OnCallRole
from app.modules.token_hashing import hash_token
from tests.factories import (
    add_user_to_team, create_group, create_rotation, create_rotation_override, create_team, create_user,
)


def test_duty_options_follow_rotations_but_assignments_stay_with_people(client, admin_headers, monkeypatch):
    group = create_group()
    tech, coordination = create_team(group), create_team(group)
    engineer, lead, cover = [create_user(group=group) for _ in range(3)]
    outsider = create_user(group=create_group())
    add_user_to_team(tech, engineer)
    add_user_to_team(coordination, lead)
    duty = OnCallRole.create(team=coordination, slug="duty-lead", name="Duty lead")
    now = datetime(2026, 12, 9, 8)
    monkeypatch.setattr("app.services.incidents.participants.utc_now", lambda: now)

    def schedule(team, user, role):
        rotation = create_rotation(team, users=[user], start_at=now - timedelta(days=1))
        rotation.on_call_role = role
        rotation.save()
        return rotation

    schedule(tech, engineer, "primary")
    schedule(tech, engineer, "incident_responder")
    schedule(tech, engineer, "incident_responder")
    schedule(tech, outsider, "customer_communications")
    schedule(tech, engineer, "incident_commander")
    command = schedule(coordination, lead, duty.slug)
    create_rotation_override(command, cover, starts_at=now, ends_at=now + timedelta(hours=1))
    incident = Incident.create(team=tech, title="Network", coordinator={
        "team_id": coordination.id, "role_id": duty.id, "role": duty.slug, "source": "service",
    })
    base = f"/api/incidents/{incident.id}"

    def options():
        response = client.get(base + "/assignment-options", headers=admin_headers)
        assert response.status_code == 200
        return response.json

    initial = options()
    assert initial["at"] == "2026-12-09T08:00:00Z"
    assert initial["default_duties"]["commander"] == duty.id
    custom = next(item for item in initial["duties"] if item["id"] == duty.id)
    assert custom["team_id"] == coordination.id
    assert custom["users"][0]["id"] == cover.id
    assert custom["users"][0]["rotations"][0]["name"] == command.name
    assert {key: [u["id"] for u in people] for key, people in initial["on_call"].items()} == {
        "assignee": [engineer.id], "responder": [engineer.id], "commander": [cover.id], "communications": [],
    }
    assert [u["id"] for u in initial["coordinator_members"]] == [lead.id]
    saved = client.post(base + "/participants", headers=admin_headers,
                        json={"role": "commander", "user_id": cover.id})
    assert saved.status_code == 201
    now += timedelta(hours=1)
    assert [u["id"] for u in options()["on_call"]["commander"]] == [lead.id]
    assert client.get(base + "/participants", headers=admin_headers).json[0]["user_id"] == cover.id

    coordination.group = outsider.active_group_id
    coordination.save()
    assert options()["on_call"]["commander"] == []
    assert options()["coordinator_members"] == []


def test_batch_participants_are_atomic_and_single_api_still_works(client, admin_headers):
    group = create_group()
    team = create_team(group)
    first, second, third = [create_user(group=group) for _ in range(3)]
    incident = Incident.create(team=team, title="Checkout")
    url = f"/api/incidents/{incident.id}/participants"

    def batch(*ids, role="responder"):
        return client.post(url + "/batch", headers=admin_headers, json={"user_ids": ids, "role": role})

    response = batch(first.id, second.id)
    assert response.status_code == 201
    assert [row["user_id"] for row in response.json] == [first.id, second.id]
    assert batch(third.id, first.id).status_code == 409
    assert batch(first.id, second.id).status_code == 409
    assert batch(third.id, create_user(group=create_group()).id).status_code == 400
    assert batch(third.id, 999999).status_code == 404
    assert batch(third.id, second.id, role="commander").status_code == 400
    assert batch(third.id, third.id).status_code == 400
    assert IncidentResponder.select().where(IncidentResponder.incident == incident.id).count() == 2
    assert IncidentEvent.select().where(IncidentEvent.incident == incident.id,
                                        IncidentEvent.event_type == "participant_added").count() == 2
    assert AuditLog.select().where(AuditLog.action == "incident.participant_add").count() == 2
    assert batch(first.id, second.id, role="communications").status_code == 201


@pytest.mark.parametrize("same_group", [True, False])
def test_assignment_controls_require_incident_responder_access(client, same_group):
    group = create_group()
    team = create_team(group)
    viewer = create_user(group=group if same_group else create_group(), group_role="viewer")
    if same_group:
        add_user_to_team(team, viewer, "viewer")
    incident = Incident.create(team=team, title="Network")
    token, _ = create_access_token(viewer)
    headers = {"Authorization": f"Bearer {token}"}
    base = f"/api/incidents/{incident.id}"
    assert client.get(base + "/assignment-options", headers=headers).status_code == 403
    assert client.post(base + "/participants/batch", headers=headers,
                       json={"user_ids": [viewer.id], "role": "responder"}).status_code == 403


def test_options_respect_token_scopes_and_coordinator_team_boundary(client):
    group = create_group()
    owner, coordination = create_team(group), create_team(group)
    admin = create_user(group=group, is_admin=True)
    lead = create_user(group=group)
    add_user_to_team(coordination, lead)
    create_rotation(coordination, users=[lead])
    incident = Incident.create(team=owner, title="Network", coordinator={
        "team_id": coordination.id, "role": "primary",
    })
    url = f"/api/incidents/{incident.id}/assignment-options"

    def get_options(raw, scopes):
        tokens_repo.create_token(name="Assignment test", token_prefix=raw[:12], token_hash=hash_token(raw),
                                 scopes=scopes, user=admin.id, team=owner.id)
        return client.get(url, headers={"Authorization": f"Bearer {raw}"})

    assert get_options("assignment-test-basic", ["incidents:read"]).status_code == 403
    response = get_options("assignment-test-scoped", ["incidents:read", "teams:read", "rotations:read"])
    assert response.status_code == 200
    assert response.json["on_call"]["commander"] == []
    assert response.json["coordinator_members"] == []
    assert {duty["team_id"] for duty in response.json["duties"]} == {owner.id}

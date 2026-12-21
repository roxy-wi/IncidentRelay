"""Exercise coordinator settings through the catalog and declaration APIs."""

from importlib import import_module

import pytest

from app.login import create_access_token
from app.modules.db.models import Incident, OnCallRole
from app.services.incidents.coordinator import InvalidCoordinator, configured_role_id, set_coordinator
from tests.factories import create_group, create_service, create_team, create_user


def test_coordinator_precedence_and_legacy_updates(client, admin_headers):
    group = create_group()
    owner = create_team(group)
    operations = create_team(group)
    primary = OnCallRole.get(team=operations, slug="primary")
    duty = OnCallRole.create(team=operations, slug="response-lead", name="Response lead")
    group_url = f"/api/groups/{group.id}"
    group_data = {"name": group.name, "slug": group.slug}
    service_data = {"team_id": owner.id, "name": "Payments", "slug": "payments"}
    incident_data = {"team_id": owner.id, "title": "Payment failures"}

    def declare():
        response = client.post("/api/incidents", headers=admin_headers, json=incident_data)
        assert response.status_code == 201, response.json
        return response.json

    assert declare()["coordinator"] is None
    response = client.put(group_url, headers=admin_headers, json={**group_data, "coordinator_role_id": primary.id})
    assert response.status_code == 200 and response.json["coordinator_role_id"] == primary.id
    assert client.put(group_url, headers=admin_headers, json=group_data).json["coordinator_role_id"] == primary.id
    assert declare()["coordinator"]["source"] == "group"

    response = client.post("/api/services", headers=admin_headers, json={**service_data, "coordinator_role_id": duty.id})
    assert response.status_code == 201, response.json
    service_url = f"/api/services/{response.json['id']}"
    incident_data["service_id"] = response.json["id"]
    assert client.put(service_url, headers=admin_headers, json=service_data).json["coordinator_role_id"] == duty.id
    incident = declare()
    assert incident["team_id"] == owner.id
    assert incident["assignee_id"] is None
    assert incident["coordinator"] == {
        "team_id": operations.id, "team_name": operations.name, "role_id": duty.id,
        "role": duty.slug, "role_name": duty.name, "source": "service",
    }
    assert client.put(service_url, headers=admin_headers,
                      json={**service_data, "coordinator_role_id": None}).json["coordinator_role_id"] is None
    assert declare()["coordinator"]["role_id"] == primary.id
    assert client.put(group_url, headers=admin_headers,
                      json={**group_data, "coordinator_role_id": None}).json["coordinator_role_id"] is None
    assert declare()["coordinator"] is None
    assert Incident.get_by_id(incident["id"]).coordinator == incident["coordinator"]


def test_catalog_is_scoped_and_invalid_writes_are_atomic(client, admin_headers):
    group = create_group()
    owner = create_team(group)
    service = create_service(owner)
    foreign = create_team(create_group())
    valid = OnCallRole.get(team=owner, slug="secondary")
    invalid = OnCallRole.get(team=foreign, slug="primary")
    group_url = f"/api/groups/{group.id}"
    service_url = f"/api/services/{service.id}"
    group_data = {"name": group.name, "slug": group.slug}
    service_data = {"name": service.name, "slug": service.slug, "team_id": owner.id}
    choices = client.get(group_url + "/coordinator-roles", headers=admin_headers)
    assert choices.status_code == 200
    assert {row["team_id"] for row in choices.json} == {owner.id}
    outsider = create_user(group=foreign.group)
    token, _ = create_access_token(outsider)
    assert client.get(group_url + "/coordinator-roles",
                      headers={"Authorization": f"Bearer {token}"}).status_code == 403
    for url, data in ((group_url, group_data), (service_url, service_data)):
        assert client.put(url, headers=admin_headers, json={**data, "coordinator_role_id": valid.id}).status_code == 200
        assert client.put(url, headers=admin_headers,
                          json={**data, "name": "Wrong", "coordinator_role_id": invalid.id}).status_code == 400
        assert client.put(url, headers=admin_headers, json=data).json["coordinator_role_id"] == valid.id

    moved = client.put(service_url, headers=admin_headers, json={**service_data, "team_id": foreign.id})
    assert moved.status_code == 200 and moved.json["coordinator_role_id"] is None


@pytest.mark.parametrize("operation", ["update_group", "create_service", "update_service"])
def test_coordinator_error_hides_internal_details(client, admin_headers, monkeypatch, operation):
    group = create_group()
    team = create_team(group)
    role = OnCallRole.get(team=team, slug="primary")

    def reject_coordinator(owner, role_id):
        raise InvalidCoordinator("Internal coordinator diagnostic")

    if operation == "update_group":
        monkeypatch.setattr("app.services.group_management.set_coordinator", reject_coordinator)
        url = f"/api/groups/{group.id}"
        data = {"name": group.name, "slug": group.slug}
    else:
        monkeypatch.setattr("app.services.service_catalog.mutations.set_coordinator", reject_coordinator)
        url = "/api/services"
        data = {"name": "Payments", "slug": "payments", "team_id": team.id}
        if operation == "update_service":
            url += f"/{create_service(team).id}"

    submit = client.post if operation == "create_service" else client.put
    response = submit(url, headers=admin_headers, json={**data, "coordinator_role_id": role.id})
    assert response.status_code == 400
    assert response.json == {
        "error": "validation_error",
        "message": "Select an on-call role from an active team in this group",
    }


def test_coordinator_migration_round_trip(db):
    migration = import_module("app.migrations.20261208010000_incident_coordinator")
    group = create_group()
    team = create_team(group)
    service = create_service(team)

    try:
        migration.downgrade()
    finally:
        migration.upgrade()
    migration.upgrade()
    assert configured_role_id(group) is None and configured_role_id(service) is None
    set_coordinator(group, OnCallRole.get(team=team, slug="primary").id)
    with pytest.raises(RuntimeError, match="discard"):
        migration.downgrade()

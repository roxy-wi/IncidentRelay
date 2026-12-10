"""Verify team role catalogs, scoped assignment and legacy schedule clients."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from app.login import create_access_token
from app.modules.db import rotations_repo
from app.modules.db.models import AuditLog, OnCallRole, Rotation
from app.modules.on_call_roles import BUILTIN_ROLES
from tests.factories import add_user_to_team, create_group, create_rotation, create_team, create_user


def test_team_roles_rotation_assignment_and_legacy_updates(client, admin_headers):
    group = create_group()
    result = client.post("/api/teams", headers=admin_headers, json={
        "group_id": group.id, "slug": "ops", "name": "Operations",
    })
    assert result.status_code == 201
    team_id = result.json["id"]
    other = create_team(group)
    roles_url = "/api/on-call-roles"
    assert {r["slug"]: r["name"] for r in client.get(
        roles_url, headers=admin_headers, query_string={"team_id": team_id},
    ).json} == BUILTIN_ROLES
    role = {"team_id": team_id, "slug": "database_support", "name": "Database support"}
    assert client.post(roles_url, headers=admin_headers, json=role).status_code == 201
    assert client.post(roles_url, headers=admin_headers, json=role).status_code == 409
    assert client.post(roles_url, headers=admin_headers, json={**role, "slug": "primary"}).status_code == 409
    assert client.post(roles_url, headers=admin_headers, json={**role, "slug": "Bad Slug"}).status_code == 400
    base = {"team_id": team_id, "name": "Database", "start_at": "2026-12-01T09:00:00"}
    rotation = client.post("/api/rotations", headers=admin_headers, json=base)
    assert rotation.status_code == 201 and rotation.json["on_call_role"] == "primary"
    url = f"/api/rotations/{rotation.json['id']}"
    changed = client.put(url, headers=admin_headers, json={**base, "on_call_role": role["slug"]})
    assert changed.status_code == 200 and changed.json["on_call_role_name"] == role["name"]
    assert client.put(url, headers=admin_headers, json=base).json["on_call_role"] == role["slug"]
    listed = client.get("/api/rotations", headers=admin_headers, query_string={"team_id": team_id}).json
    assert listed[0]["on_call_role"] == role["slug"]
    second = client.post("/api/rotations", headers=admin_headers, json={
        **base, "name": "Database nights", "on_call_role": role["slug"],
    })
    assert second.status_code == 201 and second.json["on_call_role"] == role["slug"]
    move = {**base, "team_id": other.id}
    assert client.put(url, headers=admin_headers, json={**move, "on_call_role": role["slug"]}).status_code == 400
    assert client.get(url, headers=admin_headers).json["team_id"] == team_id
    moved = client.put(url, headers=admin_headers, json=move)
    assert (moved.json["team_id"], moved.json["on_call_role"]) == (other.id, "primary")


def test_role_catalog_permissions_match_team(client):
    team = create_team(create_group())
    other = create_team(create_group())
    user = create_user(group=team.group, group_role="viewer")
    add_user_to_team(team, user, role="viewer")
    token, _ = create_access_token(user)
    headers = {"Authorization": f"Bearer {token}"}
    assert client.get(f"/api/on-call-roles?team_id={team.id}", headers=headers).status_code == 200
    assert client.get(f"/api/on-call-roles?team_id={other.id}", headers=headers).status_code == 403
    assert client.post("/api/on-call-roles", headers=headers, json={
        "team_id": team.id, "name": "Custom", "slug": "custom",
    }).status_code == 403
    assert not OnCallRole.select().where(OnCallRole.slug == "custom").exists()


def test_legacy_update_racing_with_role_assignment_preserves_assignment(app, admin_headers):
    team = create_team(create_group())
    rotation = create_rotation(team)
    base = {"team_id": team.id, "name": rotation.name, "start_at": rotation.start_at.isoformat()}
    barrier = Barrier(2)

    def update(fields):
        with app.test_client() as client:
            barrier.wait(timeout=10)
            return client.put(f"/api/rotations/{rotation.id}", headers=admin_headers, json=fields).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        legacy = pool.submit(update, base)
        current = pool.submit(update, {**base, "on_call_role": "secondary"})
        assert legacy.result(timeout=15) == current.result(timeout=15) == 200
    assert Rotation.get_by_id(rotation.id).on_call_role == "secondary"


def test_initial_membership_failure_rolls_back_rotation(client, admin_headers, monkeypatch):
    team = create_team(create_group())
    add_user_to_team(team, create_user(group=team.group))

    def fail_member(*args):
        raise RuntimeError("Cannot write initial membership")

    monkeypatch.setattr(rotations_repo, "add_rotation_layer_member", fail_member)
    response = client.post("/api/rotations", headers=admin_headers, json={
        "team_id": team.id, "name": "Operations", "start_at": "2026-12-01T09:00:00",
        "on_call_role": "incident_commander",
    })
    assert response.status_code == 500
    assert not Rotation.select().exists()
    assert not AuditLog.select().where(AuditLog.action == "rotation.create").exists()


def test_concurrent_custom_role_creation_has_one_audit_entry(app, admin_headers):
    team = create_team(create_group())
    barrier = Barrier(2)

    def create():
        with app.test_client() as client:
            barrier.wait(timeout=10)
            return client.post("/api/on-call-roles", headers=admin_headers, json={
                "team_id": team.id, "slug": "database", "name": "Database",
            }).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = [pool.submit(create) for _ in range(2)]
        assert sorted(future.result(timeout=15) for future in results) == [201, 409]
    assert OnCallRole.select().where(OnCallRole.team == team, OnCallRole.slug == "database").count() == 1
    assert AuditLog.select().where(AuditLog.team == team, AuditLog.action == "on_call_role.create").count() == 1

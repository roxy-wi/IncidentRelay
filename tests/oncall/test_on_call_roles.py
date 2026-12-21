"""Verify team role catalogs, scoped assignment and legacy schedule clients."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from app.login import create_access_token
from app.modules.db import rotations_repo
from app.modules.db.models import (
    AuditLog, CoordinatorSetting, DirectorySyncBinding, DirectorySyncSource, EscalationPolicyRule,
    EventOrchestration, EventOrchestrationRule, EventOrchestrationVersion, OnCallRole, Rotation,
)
from app.modules.on_call_roles import BUILTIN_ROLES
from tests.factories import (
    add_user_to_team, create_escalation_policy, create_group, create_rotation, create_team, create_user,
)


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


def test_custom_role_rename_and_delete_preserve_identity_and_audit(client, admin_headers):
    team = create_team(create_group())
    role = OnCallRole.create(team=team, slug="dba", name="Database")
    url = f"/api/on-call-roles/{role.id}"
    assert client.get(url, headers=admin_headers).json["builtin"] is False
    for data in ({"name": "  "}, {"slug": "new", "name": "Name"}, {"name": "Name", "team_id": team.id}):
        assert client.patch(url, headers=admin_headers, json=data).status_code == 400
    for _ in range(2):
        renamed = client.patch(url, headers=admin_headers, json={"name": " Database support "})
        assert renamed.status_code == 200
        assert renamed.json["slug"] == "dba" and renamed.json["name"] == "Database support"
    assert client.delete(url, headers=admin_headers).status_code == 200
    assert client.delete(url, headers=admin_headers).status_code == 404
    assert client.get(url, headers=admin_headers).status_code == 404
    events = AuditLog.select().where(AuditLog.team == team).order_by(AuditLog.id)
    assert [row.action for row in events] == ["on_call_role.update", "on_call_role.delete"]


def test_protected_roles_and_permissions(client, admin_headers):
    team = create_team(create_group())
    primary = OnCallRole.get(team=team, slug="primary")
    custom = OnCallRole.create(team=team, slug="ops", name="Operations")
    viewer = create_user(group=team.group, group_role="viewer")
    add_user_to_team(team, viewer, role="viewer")
    headers = {"Authorization": f"Bearer {create_access_token(viewer)[0]}"}
    for method in ("PATCH", "DELETE"):
        for role, auth, status in ((primary, admin_headers, 409), (custom, headers, 403)):
            response = client.open(f"/api/on-call-roles/{role.id}", method=method, headers=auth,
                                   json={"name": "Changed"} if method == "PATCH" else None)
            assert response.status_code == status
            assert OnCallRole.get_by_id(role.id).name == role.name


@pytest.mark.parametrize("usage", ["rotation", "coordinator", "escalation", "orchestration", "directory"])
def test_role_deletion_rejects_references(client, admin_headers, usage):
    team = create_team(create_group())
    role = OnCallRole.create(team=team, slug="ops", name="Operations")
    if usage == "rotation":
        rotation = create_rotation(team)
        rotation.on_call_role = role.slug
        rotation.save()
        rotations_repo.soft_delete_rotation(rotation.id)
    elif usage == "coordinator":
        CoordinatorSetting.create(group=team.group, role=role)
    elif usage == "escalation":
        EscalationPolicyRule.create(policy=create_escalation_policy(team), position=1,
                                    target_type="on_call_role", target_on_call_role=role.slug)
    elif usage == "orchestration":
        owner = EventOrchestration.create(group=team.group, name="Duty")
        version = EventOrchestrationVersion.create(orchestration=owner, version_number=1)
        EventOrchestrationRule.create(version=version, name="Override", actions_json=[
            {"type": "set_coordinator", "params": {"coordinator_role_id": role.id}},
        ])
    else:
        source = DirectorySyncSource.create(group=team.group, name="Directory",
                                            config={"rotation_roles": {"external": role.slug}})
        DirectorySyncBinding.create(source=source, kind="team", external_id="team", local_id=team.id)
    url = f"/api/on-call-roles/{role.id}"
    assert client.patch(url, headers=admin_headers, json={"name": "New name"}).status_code == 200
    result = client.delete(url, headers=admin_headers)
    assert result.status_code == 409 and result.json["error"] == f"role_in_{usage}"
    assert OnCallRole.get_by_id(role.id).slug == role.slug
    assert not AuditLog.select().where(AuditLog.action == "on_call_role.delete").exists()


def test_directory_role_mapping_does_not_protect_same_slug_in_another_team(client, admin_headers):
    group = create_group()
    source = DirectorySyncSource.create(
        group=group, name="Directory", config={"rotation_roles": {"db1": "dba"}},
        preview_result={"team_catalog": [
            {"id": "first", "rotations": [{"id": "db1"}]}, {"id": "second", "rotations": [{"id": "db2"}]},
        ]},
    )
    for key, status in (("first", 409), ("second", 200)):
        team = create_team(group)
        DirectorySyncBinding.create(source=source, kind="team", external_id=key, local_id=team.id)
        role = OnCallRole.create(team=team, slug="dba", name="Database")
        assert client.delete(f"/api/on-call-roles/{role.id}", headers=admin_headers).status_code == status


def test_delete_and_rename_roll_back_on_audit_failure(db, monkeypatch):
    from app.services import rotation_management

    role = OnCallRole.create(team=create_team(create_group()), name="Operator", slug="ops")
    monkeypatch.setattr(rotation_management, "_require_team", lambda *args: role.team)

    def fail_audit(*args, **kwargs):
        raise RuntimeError("audit failure")

    monkeypatch.setattr(rotation_management, "write_audit", fail_audit)
    with pytest.raises(RuntimeError, match="audit failure"):
        rotation_management.rename_role(role.id, "Changed")
    with pytest.raises(RuntimeError, match="audit failure"):
        rotation_management.delete_role(role.id)
    assert OnCallRole.get_by_id(role.id).name == "Operator"


def test_concurrent_escalation_reference_and_delete_cannot_orphan_duty(app, admin_headers):
    team = create_team(create_group())
    policy = create_escalation_policy(team)
    role = OnCallRole.create(team=team, slug="storage", name="Storage")
    barrier = Barrier(2)

    def request(method, url, data=None):
        with app.test_client() as client:
            barrier.wait(timeout=10)
            return client.open(url, method=method, headers=admin_headers, json=data).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        create = pool.submit(request, "POST", f"/api/escalation-policies/{policy.id}/rules", {
            "position": 1, "delay_seconds": 10, "target_type": "on_call_role", "target_id": role.id,
        })
        remove = pool.submit(request, "DELETE", f"/api/on-call-roles/{role.id}")
        statuses = create.result(timeout=15), remove.result(timeout=15)
    assert statuses in {(201, 409), (400, 200), (409, 200)}
    assert OnCallRole.select().where(OnCallRole.id == role.id).exists() == (statuses[0] == 201)
    assert EscalationPolicyRule.select().where(EscalationPolicyRule.policy == policy).exists() == (statuses[0] == 201)

"""Verify current and future duties against real schedule boundaries."""

from datetime import datetime, timedelta

import pytest

from app.login import create_access_token
from app.modules.db import rotations_repo
from app.modules.db.models import OnCallRole
from tests.factories import create_group, create_rotation, create_rotation_override, create_team, create_user


def test_current_and_next_combine_simultaneous_duties_and_honor_overrides(client, admin_headers):
    team = create_team(create_group())
    alice, bob, cover = [create_user(group=team.group) for _ in range(3)]
    start = datetime(2026, 12, 1, 9)
    duty = OnCallRole.create(team=team, slug="support", name="Support")
    rotations = []
    for members in ([alice, bob], [alice, bob], [bob, alice]):
        rotation = create_rotation(team, users=members, start_at=start)
        rotation.on_call_role = duty.slug
        rotation.save()
        rotations.append(rotation)
    create_rotation(team, users=[cover], start_at=start)
    query = {"team_id": team.id, "role": duty.slug, "at": "2026-12-01T12:00:00+03:00"}

    def lookup(kind, **extra):
        response = client.get(f"/api/on-call/{kind}", query_string={**query, **extra}, headers=admin_headers)
        assert response.status_code == 200
        return response.json

    current = lookup("current")
    assert current["at"] == "2026-12-01T09:00:00Z"
    assert [person["id"] for person in current["users"]] == [alice.id, bob.id]
    assert [r["id"] for r in current["users"][0]["rotations"]] == [r.id for r in rotations[:2]]
    upcoming = lookup("next")
    assert upcoming["starts_at"] == "2026-12-02T09:00:00Z"
    assert [person["id"] for person in upcoming["users"]] == [alice.id, bob.id]
    create_rotation_override(rotations[0], cover, starts_at=start + timedelta(hours=1),
                             ends_at=start + timedelta(hours=2))
    assert lookup("next")["users"][0]["id"] == cover.id
    assert lookup("next", rotation_id=rotations[1].id)["starts_at"] == upcoming["starts_at"]
    assert lookup("current", rotation_id=rotations[0].id, at="2026-12-01T10:00:00Z")["users"][0]["id"] == cover.id
    after = lookup("next", at="2026-12-01T10:00:00Z")
    assert after["starts_at"] == "2026-12-01T11:00:00Z"
    assert [person["id"] for person in after["users"]] == [alice.id]


def test_next_uses_local_restrictions_and_skips_inactive_people(client, admin_headers):
    team = create_team(create_group())
    first = create_user(group=team.group, active=False)
    second = create_user(group=team.group)
    rotation = create_rotation(team, users=[first, second], timezone="Europe/Berlin",
                               start_at=datetime(2026, 3, 21, 9))
    layer = rotations_repo.get_or_create_default_layer(rotation.id)
    rotations_repo.replace_rotation_layer_restrictions(layer.id, [
        {"weekday": 6, "start_time": "09:00", "end_time": "18:00"},
    ])
    query = {"team_id": team.id, "rotation_id": rotation.id, "at": "2026-03-27T20:00:00Z"}
    assert client.get("/api/on-call/current", headers=admin_headers, query_string=query).json["users"] == []
    short = client.get("/api/on-call/next", headers=admin_headers, query_string={**query, "lookahead_days": 1})
    assert short.json["starts_at"] is None and short.json["users"] == []
    result = client.get("/api/on-call/next", headers=admin_headers, query_string=query).json
    assert result["starts_at"] == "2026-03-29T07:00:00Z"
    assert result["role"] == "primary"
    assert [person["id"] for person in result["users"]] == [second.id]
    at_start = {**query, "at": result["starts_at"]}
    assert client.get("/api/on-call/current", headers=admin_headers, query_string=at_start).json["users"] == result["users"]


def test_next_duty_skips_hidden_slots_until_higher_priority_layer_ends(client, admin_headers):
    team = create_team(create_group())
    base, alternate, supervisor = [create_user(group=team.group) for _ in range(3)]
    start = datetime(2026, 12, 1, 8)
    rotation = create_rotation(team, users=[base, alternate], start_at=start, duration_seconds=3600)
    layer = rotations_repo.create_rotation_layer(rotation.id, "Morning lead", priority=100, start_at=start)
    rotations_repo.add_rotation_layer_member(layer.id, supervisor.id, 0, starts_at=start)
    rotations_repo.replace_rotation_layer_restrictions(layer.id, [
        {"start_time": "08:00", "end_time": "10:00"},
    ])
    query = {"team_id": team.id, "rotation_id": rotation.id, "at": start.isoformat()}
    current = client.get("/api/on-call/current", headers=admin_headers, query_string=query)
    assert current.json["users"][0]["id"] == supervisor.id
    upcoming = client.get("/api/on-call/next", headers=admin_headers, query_string=query)
    assert upcoming.json["starts_at"] == "2026-12-01T10:00:00Z"
    assert upcoming.json["users"][0]["id"] == base.id


@pytest.mark.parametrize("endpoint", ["current", "next"])
def test_coverage_requires_visible_team_and_valid_filter(client, admin_headers, endpoint):
    team = create_team(create_group())
    other = create_team(create_group())
    rotation = create_rotation(other)
    viewer = create_user(group=other.group, group_role="viewer")
    url = f"/api/on-call/{endpoint}"
    query = {"team_id": team.id, "role": "primary"}
    assert client.get(url, headers={"Authorization": f"Bearer {create_access_token(viewer)[0]}"},
                      query_string=query).status_code == 403
    for values, expected in (
        ({"team_id": team.id}, 400), ({**query, "at": "bad"}, 400),
        ({**query, "rotation_id": rotation.id}, 404), ({**query, "role": "absent"}, 404),
        ({**query, "lookahead_days": 0}, 400), ({**query, "lookahead_days": 32}, 400),
    ):
        assert client.get(url, headers=admin_headers, query_string=values).status_code == expected

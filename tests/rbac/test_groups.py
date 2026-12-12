from app.modules.db import groups_repo
from app.login import create_access_token
from app.api.schemas.roles import GROUP_VIEWER_ROLE
from tests.factories import (
    create_group,
    create_user,
    unique
)


def test_add_user_to_group_respects_active_flag(db):
    group = create_group(slug=unique("group"))
    user = create_user(username=unique("user"))

    membership = groups_repo.add_user_to_group(
        user_id=user.id,
        group_id=group.id,
        role=GROUP_VIEWER_ROLE,
        active=False,
    )

    assert membership.active is False

    membership = groups_repo.get_group_membership(membership.id)

    assert membership.active is False


def test_readd_user_to_group_respects_active_flag(db):
    group = create_group(slug=unique("group"))
    user = create_user(username=unique("user"))

    groups_repo.add_user_to_group(
        user_id=user.id,
        group_id=group.id,
        role=GROUP_VIEWER_ROLE,
        active=True,
    )

    membership = groups_repo.add_user_to_group(
        user_id=user.id,
        group_id=group.id,
        role=GROUP_VIEWER_ROLE,
        active=False,
    )

    assert membership.active is False


def test_group_members_pages_include_inactive_and_stay_scoped(client):
    group = create_group()
    viewer = create_user(group=group, group_role="viewer")
    other = create_group()
    create_user(group=other)
    member = groups_repo.add_user_to_group(create_user().id, group.id, active=False)
    headers = {"Authorization": f"Bearer {create_access_token(viewer)[0]}"}
    path = f"/api/groups/{group.id}/users"

    full = client.get(path, headers=headers).get_json()
    assert [row["user_id"] for row in full] == [viewer.id, member.user_id]
    first = client.get(path, headers=headers, query_string={"page_size": 1}).get_json()
    assert first["items"] == full[:1]
    assert first["pagination"]["has_next"]
    last = client.get(path, headers=headers, query_string={"page_size": 1, "page": 99}).get_json()
    assert last["items"] == full[1:] and last["items"][0]["active"] is False
    assert last["pagination"] == {
        "page": 2, "page_size": 1, "total_items": 2, "total_pages": 2,
        "from": 2, "to": 2, "has_next": False, "has_prev": True,
    }
    assert client.get(f"/api/groups/{other.id}/users?page=1", headers=headers).status_code == 403

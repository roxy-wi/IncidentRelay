"""Regression tests for the paginated user directory search."""

import pytest

from app.login import create_access_token
from app.modules.db.models import User
from tests.factories import create_group, create_user


@pytest.mark.parametrize("term", [
    "IXED", "пЁтР", "OPS@EXAMPLE", "555-01", "998877", "_slack", "chat%id",
    "123456789012345678901", "²", "675430123",
])
def test_admin_search_matches_literal_substrings(client, admin_headers, term):
    target = User.create(
        username="Mixed_Login", display_name="Пётр", email="ops@example.org",
        phone="+44-555-0101", telegram_user_id="123456789012345678901998877",
        slack_user_id="ir_slack", mattermost_user_id="chat%id²", max_user_id="86754301239",
    )
    User.create(username="decoy", slack_user_id="irXslack", mattermost_user_id="chatXid")

    response = client.get("/api/admin/users", headers=admin_headers, query_string={"search": term})

    assert response.status_code == 200
    assert [item["id"] for item in response.json["items"]] == [target.id]
    assert response.json["summary"]["total"] == response.json["pagination"]["total_items"] == 1


@pytest.mark.parametrize("term", ["321", "00321"])
def test_search_by_id_remains_exact(client, admin_headers, term):
    target = User.create(id=321, username="selected")
    User.create(id=3210, username="another")
    response = client.get("/api/admin/users", headers=admin_headers, query_string={"search": term})
    assert response.status_code == 200
    assert [item["id"] for item in response.json["items"]] == [target.id]


def test_numeric_search_outside_integer_range_returns_empty_list(client, admin_headers):
    response = client.get("/api/admin/users", headers=admin_headers, query_string={"search": "9223372036854775808"})
    assert response.status_code == 200
    assert response.json["items"] == []
    assert response.json["summary"]["total"] == 0


def test_group_admin_search_filters_visible_users_before_pagination(client):
    group = create_group()
    manager = create_user(group=group, group_role="user_admin")
    create_user(username="support-bot", group=create_group())
    create_user(username="support-a", group=group)
    second = create_user(username="support-b", group=group)
    create_user(username="support-disabled", group=group, active=False)

    response = client.get(
        "/api/admin/users",
        headers={"Authorization": f"Bearer {create_access_token(manager)[0]}"},
        query_string={"q": "SUPPORT", "page_size": 1, "page": 2},
    )

    assert response.status_code == 200
    assert [item["id"] for item in response.json["items"]] == [second.id]
    assert response.json["summary"]["total"] == response.json["pagination"]["total_items"] == 2
    assert response.json["pagination"]["page"] == response.json["pagination"]["total_pages"] == 2

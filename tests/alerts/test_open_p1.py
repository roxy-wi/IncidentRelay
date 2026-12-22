"""Reconcile the scoped open P1 signal with the paginated, authorized inbox."""

import pytest

from app.login import create_access_token
from app.modules.db.models import AlertGroup
from tests.factories import add_user_to_team, create_group, create_team, create_user, unique


OPEN = ("firing", "acknowledged", "silenced")


def signal(team, *, priority="p1", status="firing", **fields):
    """Use multiple underlying alerts so a group count cannot pass as an alert count."""
    key = unique("signal")
    return AlertGroup.create(
        team=team,
        source="manual",
        title=key,
        group_key=key,
        group_key_hash=key,
        priority_slug=priority,
        status=status,
        alert_count=3,
        **fields,
    )


@pytest.fixture
def inbox(client):
    """Provide one viewer with two readable teams and one hidden sibling team."""
    group = create_group()
    reader = create_user(group=group, group_role="viewer")
    first, second, hidden = (create_team(group) for _ in range(3))
    for team in first, second:
        add_user_to_team(team, reader, "viewer")
    headers = {"Authorization": f"Bearer {create_access_token(reader)[0]}"}

    def query(team=None, *, page=1, size=25, priority="p1", expected=200):
        params = {
            "status": OPEN,
            "priority": priority,
            "page": page,
            "page_size": size,
            "sort": "activity",
            "order": "desc",
        }
        if team:
            params["team_id"] = team.id
        response = client.get("/api/alert-groups", query_string=params, headers=headers)
        assert response.status_code == expected, response.get_json()
        return response.get_json()

    return first, second, hidden, query


def test_open_p1_total_across_pages_and_teams(inbox):
    first, second, hidden, query = inbox
    groups = [signal(first, status=OPEN[i % len(OPEN)]) for i in range(103)]
    more = [signal(second, status=status) for status in OPEN]
    p3 = signal(first, priority="p3")
    signal(first, priority="urgent", priority_order=1)
    signal(first, status="resolved")
    signal(first, status="merged")
    signal(first, merged_into=groups[0])
    signal(hidden)
    signal(create_team(create_group()))

    assert [row["id"] for row in query(first, priority="p3")["items"]] == [p3.id]
    for team, visible in ((first, groups), (None, groups + more)):
        preview = query(team)
        assert len(preview["items"]) == 25
        assert preview["summary"]["total"] == len(visible)
        assert preview["summary"]["alerts"] == 3 * len(visible)
        assert preview["summary"]["resolved"] == preview["summary"]["merged"] == 0
        for status in OPEN:
            assert preview["summary"][status] == sum(g.status == status for g in visible)

        # Only the test traverses the list. The UI needs one bounded page.
        ids = []
        for page in (1, 2):
            data = query(team, page=page, size=100)
            assert data["pagination"]["total_items"] == len(visible)
            assert data["summary"] == preview["summary"]
            ids.extend(row["id"] for row in data["items"])
        assert len(ids) == len(set(ids)) == len(visible)
        assert set(ids) == {g.id for g in visible}
        assert ids[:25] == [row["id"] for row in preview["items"]]


def test_empty_scope_denied_team_and_promotion(inbox):
    first, second, hidden, query = inbox
    signal(hidden)
    alert = signal(first, priority="p3")
    assert query()["summary"]["total"] == 0
    denied = query(hidden, expected=403)
    assert "summary" not in denied and "items" not in denied

    alert.priority_slug = "p1"
    alert.save()
    assert query(first, priority="p3")["summary"]["total"] == 0
    assert query(second)["summary"]["total"] == 0
    assert query()["summary"]["total"] == 1
    assert [row["id"] for row in query(first)["items"]] == [alert.id]

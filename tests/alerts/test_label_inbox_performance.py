"""Regression coverage for label pagination and list query costs."""

import json

import pytest
from peewee import PostgresqlDatabase

from app.modules.db import alerts_repo
from app.modules.db.models import (
    AlertGroupCorrelation,
    AlertGroupShelve,
    BusinessService,
    BusinessServiceIncidentImpact,
)
from tests.alerts.test_alert_search import add_alert, make_group, search
from tests.factories import create_group, create_service, create_team, create_user


@pytest.mark.parametrize("nested", [{"foo": "bar"}, [1, 2]])
def test_string_looking_like_json_is_not_a_container(client, admin_headers, nested):
    value = json.dumps(nested)
    group = make_group()
    add_alert(group, labels={"key": value})
    add_alert(make_group(), labels={"key": nested})
    result = search(
        client, admin_headers, "key=" + json.dumps(value), search_mode="labels"
    )
    assert [item["id"] for item in result["items"]] == [group.id]


def test_label_page_clamps_to_last_and_preserves_summary(client, admin_headers):
    team = create_team(create_group())
    groups = []
    for i in range(5):
        group = make_group(team, reminder_count=i, alert_count=2)
        groups.append(group)
        for _ in range(2):
            add_alert(group, labels={"env": "live"})
    result = search(
        client,
        admin_headers,
        "env=live",
        search_mode="labels",
        page_size=2,
        page=999,
        sort="title",
        order="asc",
    )
    assert [item["id"] for item in result["items"]] == [groups[0].id]
    assert result["pagination"]["page"] == 3
    assert result["summary"]["alerts"] == result["summary"]["reminders"] == 10
    assert result["summary"]["total"] == 5


def test_ordered_sample_applies_scope_before_limit():
    """A newer child outside the allowed team or service must not displace a match."""
    team = create_team(create_group())
    service = create_service(team)
    for value in ("one", "two", "three"):
        add_alert(make_group(team, service=service), labels={"env": value})
    add_alert(make_group(team), labels={"ignored": "outside service"})
    add_alert(make_group(), labels={"ignored": "outside team"})
    add_alert(
        make_group(team, service=service, status="merged"), labels={"ignored": "merged"}
    )
    sample = alerts_repo.recent_alert_labels(
        team_ids=[team.id],
        active_group_id=team.group_id,
        service_ids=[service.id],
        limit=2,
    )
    assert sorted(row["env"] for row in sample) == ["three", "two"]


def test_page_queries_and_related_summaries(client, admin_headers, db, monkeypatch):
    """No repeated JSON scans on PostgreSQL or list lookups for each row."""
    team = create_team(create_group())
    service = create_service(team)
    groups = [make_group(team, service=service) for _ in range(12)]
    for group in groups:
        add_alert(group, labels={"env": "live"})
    root, child = groups[:2]
    AlertGroupShelve.create(
        alert_group=child, shelved_by=create_user(), reason="upgrade"
    )
    business = BusinessService.create(name="Shop", slug="shop", group=team.group)
    BusinessServiceIncidentImpact.create(
        business_service=business,
        group=root,
        impact_score=50,
        impact_status="degraded",
    )
    links = [
        AlertGroupCorrelation.create(
            root_group=root,
            related_group=group,
            relation_type="dependency",
            direction="downstream",
            score=100 - index,
        )
        for index, group in enumerate(groups[1:])
    ]
    statements = []
    execute = db.execute_sql

    def record(sql, *args, **kwargs):
        statements.append(sql)
        return execute(sql, *args, **kwargs)

    try:
        monkeypatch.setattr(db, "execute_sql", record)
        result = search(
            client,
            admin_headers,
            "env=live",
            search_mode="labels",
            sort="id",
            order="asc",
        )
        first, second = result["items"][:2]
        assert first["correlation_summary"]["downstream_impacts"] == 10
        assert second["correlation_summary"]["root_candidates"] == 1
        assert (
            first["business_impact_summary"]["services"][0]["business_service_name"]
            == "Shop"
        )
        assert not second["business_impact_summary"]["has_business_impact"]
        assert second["shelve"]["reason"] == "upgrade"
        assert second["shelve"]["shelved_by"]["username"]
        assert first["shelve"] is None
        assert first["service_slug"] == service.slug
        assert len(statements) <= 12
        if isinstance(db, PostgresqlDatabase):
            assert sum("->>" in q for q in statements) == 1
        statements.clear()
        empty = search(
            client, admin_headers, "env=absent", search_mode="labels", page=2
        )
        assert not empty["items"] and empty["pagination"]["page"] == 1
        assert not any(empty["summary"].values())
        assert not any("alert_group_shelve" in q for q in statements)
    finally:
        AlertGroupCorrelation.delete().where(
            AlertGroupCorrelation.id.in_([link.id for link in links])
        ).execute()

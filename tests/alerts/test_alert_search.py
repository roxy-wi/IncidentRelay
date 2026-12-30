"""Search labels without losing exactness, pagination or authorization scope."""

import json
from types import SimpleNamespace

import pytest
from peewee import MySQLDatabase, PostgresqlDatabase, SqliteDatabase

from app.login import create_access_token
from app.modules.alert_label_query import parse_label_query
from app.modules.db import alert_search
from app.modules.db.models import Alert, AlertGroup
from tests.factories import add_user_to_team, create_group, create_service, create_team, create_user, unique


def make_group(team=None, **fields):
    """Keep searchable labels out of titles and grouping keys."""
    key = unique("search-group")
    return AlertGroup.create(
        team=team or create_team(create_group()), source="webhook",
        group_key=key, group_key_hash=key, title="Monitoring signal", **fields,
    )


def add_alert(group, **fields):
    """Create a child without copying its labels into the group snapshot."""
    return Alert.create(
        group=group, team=group.team, source="webhook", dedup_key=unique("search-child"),
        group_key=group.group_key, title="Child signal", **fields,
    )


def search(client, headers, term, **filters):
    response = client.get("/api/alert-groups", headers=headers, query_string={"search": term, **filters})
    assert response.status_code == 200, response.json
    return response.json


@pytest.mark.parametrize("field", ["common_labels", "label_values", "payload_summary", "labels", "payload"])
@pytest.mark.parametrize("value", ["rack7", "NET_GOBGPD_GROUP", "100% busy", 'rack "seven"', r"C:\rack7", "Москва"])
def test_free_text_finds_json_values(client, admin_headers, field, value):
    group = make_group()
    if field in {"labels", "payload"}:
        add_alert(group, **{field: {"location": value}})
    else:
        stored = [value, "elsewhere"] if field == "label_values" else value
        AlertGroup.update({getattr(AlertGroup, field): {"location": stored}}).where(AlertGroup.id == group.id).execute()
    assert [item["id"] for item in search(client, admin_headers, value)["items"]] == [group.id]


@pytest.mark.parametrize("location", ["common", "child"])
@pytest.mark.parametrize(("key", "value", "term"), [
    ("rack", "rack7", "rack=rack7"),
    ("rack", "rack7", "  rack = rack7  "),
    ("team", "Platform Ops", 'team="Platform Ops"'),
    ("team", "Platform Ops", "team=Platform Ops"),
    ("rack", "", 'rack=""'),
    ("rack", "", "rack="),
    ("rack", " padded ", 'rack=" padded "'),
    ("app.kubernetes.io/name", "api=primary", "app.kubernetes.io/name=api=primary"),
    ("rack", "100%_ready", "rack=100%_ready"),
    ("rack", 'a"b\\c', 'rack=' + json.dumps('a"b\\c')),
    ("rack", "Москва", "rack=Москва"),
    ("rack", "x' OR 1=1 --", 'rack="x\' OR 1=1 --"'),
    ("priority", 2, "priority=2"),
    ("priority", "2", "priority=2"),
    ("rack", "null", "rack=null"),
    ("enabled", True, "enabled=true"),
    ("enabled", False, "enabled=false"),
])
def test_label_equals_matches_complete_scalar_value(client, admin_headers, location, key, value, term):
    group = make_group(common_labels={key: value} if location == "common" else {})
    if location == "child":
        add_alert(group, labels={key: value})
    other = make_group(common_labels={"another": value, key: "prefix" + str(value) + "suffix"})
    add_alert(other, labels={key: {"nested": value}}, message=term)
    assert [item["id"] for item in search(client, admin_headers, term)["items"]] == [group.id]


@pytest.mark.parametrize("term", ["rack=rack7", "rack=RACK7", "rack=", "rack=null", "rack=1", "rack=true"])
def test_label_equals_does_not_match_missing_null_nested_or_other_fields(client, admin_headers, term):
    for labels in (None, {}, {"rack": None}, {"nested": {"rack": "rack7"}}, {"rack": ["rack7"]}):
        group = make_group(common_labels=labels, payload_summary={"rack": term.split("=", 1)[1]})
        add_alert(group, labels=labels, message=term)
        AlertGroup.update(group_key=term, title=term).where(AlertGroup.id == group.id).execute()
    assert search(client, admin_headers, term)["pagination"]["total_items"] == 0


def test_label_equals_is_case_sensitive_and_treats_dotted_keys_literally(client, admin_headers):
    match = make_group(common_labels={"rack.zone": "West"})
    make_group(common_labels={"rack.zone": "west"})
    make_group(common_labels={"Rack.zone": "West"})
    make_group(common_labels={"rack": {"zone": "West"}})
    assert [item["id"] for item in search(client, admin_headers, "rack.zone=West")["items"]] == [match.id]


@pytest.mark.parametrize("term", ['rack="unfinished', 'rack="bad\\q"', 'rack="value" extra'])
def test_invalid_quoted_label_search_is_a_validation_error(client, admin_headers, term):
    response = client.get("/api/alert-groups", headers=admin_headers, query_string={"search": term})
    assert response.status_code == 400
    assert "search" in str(response.json)


@pytest.mark.parametrize("term", ["query=value", "rack7"])
def test_label_search_keeps_pagination_filters_and_access_boundaries(client, term):
    tenant = create_group()
    team = create_team(tenant)
    user = create_user(group=tenant, group_role="viewer")
    add_user_to_team(team, user, "viewer")
    headers = {"Authorization": "Bearer " + create_access_token(user)[0]}
    visible = []
    for _ in range(3):
        group = make_group(team, common_labels={"query": "value", "rack": "rack7"})
        for _ in range(2):
            add_alert(group, labels={"query": "value", "rack": "rack7"})
        visible.append(group.id)
    make_group(team, status="resolved", common_labels={"query": "value", "rack": "rack7"})
    make_group(common_labels={"query": "value", "rack": "rack7"})
    data = search(client, headers, term, status="firing", page=2, page_size=1, sort="id", order="asc")
    assert [item["id"] for item in data["items"]] == [visible[1]]
    assert data["pagination"]["total_items"] == 3
    assert data["pagination"]["total_pages"] == 3


def test_plain_text_with_an_equals_sign_keeps_literal_search(client, admin_headers):
    group = make_group(message="Request https://example.test/?code=failed")
    assert [item["id"] for item in search(client, admin_headers, "https://example.test/?code=failed")["items"]] == [group.id]


@pytest.mark.parametrize("value", ["100% busy", "rack_7", r"rack\7"])
def test_free_text_treats_sql_wildcards_as_literals(client, admin_headers, value):
    match = make_group(common_labels={"rack": value})
    make_group(common_labels={"rack": "1000 busy rackX7 rack7"})
    assert [item["id"] for item in search(client, admin_headers, value)["items"]] == [match.id]


def test_label_filter_matches_varying_child_values_without_duplicate_groups(client, admin_headers):
    group = make_group(common_labels={}, label_values={"rack": ["east", "west"]})
    for value in ("east", "west", "west"):
        add_alert(group, labels={"rack": value})
    for value in ("east", "west"):
        data = search(client, admin_headers, "rack=" + value)
        assert [item["id"] for item in data["items"]] == [group.id]
        assert data["pagination"]["total_items"] == 1


def test_numeric_label_key_does_not_index_a_json_array(client, admin_headers):
    match = make_group(common_labels={"0": "rack7"})
    make_group(common_labels=["rack7"])
    assert [item["id"] for item in search(client, admin_headers, "0=rack7")["items"]] == [match.id]


@pytest.mark.parametrize(("backend", "function"), [
    (SqliteDatabase, "json_extract"),
    (PostgresqlDatabase, "->>"),
    (MySQLDatabase, "JSON_UNQUOTE"),
])
def test_label_sql_binds_parameters_on_every_supported_backend(monkeypatch, backend, function):
    database = backend("unused")
    monkeypatch.setattr(alert_search, "database_proxy", SimpleNamespace(obj=database))
    key, value = "app.kubernetes.io/name", 'a"b\\c%_\' --'
    expression = parse_label_query(f'{key}={json.dumps(value)} OR env=prod')
    query = Alert.select(Alert.id).where(
        alert_search.label_predicate(Alert.labels, expression)
        | alert_search.json_text_contains(Alert.payload, "rack7")
    ).bind(database)
    sql, parameters = query.sql()
    assert function in sql
    assert key not in sql and value not in sql
    assert value in parameters and "prod" in parameters
    assert "%rack7%" in parameters
    assert '"%rack7%"' not in parameters


def test_expression_matches_one_child_within_viewer_scope(client):
    tenant = create_group()
    team = create_team(tenant)
    user = create_user(group=tenant, group_role="viewer")
    add_user_to_team(team, user, "viewer")
    headers = {"Authorization": "Bearer " + create_access_token(user)[0]}
    labels = {"env": "prod", "region": "eu"}
    split = make_group(team, common_labels=labels, alert_count=2)
    add_alert(split, labels={"env": "prod", "alertname": "HighCPU"})
    add_alert(split, labels={"region": "eu"})
    both = make_group(team, alert_count=3)
    for priority in (2, "2"):
        add_alert(both, labels={**labels, "alertgroup": "NET_GOBGPD_GROUP", "priority": priority})
    add_alert(both, labels={})
    snapshot = make_group(team, common_labels=labels)
    resolved = make_group(team, alert_count=1)
    add_alert(resolved, status="resolved", labels={"region": "eu", "alertname": "HighMemory"})
    add_alert(make_group(create_team(tenant)), labels={**labels, "alertname": "HighCPU"})

    def check(term, expected, **filters):
        data = search(client, headers, term, sort="id", order="asc", **filters)
        assert [item["id"] for item in data["items"]] == [group.id for group in expected]
        return data

    check("env=prod", [split, both, snapshot])
    mode = {"search_mode": "labels"}
    check("env=prod", [split, both], **mode)
    check("env=prod AND region=eu", [both], **mode)
    check("alertgroup=NET_GOBGPD_GROUP AND priority=2", [both], **mode)
    check("alertname=HighCPU OR alertname=HighMemory", [split, resolved], **mode)
    check("env=prod OR region=eu AND alertname=HighMemory", [split, both, resolved], **mode)
    check("(env=prod OR region=eu) AND alertname=HighMemory", [resolved], **mode)
    page = check("env=prod or region=eu", [both], status="firing", page=2, page_size=1, **mode)
    assert page["pagination"]["total_items"] == page["summary"]["total"] == 3
    assert page["summary"]["alerts"] == 6


def test_expression_pages_and_summary_use_groups_across_database_backends(client, admin_headers):
    """Check exact JSON types as well as ordering, totals and duplicate children."""
    team = create_team(create_group())
    service = create_service(team)
    expected = []
    for status in ("firing", "resolved", "acknowledged"):
        group = make_group(team, service=service, alert_count=2, status=status, reminder_count=1)
        for _ in range(2):
            add_alert(group, labels={"app.k8s.io/name": "API", "zone": " west ", "enabled": True})
        expected.append(group.id)
    for name, zone in [("api", " west "), ("API", " west"), ("API", "west ")]:
        add_alert(make_group(team, service=service), labels={
            "app.k8s.io/name": name, "zone": zone, "enabled": True,
        })

    term = 'app.k8s.io/name=API AND (zone=" west " OR zone=east) AND enabled=true'
    for page, ids in [(1, [expected[2], expected[1]]), (2, [expected[0]])]:
        data = search(
            client, admin_headers, term, search_mode="labels", service_id=service.id,
            sort="id", order="desc", page=page, page_size=2,
        )
        assert [row["id"] for row in data["items"]] == ids
        assert data["pagination"]["total_items"] == 3
        assert data["pagination"]["total_pages"] == 2
        assert data["summary"] == {
            "total": 3, "alerts": 6, "reminders": 3, "firing": 1,
            "resolved": 1, "acknowledged": 1, "merged": 0, "silenced": 0,
        }


def test_expression_keeps_legacy_values_and_service_filter(client, admin_headers):
    team = create_team(create_group())
    service = create_service(team)
    group = make_group(team, service=service)
    labels = {"note": "failover AND zone=eu", "rack": "", "path": "a=b", "enabled": True}
    add_alert(group, labels=labels)
    add_alert(make_group(team), labels=labels)
    for term, options in [
        ("note=failover AND zone=eu", {}),
        ("rack=", {}),
        ('note="failover AND zone=eu" and (rack="" AND path=a=b) AND enabled=true', {"search_mode": "labels"}),
    ]:
        data = search(client, admin_headers, term, service_id=service.id, **options)
        assert [item["id"] for item in data["items"]] == [group.id]


@pytest.mark.parametrize("params", [
    {"search_mode": "unknown", "search": "x=secret"},
    {"search_mode": ["labels", "labels"], "search": "x=secret"},
    {"search_mode": "labels", "search": ["x=secret", "y=2"]},
    {"search_mode": "labels", "search": "x=secret" + "a" * 293},
    {"search_mode": "labels", "search": "   "},
    {"search_mode": "labels"},
])
def test_invalid_search_parameters(client, admin_headers, params):
    response = client.get("/api/alert-groups", headers=admin_headers, query_string=params)
    assert response.status_code == 400
    assert "secret" not in response.get_data(as_text=True)


@pytest.mark.parametrize("term", ["env=prod AND", "  env=🔥ить AND  "])
def test_expression_error_has_unicode_position_without_input(client, admin_headers, term):
    response = client.get("/api/alert-groups", headers=admin_headers,
                          query_string={"search_mode": "labels", "search": term})
    assert response.status_code == 400
    assert response.json["error"] == "validation_error"
    detail = response.json["details"][0]
    assert detail["field"] == "search"
    assert detail["code"] == "expected_condition"
    assert detail["position"] == 13
    assert "input" not in detail

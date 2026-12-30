"""Exercise access, sample boundaries and scalar fidelity for inbox suggestions."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier

import pytest
from peewee import OperationalError

from app.api.openapi.spec import build_openapi_spec
from app.login import create_access_token
from app.modules.common import utc_now
from app.modules.db import alerts_repo, tokens_repo
from app.modules.db.models import Alert, UserGroup
from app.modules.token_hashing import hash_token
from tests.alerts.test_alert_search import add_alert, make_group, search
from tests.factories import add_user_to_team, create_group, create_service, create_team, create_user, unique

URL = "/api/alert-groups/label-suggestions"


def headers(user):
    return {"Authorization": "Bearer " + create_access_token(user)[0]}


def suggestions(client, auth, **params):
    response = client.get(URL, headers=auth, query_string=params)
    assert response.status_code == 200, response.json
    assert response.cache_control.no_store
    assert set(response.json) == {"items"}
    return response.json["items"]


def test_scalar_suggestions_match_expression_semantics(client, admin_headers):
    group = make_group(common_labels={"snapshot": "ignore"})
    add_alert(group, labels={
        "env": "Prod", "app.k8s.io/name": "api", "flag": True, "empty": "", "num": 2,
        "bad key": "no", "nested": {}, "array": [1], "null": None, "long": "a" * 300,
        "broken": "\x00", "регион": "Москва", "priority": "custom",
    }, payload={"payload": "ignore"})
    for value in ["prod", "Prod", "  Prod ", "pro", "prod", "prod"]:
        add_alert(group, labels={"env": value}, status="resolved")
    add_alert(group, labels={"num": "2", "flag": False})
    add_alert(group, labels=["not", "an", "object"])
    assert suggestions(client, admin_headers) == [
        "env", "flag", "num", "app.k8s.io/name", "empty", "priority", "регион",
    ]
    assert suggestions(client, admin_headers, prefix="app.") == ["app.k8s.io/name"]
    assert suggestions(client, admin_headers, key="env") == ["prod", "Prod", "  Prod ", "pro"]
    assert suggestions(client, admin_headers, key="env", prefix="  P") == ["  Prod "]
    assert suggestions(client, admin_headers, key="env", prefix="pr") == ["prod", "pro"]
    assert suggestions(client, admin_headers, key="ENV") == []
    assert suggestions(client, admin_headers, key="flag") == ["false", "true"]
    assert suggestions(client, admin_headers, key="num") == ["2"]
    assert suggestions(client, admin_headers, key="empty") == [""]
    assert suggestions(client, admin_headers, key="priority") == ["custom"]


@pytest.mark.parametrize("role", ["viewer", "responder", "admin"])
def test_active_group_and_permission_changes(client, role):
    first, second = create_group(), create_group()
    one, two = create_team(first), create_team(second)
    user = create_user(group=first, group_role="viewer", is_admin=role == "admin")
    UserGroup.create(user=user, group=second, role="viewer", active=True)
    if not user.is_admin:
        add_user_to_team(one, user, role)
        membership = add_user_to_team(two, user, role)
    auth = headers(user)
    add_alert(make_group(one), labels={"env": "one", "first": 1})
    add_alert(make_group(two), labels={"env": "two", "second": 1})
    assert suggestions(client, auth) == ["env", "first"]
    assert suggestions(client, auth, key="env", team_id=one.id) == ["one"]
    assert client.get(URL, headers=auth, query_string={"team_id": two.id}).status_code == 403
    user.active_group = second
    user.save()
    assert suggestions(client, auth, key="env") == ["two"]
    if not user.is_admin:
        membership.active = False
        membership.save()
        assert suggestions(client, auth) == []
        assert client.get(URL, headers=auth, query_string={"team_id": two.id}).status_code == 403


def test_simultaneous_requests_keep_independent_team_scopes(app, db):
    tenant = create_group()
    auth = []
    for value in ("east", "west"):
        team = create_team(tenant)
        user = create_user(group=tenant, group_role="viewer")
        add_user_to_team(team, user, "viewer")
        add_alert(make_group(team), labels={"region": value})
        auth.append(headers(user))

    start = Barrier(2, timeout=10)

    def request_values(credentials):
        with app.test_client() as client:
            start.wait()
            return suggestions(client, credentials, key="region")

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert list(pool.map(request_values, auth)) == [["east"], ["west"]]


def test_hidden_team_does_not_contribute_keys_values_or_counts(client):
    tenant = create_group()
    visible, hidden = create_team(tenant), create_team(tenant)
    user = create_user(group=tenant, group_role="viewer")
    add_user_to_team(visible, user, "viewer")
    auth = headers(user)
    service = create_service(hidden)
    target = make_group(visible)
    add_alert(target, labels={"env": "a"})
    add_alert(target, labels={"env": "b"})
    restricted = make_group(hidden, service=service)
    for value in ("b", "private"):
        add_alert(restricted, labels={"env": value, "secret": "private"})
    assert suggestions(client, auth, key="env") == ["a", "b"]
    assert suggestions(client, auth, service_id=service.id) == []
    denied = client.get(URL, headers=auth, query_string={"team_id": hidden.id})
    missing = client.get(URL, headers=auth, query_string={"team_id": hidden.id + 999})
    assert denied.status_code == missing.status_code == 403
    assert denied.json == missing.json


def test_team_token_and_merged_groups(client, admin_user):
    tenant = create_group()
    one, two = create_team(tenant), create_team(tenant)
    target = make_group(one)
    add_alert(target, labels={"visible": "yes"})
    add_alert(make_group(one, merged_into=target), labels={"alias": "ignore"})
    add_alert(make_group(one, status="merged"), labels={"merged": "ignore"})
    add_alert(make_group(two), labels={"other": "ignore"})
    child = add_alert(target, labels={"mismatch": "ignore"})
    Alert.update(team=two).where(Alert.id == child.id).execute()
    raw = unique("label-token")
    tokens_repo.create_token(
        name=unique("read"), token_prefix=raw[:12], token_hash=hash_token(raw),
        user=admin_user.id, team=one.id, scopes=["alerts:read"],
    )
    auth = {"Authorization": "Bearer " + raw}
    assert suggestions(client, auth) == ["visible"]
    assert client.get(URL, headers=auth, query_string={"team_id": two.id}).status_code == 403


def test_filter_before_sampling_and_limit_after_ranking(client, admin_headers, db, monkeypatch):
    team = create_team(create_group())
    quiet, busy, other = (create_service(team) for _ in range(3))
    now = utc_now()
    with db.atomic():
        add_alert(make_group(team, service=quiet), labels={"quiet": True}, last_seen_at=now - timedelta(days=1))
        add_alert(make_group(team, service=other), labels={"other": True}, last_seen_at=now - timedelta(days=1))
        group = make_group(team, service=busy)
        for index in range(200):
            add_alert(group, labels={"host": f"node-{index:03}", "busy": True}, last_seen_at=now)
        add_alert(group, labels={"stale": True}, last_seen_at=now - timedelta(days=2))

    statements = []
    execute = db.execute_sql

    def record(sql, params=None, *args, **kwargs):
        if "labels" in sql:
            statements.append((sql, params))
        return execute(sql, params, *args, **kwargs)

    monkeypatch.setattr(db, "execute_sql", record)
    assert suggestions(client, admin_headers) == ["busy", "host"]
    assert len(statements) == 1
    sql, params = statements[0]
    assert "LIMIT" in sql and 200 in params and "payload" not in sql
    assert suggestions(client, admin_headers, service_id=quiet.id) == ["quiet"]
    assert suggestions(client, admin_headers, service_id=[quiet.id, other.id]) == ["other", "quiet"]
    assert suggestions(client, admin_headers, key="host") == [f"node-{i:03}" for i in range(20)]
    assert suggestions(client, admin_headers, key="host", prefix="node-19") == [
        f"node-{i}" for i in range(190, 200)
    ]


@pytest.mark.parametrize("params", [
    {"team_id": 0}, {"service_id": [1, -1]}, {"service_id": "bad"}, {"service_id": ""},
    {"key": "bad key"}, {"key": " key"}, {"key": ""}, {"key": ["a", "b"]},
    {"prefix": ["a", "b"]}, {"prefix": "x" * 301}, {"limit": 500},
])
def test_bad_parameters_are_rejected(client, admin_headers, params):
    response = client.get(URL, headers=admin_headers, query_string=params)
    assert response.status_code == 400
    assert all("input" not in detail for detail in response.json["details"])


def test_sampling_failure_does_not_break_manual_search(client, admin_headers, monkeypatch, caplog):
    group = make_group()
    add_alert(group, labels={"env": "prod"})

    def fail(**kwargs):
        raise OperationalError("private-label-value")

    monkeypatch.setattr(alerts_repo, "recent_alert_labels", fail)
    response = client.get(URL, headers=admin_headers)
    assert response.status_code == 503
    assert "private-label-value" not in response.get_data(as_text=True) + caplog.text
    data = search(client, admin_headers, "env=prod", search_mode="labels")
    assert [row["id"] for row in data["items"]] == [group.id]


def test_suggestions_require_authentication_and_alert_read_scope(client, admin_user):
    assert client.get(URL).status_code == 401
    raw = unique("profile-only")
    tokens_repo.create_token(
        name=unique("profile"), token_prefix=raw[:12], token_hash=hash_token(raw),
        user=admin_user.id, scopes=["profile:read"],
    )
    response = client.get(URL, headers={"Authorization": "Bearer " + raw})
    assert response.status_code == 403


def test_suggestions_openapi():
    operation = build_openapi_spec()["paths"][URL]["get"]
    assert operation["security"] == [{"bearerAuth": []}]
    params = {param["name"]: param for param in operation["parameters"]}
    assert set(params) == {"team_id", "service_id", "key", "prefix"}
    assert params["service_id"]["explode"] is True
    schema = operation["responses"]["200"]["content"]["application/json"]["schema"]
    assert schema["properties"]["items"]["maxItems"] == 20

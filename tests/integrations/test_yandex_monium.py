"""Verify the Cloud Function and native and legacy route intake."""

import json
from unittest.mock import MagicMock

import pytest

from app.modules.db.models import Alert
from app.services.integrations.auth import hash_token
from examples.yandex_monium import index as monium
from tests.factories import create_group, create_route, create_team


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        ("Alarm", ("firing", "critical")),
        ("WARN", ("firing", "warning")),
        ("Warning", ("firing", "warning")),
        ("NO_DATA", ("firing", "warning")),
        ("No data", ("firing", "warning")),
        ("ERROR", ("firing", "critical")),
        ("OK", ("resolved", "info")),
    ],
)
def test_status_mapping(status, expected):
    payload = monium.build_payload({"alertId": "latency", "alertStatus": status})
    assert (payload["status"], payload["severity"]) == expected
    assert payload["title"] == payload["external_id"] == "latency"


@pytest.mark.parametrize(
    "event",
    [
        None,
        {"alertStatus": "ALARM"},
        {"alertId": "latency"},
        {"alertId": "latency", "alertStatus": "unexpected"},
        {"alertId": "latency", "alertStatus": "OK", "labels": ["host"]},
        {"alertId": "latency", "alertStatus": "OK", "labels": {"host": None}},
    ],
)
def test_malformed_notification_fails_before_delivery(event):
    with pytest.raises(ValueError):
        monium.handler(event, None)


@pytest.fixture
def transport(monkeypatch):
    monkeypatch.setenv(
        "INCIDENTRELAY_WEBHOOK_URL", "https://relay.example/api/integrations/webhook"
    )
    monkeypatch.setenv("INCIDENTRELAY_ROUTE_TOKEN", "test-route-token")
    connection = MagicMock()
    monkeypatch.setattr(monium, "HTTPSConnection", connection)
    return connection.return_value


def test_handler_delivers_authenticated_json(transport):
    event = {
        "alertId": "latency",
        "alertName": "Задержка",
        "alertStatus": "ALARM",
        "annotations": {"description": "Too slow", "runbook": "Check the upstream"},
    }
    transport.getresponse.return_value.__enter__.return_value.status = 202
    assert monium.handler(event, None) == {"statusCode": 202}
    args, kwargs = transport.request.call_args
    assert args == ("POST", "/api/integrations/webhook")
    assert kwargs["headers"] == {
        "Authorization": "Bearer test-route-token",
        "Content-Type": "application/json",
    }
    payload = json.loads(kwargs["body"])
    assert payload["title"] == "Задержка"
    assert payload["message"] == "Too slow"
    assert payload["details"]["annotations"] == event["annotations"]
    assert b"test-route-token" not in kwargs["body"]
    transport.close.assert_called_once()


@pytest.mark.parametrize("status", [302, 401, 429, 503])
def test_handler_reports_delivery_failure(transport, status):
    transport.getresponse.return_value.__enter__.return_value.status = status
    with pytest.raises(RuntimeError, match=f"HTTP {status}"):
        monium.handler({"alertId": "latency", "alertStatus": "OK"}, None)
    transport.request.assert_called_once()
    transport.close.assert_called_once()


def test_handler_propagates_timeout(transport):
    transport.getresponse.side_effect = TimeoutError
    with pytest.raises(TimeoutError):
        monium.handler({"alertId": "latency", "alertStatus": "OK"}, None)
    transport.close.assert_called_once()


def test_handler_requires_https(transport, monkeypatch):
    monkeypatch.setenv(
        "INCIDENTRELAY_WEBHOOK_URL", "http://relay.example/api/integrations/webhook"
    )
    with pytest.raises(ValueError, match="HTTPS"):
        monium.handler({"alertId": "latency", "alertStatus": "OK"}, None)
    transport.request.assert_not_called()


@pytest.mark.parametrize(("source", "endpoint"), [
    ("yandex_monium", "/api/integrations/yandex-monium"),
    ("webhook", "/api/integrations/webhook"),
])
def test_route_creation_repeat_and_recovery(client, admin_headers, source, endpoint):
    team = create_team(create_group())
    response = client.post(
        "/api/routes",
        json={"team_id": team.id, "name": "Yandex Monium", "source": source},
        headers=admin_headers,
    )
    assert response.status_code == 201
    route = response.get_json()
    assert route["source"] == source
    assert route["group_by"] == []
    event = {
        "alertId": "latency",
        "alertName": "Latency",
        "alertStatus": "ALARM",
        "labels": {"host": "db1", "env": "prod"},
        "folderId": "",
    }

    def deliver(**updates):
        payload = monium.build_payload({**event, **updates})
        response = client.post(
            endpoint,
            json=payload,
            headers={"Authorization": "Bearer " + route["intake_token"]},
        )
        assert response.status_code in (200, 202), response.get_json()

    deliver(alertStatus="OK")
    assert Alert.select().count() == 0
    deliver()
    first = Alert.get()
    assert first.source == source
    assert first.route_id == route["id"]
    assert first.dedup_key == monium.build_payload(event)["fingerprint"]
    deliver(alertName="Database latency", annotations={"summary": "Above threshold"})
    assert Alert.select().count() == 1
    assert Alert.get_by_id(first.id).message == "Above threshold"
    deliver(labels={"host": "db2", "env": "prod"})
    deliver(alertStatus="OK", labels={"env": "prod", "host": "db1"})
    deliver(alertStatus="OK")
    assert Alert.select().count() == 2
    recovered = Alert.get_by_id(first.id)
    active = Alert.get(Alert.id != first.id)
    assert recovered.status == recovered.group.status == "resolved"
    assert active.status == active.group.status == "firing"
    assert active.group_id != recovered.group_id


def test_monium_requires_its_own_route_token_and_function_fingerprint(client, db):
    endpoint = "/api/integrations/yandex-monium"
    team = create_team(create_group())
    event = monium.build_payload({"alertId": "latency", "alertStatus": "ALARM"})
    assert client.post(endpoint, json=event).status_code == 401
    for source in ("webhook", "yandex_monium"):
        create_route(team, source=source, token_hash=hash_token(source))
    response = client.post(endpoint, json=event, headers={"Authorization": "Bearer webhook"})
    assert response.status_code == 400
    assert response.get_json()["error"] == "route_source_mismatch"
    del event["fingerprint"]
    response = client.post(endpoint, json=event, headers={"Authorization": "Bearer yandex_monium"})
    assert response.status_code == 400
    assert Alert.select().count() == 0

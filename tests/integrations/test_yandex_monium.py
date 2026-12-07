"""Verify the Cloud Function and its contract with the generic webhook."""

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


def test_repeated_delivery_and_recovery_through_webhook(client, db):
    token = "test-monium-token"
    team = create_team(create_group())
    create_route(team, source="webhook", token_hash=hash_token(token))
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
            "/api/integrations/webhook",
            json=payload,
            headers={"Authorization": f"Bearer {token}"},
        )
        assert response.status_code in (200, 202), response.get_json()

    deliver(alertStatus="OK")
    assert Alert.select().count() == 0
    deliver()
    first = Alert.get()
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

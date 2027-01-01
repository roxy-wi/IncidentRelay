"""Direct VictoriaMetrics notifier batches, identity, authorization and recovery."""

from copy import deepcopy

import pytest

from app.api.openapi.spec import build_openapi_spec
from app.modules.db.models import Alert
from app.services.integrations.auth import hash_token
from app.services.orchestration.simulator import (
    OrchestrationSimulationInputError,
    normalize_simulation_payload,
)
from tests.factories import create_group, create_route, create_team

URL = "/api/integrations/vmalert/api/v2/alerts"
HEADERS = {"Authorization": "Bearer vm-test-token"}


@pytest.fixture
def route(db):
    return create_route(
        create_team(create_group()), source="vmalert", token_hash=hash_token("vm-test-token"),
        group_by=["alertgroup", "alertname", "instance"],
    )


def item(instance="db:9100", **fields):
    alert = {
        "labels": {
            "alertgroup": "infra", "alertname": "HighCPU", "severity": "critical",
            "instance": instance, "team": "other", "zone": " Санкт-Петербург ",
        },
        "annotations": {"summary": "CPU 92%", "description": "Check the database"},
        "startsAt": "2025-01-01T10:00:00+03:00",
        "endsAt": "2099-01-01T10:01:00.123456789+03:00",
        "generatorURL": "https://vm.example/vmalert/alert?alert_id=1",
    }
    alert.update(fields)
    return alert


def test_repeated_delivery_and_independent_recovery(client, route):
    response = client.post(URL, headers=HEADERS, json=[item(), item("web:9100")])
    assert response.status_code == 200, response.json
    assert Alert.select().count() == 2
    alerts = {row.labels["instance"]: row for row in Alert.select()}
    db_alert = alerts["db:9100"]
    assert db_alert.team_id == route.team_id and db_alert.route_id == route.id
    assert db_alert.source == "vmalert" and db_alert.status == "firing"
    assert db_alert.severity == "critical"
    assert db_alert.message == "Check the database"
    assert db_alert.labels["hostname"] == "db"
    assert db_alert.labels["zone"] == " Санкт-Петербург "
    assert db_alert.labels["event_link"] == item()["generatorURL"]
    updated = item(annotations={"summary": "CPU 98%"}, generatorURL="https://vm2.example/alert")
    updated["labels"] = dict(reversed(list(updated["labels"].items())))
    assert client.post(URL, headers=HEADERS, json=[updated]).status_code == 200
    assert Alert.select().count() == 2
    refreshed = Alert.get_by_id(db_alert.id)
    assert refreshed.title == "CPU 92%"
    assert refreshed.payload["annotations"]["summary"] == "CPU 98%"
    assert refreshed.labels["generator_url"] == "https://vm2.example/alert"
    resolved = item(endsAt="2025-01-01T07:01:00Z")
    for _ in range(2):
        client.post(URL, headers=HEADERS, json=[resolved])
        assert Alert.get_by_id(db_alert.id).status == "resolved"
    assert Alert.select().count() == 2
    assert Alert.get_by_id(alerts["web:9100"].id).status == "firing"


def test_route_token_scope_and_no_cross_route_recovery(client, route):
    assert client.post(URL, json=[item()]).status_code == 401
    create_route(route.team, source="alertmanager", token_hash=hash_token("other"))
    result = client.post(URL, headers={"Authorization": "Bearer other"}, json=[item()])
    assert result.status_code == 400
    assert result.json["error"] == "route_source_mismatch"
    assert not Alert.select().exists()
    create_route(route.team, source="vmalert", token_hash=hash_token("another"))
    assert client.post(URL, headers=HEADERS, json=[item()]).status_code == 200
    client.post(URL, headers={"Authorization": "Bearer another"}, json=[item(endsAt="2025-01-02T00:00:00Z")])
    assert Alert.get().status == "firing"


@pytest.mark.parametrize("invalid", [
    [], {"alerts": [item()]}, [item(), None], [item(), item(labels={})],
    [item(labels={"alertname": " "})], [item(labels={"alertname": "test", "n": 123})],
    [item(endsAt="tomorrow")], [item(endsAt="2025-01-02T00:00:00")],
    [item(endsAt="2024-01-01T00:00:00Z")], [item(startsAt=123)],
])
def test_bad_batch_has_no_side_effects(client, route, invalid):
    result = client.post(URL, headers=HEADERS, json=invalid)
    assert result.status_code == 400
    assert not Alert.select().exists()


def test_simulation_accepts_native_array_and_single_payload():
    raw = item()
    raw.pop("endsAt")
    raw["annotations"] = {}
    batch = [item(), raw]
    before = deepcopy(batch)
    source, event, count = normalize_simulation_payload(source="vmalert", payload=batch, event_index=1)
    assert source == event["source"] == "vmalert" and count == 2
    assert event["title"] == "HighCPU" and event["status"] == "firing"
    assert event == normalize_simulation_payload(source=source, payload=raw)[1]
    assert batch == before
    with pytest.raises(OrchestrationSimulationInputError):
        normalize_simulation_payload(source=source, payload=[{}])


def test_openapi_declares_array_and_bearer_auth():
    operation = build_openapi_spec()["paths"][URL]["post"]
    assert operation["security"] == [{"bearerAuth": []}]
    schema = operation["requestBody"]["content"]["application/json"]["schema"]
    assert schema["type"] == "array"
    assert schema["items"]["required"] == ["labels"]

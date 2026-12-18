import pytest

from app.services.integrations.auth import hash_token
from app.services.orchestration.simulator import normalize_simulation_payload
from tests.factories import create_group, create_route, create_team


def alertmanager_payload():
    return {
        "status": "firing",
        "alerts": [
            {
                "status": "firing",
                "labels": {
                    "alertname": "DiskFull",
                    "severity": "critical",
                    "instance": "host1",
                },
                "annotations": {
                    "summary": "Disk is full",
                    "description": "/var is 95% full",
                },
                "fingerprint": "disk-full-host1-var",
                "startsAt": "2026-05-18T10:00:00Z",
            }
        ],
    }


def test_alertmanager_endpoint_requires_token(client):
    response = client.post("/api/integrations/alertmanager", json=alertmanager_payload())

    assert response.status_code == 401
    assert response.is_json


def test_alertmanager_endpoint_accepts_valid_route_token(client, monkeypatch, db):
    raw_token = "test-route-token"
    group = create_group(slug="infra")
    team = create_team(group, slug="sre")
    create_route(team, source="alertmanager", token_hash=hash_token(raw_token))

    calls = []

    def fake_process_incoming_alerts(alerts):
        calls.append(alerts)
        return {"ok": True, "count": len(alerts)}, 200

    monkeypatch.setattr(
        "app.views.integrations_view.process_incoming_alerts",
        fake_process_incoming_alerts,
    )

    response = client.post(
        "/api/integrations/alertmanager",
        headers={"Authorization": f"Bearer {raw_token}"},
        json=alertmanager_payload(),
    )

    assert response.status_code == 200
    assert response.get_json() == {"ok": True, "count": 1}
    assert calls[0][0]["source"] == "alertmanager"
    assert calls[0][0]["title"] == "Disk is full"


def test_webhook_endpoint_rejects_invalid_payload_with_valid_route_token(client, db):
    raw_token = "test-route-token"
    group = create_group(slug="infra")
    team = create_team(group, slug="sre")
    create_route(team, source="webhook", token_hash=hash_token(raw_token))

    response = client.post(
        "/api/integrations/webhook",
        headers={"Authorization": f"Bearer {raw_token}"},
        json={"message": "missing required title"},
    )

    assert response.status_code == 400
    assert response.is_json
    assert response.get_json()["error"] == "validation_error"


def test_webhook_uses_first_attachment_title_as_fallback(client, db, monkeypatch):
    raw_token = "test-route-token"
    team = create_team(create_group())
    create_route(team, source="webhook", token_hash=hash_token(raw_token))
    monkeypatch.setattr(
        "app.views.integrations_view.process_incoming_alerts",
        lambda alerts: {"title": alerts[0]["title"]},
    )
    url = f"/api/integrations/webhook/{raw_token}"
    payload = {"attachments": [None, {"title": " "}, {"title": "Error"}, {"title": "Other"}]}
    assert client.post(url, json=payload).get_json() == {"title": "Error"}
    assert client.post(f"{url}/", json={**payload, "title": "Primary"}).get_json() == {"title": "Primary"}


def test_generic_webhook_keeps_custom_slack_fields_out_of_dedup_key(client, db, monkeypatch):
    token = "generic-route-token"
    create_route(create_team(create_group()), source="webhook", token_hash=hash_token(token))
    monkeypatch.setattr("app.views.integrations_view.process_incoming_alerts", lambda alerts: alerts[0])
    url = f"/api/integrations/webhook/{token}"
    generic = {"title": "Deployment", "labels": {"service": "api"}}
    expected = client.post(url, json=generic).get_json()
    attachments = [{"color": "danger", "fields": [{"title": "Project", "value": "infra"}]}]
    alert = client.post(url, json={**generic, "text": "custom", "attachments": attachments}).get_json()
    for key in ("dedup_key", "message", "severity", "labels"):
        assert alert[key] == expected[key]
    assert alert["payload"]["attachments"] == attachments


def test_slack_webhook_formats(client, db, monkeypatch):
    raw_token = "slack-route-token"
    create_route(create_team(create_group()), source="webhook", token_hash=hash_token(raw_token))
    url = f"/api/integrations/webhook/{raw_token}"
    monkeypatch.setattr(
        "app.views.integrations_view.process_incoming_alerts",
        lambda alerts: alerts[0],
    )
    text = "Service unavailable\n" + "x" * 300
    alert = client.post(url, json={"text": text}).get_json()
    assert alert["title"] == "Service unavailable"
    assert alert["message"] == text

    payload = {"text": "GlitchTip Alert", "team": " sre ", "attachments": [{
        "title": "ZeroDivisionError",
        "title_link": "https://example.com/issue/2",
        "text": "trigger_error",
        "color": "danger",
        "fields": [
            {"title": "Project", "value": "my-project"},
            {"title": "Имя сервиса", "value": "Биллинг"},
        ],
    }]}
    alert = client.post(url, json=payload).get_json()
    _, simulated, _ = normalize_simulation_payload(source="webhook", payload=payload)
    assert simulated == alert
    assert alert["title"] == "ZeroDivisionError"
    assert alert["message"] == "trigger_error"
    assert alert["severity"] == "critical"
    assert alert["labels"] == {
        "event_link": "https://example.com/issue/2",
        "project": "my-project",
        "имя_сервиса": "Биллинг",
    }
    fields = payload["attachments"][0]["fields"]
    fields.reverse()
    assert client.post(url, json=payload).get_json()["dedup_key"] == alert["dedup_key"]
    fields[0]["value"] = "Другой сервис"
    assert client.post(url, json=payload).get_json()["dedup_key"] != alert["dedup_key"]

    alert = client.post(url, json={"blocks": [
        {"type": "header", "text": {"type": "plain_text", "text": "Deployment"}},
        {"type": "section", "fields": [{"type": "mrkdwn", "text": "*Status*: failed"}]},
    ]}).get_json()
    assert alert["title"] == "Deployment"
    assert alert["message"] == "Deployment\n*Status*: failed"
    section = {"type": "rich_text_section", "elements": [
        {"type": "text", "text": "Deployment "},
        {"type": "text", "text": "failed", "style": {"bold": True}},
    ]}
    alert = client.post(url, json={"blocks": [{"type": "rich_text", "elements": [
        section,
        {"type": "rich_text_list", "style": "bullet", "elements": [
            {"type": "rich_text_section", "elements": [
                {"type": "link", "url": "https://example.com/log"},
            ]},
        ]},
    ]}]}).get_json()
    assert alert["title"] == "Deployment failed"
    assert alert["message"] == "Deployment failed\nhttps://example.com/log"
    message = "\n \t\nDeployment failed\nSee logs"
    section = {"type": "rich_text_section", "elements": [{"type": "text", "text": message}]}
    response = client.post(url, json={"blocks": [{"type": "rich_text", "elements": [section]}]})
    assert response.status_code == 200
    assert response.get_json()["title"] == "Deployment failed"
    assert response.get_json()["message"] == message
    dedup_keys = []
    for issue in ("123", "456", "123"):
        issue_url = f"https://example.com/issues/{issue}"
        link = {"type": "link", "text": "Open issue", "url": issue_url}
        block = {"type": "rich_text", "elements": [{"type": "rich_text_section", "elements": [link]}]}
        alert = client.post(url, json={"text": "Deployment failed", "blocks": [block]}).get_json()
        assert alert["title"] == "Deployment failed"
        assert alert["message"] == f"Open issue ({issue_url})"
        assert alert["labels"]["event_link"] == issue_url
        dedup_keys.append(alert["dedup_key"])
    assert dedup_keys[0] != dedup_keys[1]
    assert dedup_keys[0] == dedup_keys[2]
    assert client.post(url, json={"text": " ", "blocks": [None]}).status_code == 400


@pytest.mark.parametrize("location", ["accessory", "fields", "elements"])
def test_slack_nested_event_link_distinguishes_alerts(location):
    keys = []
    for issue in ("123", "456", "123"):
        issue_url = f"https://example.com/issues/{issue}"
        link_text = {"type": "mrkdwn", "text": f"<{issue_url}|Open issue>"}
        if location == "accessory":
            block = {
                "type": "section", "text": {"type": "mrkdwn", "text": "Deployment failed"},
                "accessory": {"type": "button", "text": {"type": "plain_text", "text": "Open issue"}, "url": issue_url},
            }
        elif location == "fields":
            block = {"type": "section", "fields": [link_text]}
        else:
            block = {"type": "context", "elements": [link_text]}
        payload = {"text": "Deployment failed", "blocks": [block]}
        _, alert, _ = normalize_simulation_payload(source="webhook", payload=payload)
        assert alert["labels"]["event_link"] == issue_url
        keys.append(alert["dedup_key"])
    assert keys[0] != keys[1]
    assert keys[0] == keys[2]


def librenms_payload(**overrides):
    payload = {
        "id": "12345",
        "uid": "lnms-alert-12345",
        "state": "1",
        "severity": "critical",
        "title": "Device down",
        "message": "Device router1 is unreachable",
        "hostname": "router1",
        "device_id": "77",
        "ip": "10.0.0.1",
        "os": "ios",
        "type": "network",
        "hardware": "Cisco IOS",
        "version": "17.9",
        "location": "DC1",
        "rule": "Device down",
        "timestamp": "2026-06-17 10:00:00",
        "team": "sre",
        "librenms_url": "https://librenms.example.com",
        "labels": {
            "environment": "prod",
        },
    }
    payload.update(overrides)
    return payload


def test_librenms_endpoint_accepts_valid_route_token(client, monkeypatch, db):
    raw_token = "test-route-token"

    group = create_group(slug="infra")
    team = create_team(group, slug="sre")
    create_route(
        team,
        source="librenms",
        token_hash=hash_token(raw_token),
    )

    calls = []

    def fake_process_incoming_alerts(alerts):
        calls.append(alerts)
        return {"ok": True, "count": len(alerts)}, 200

    monkeypatch.setattr(
        "app.views.integrations_view.process_incoming_alerts",
        fake_process_incoming_alerts,
    )

    response = client.post(
        "/api/integrations/librenms",
        headers={"Authorization": f"Bearer {raw_token}"},
        json=librenms_payload(),
    )

    assert response.status_code == 200
    assert response.get_json() == {"ok": True, "count": 1}

    alert = calls[0][0]

    assert alert["source"] == "librenms"
    assert alert["team_slug"] == "sre"
    assert alert["external_id"] == "lnms-alert-12345"
    assert alert["title"] == "Device down"
    assert alert["message"] == "Device router1 is unreachable"
    assert alert["severity"] == "critical"
    assert alert["status"] == "firing"
    assert alert["labels"]["hostname"] == "router1"
    assert alert["labels"]["device_id"] == "77"
    assert alert["labels"]["event_link"] == (
        "https://librenms.example.com/device/device=router1/"
    )


def test_librenms_recovery_is_normalized_as_resolved(client, monkeypatch, db):
    raw_token = "test-route-token"

    group = create_group(slug="infra")
    team = create_team(group, slug="sre")
    create_route(
        team,
        source="librenms",
        token_hash=hash_token(raw_token),
    )

    calls = []

    def fake_process_incoming_alerts(alerts):
        calls.append(alerts)
        return {"ok": True, "count": len(alerts)}, 200

    monkeypatch.setattr(
        "app.views.integrations_view.process_incoming_alerts",
        fake_process_incoming_alerts,
    )

    response = client.post(
        "/api/integrations/librenms",
        headers={"Authorization": f"Bearer {raw_token}"},
        json=librenms_payload(state="0"),
    )

    assert response.status_code == 200

    alert = calls[0][0]

    assert alert["source"] == "librenms"
    assert alert["status"] == "resolved"
    assert alert["dedup_key"]


def test_librenms_endpoint_rejects_empty_payload_with_valid_route_token(
    client,
    db,
):
    raw_token = "test-route-token"

    group = create_group(slug="infra")
    team = create_team(group, slug="sre")
    create_route(
        team,
        source="librenms",
        token_hash=hash_token(raw_token),
    )

    response = client.post(
        "/api/integrations/librenms",
        headers={"Authorization": f"Bearer {raw_token}"},
        json={},
    )

    assert response.status_code == 400
    assert response.is_json
    assert response.get_json()["error"] == "validation_error"


def test_librenms_endpoint_requires_token(client):
    response = client.post(
        "/api/integrations/librenms",
        json=librenms_payload(),
    )

    assert response.status_code == 401
    assert response.is_json
    assert response.get_json()["error"] == "Route intake token is required"


def test_librenms_firing_and_recovery_use_same_dedup_key(
    client,
    monkeypatch,
    db,
):
    raw_token = "test-route-token"

    group = create_group(slug="infra")
    team = create_team(group, slug="sre")
    create_route(
        team,
        source="librenms",
        token_hash=hash_token(raw_token),
    )

    calls = []

    def fake_process_incoming_alerts(alerts):
        calls.append(alerts)
        return {"ok": True, "count": len(alerts)}, 200

    monkeypatch.setattr(
        "app.views.integrations_view.process_incoming_alerts",
        fake_process_incoming_alerts,
    )

    firing_response = client.post(
        "/api/integrations/librenms",
        headers={"Authorization": f"Bearer {raw_token}"},
        json=librenms_payload(state="1"),
    )
    assert firing_response.status_code == 200

    recovery_response = client.post(
        "/api/integrations/librenms",
        headers={"Authorization": f"Bearer {raw_token}"},
        json=librenms_payload(
            state="0",
            severity="ok",
            message="Device router1 recovered",
        ),
    )
    assert recovery_response.status_code == 200

    firing_alert = calls[0][0]
    recovery_alert = calls[1][0]

    assert firing_alert["status"] == "firing"
    assert recovery_alert["status"] == "resolved"
    assert firing_alert["external_id"] == recovery_alert["external_id"]
    assert firing_alert["dedup_key"] == recovery_alert["dedup_key"]


def test_librenms_endpoint_accepts_payload_with_labels_only(
    client,
    monkeypatch,
    db,
):
    raw_token = "test-route-token"

    group = create_group(slug="infra")
    team = create_team(group, slug="sre")
    create_route(
        team,
        source="librenms",
        token_hash=hash_token(raw_token),
    )

    calls = []

    def fake_process_incoming_alerts(alerts):
        calls.append(alerts)
        return {"ok": True, "count": len(alerts)}, 200

    monkeypatch.setattr(
        "app.views.integrations_view.process_incoming_alerts",
        fake_process_incoming_alerts,
    )

    response = client.post(
        "/api/integrations/librenms",
        headers={"Authorization": f"Bearer {raw_token}"},
        json={
            "labels": {
                "alertname": "LibreNMS custom alert",
                "hostname": "router1",
                "severity": "warning",
                "team": "sre",
            }
        },
    )

    assert response.status_code == 200, response.get_json()

    alert = calls[0][0]

    assert alert["source"] == "librenms"
    assert alert["team_slug"] == "sre"
    assert alert["title"] == "LibreNMS custom alert"
    assert alert["severity"] == "warning"
    assert alert["status"] == "firing"
    assert alert["labels"]["hostname"] == "router1"


def test_librenms_endpoint_uses_explicit_fingerprint_as_dedup_key(
    client,
    monkeypatch,
    db,
):
    raw_token = "test-route-token"

    group = create_group(slug="infra")
    team = create_team(group, slug="sre")
    create_route(
        team,
        source="librenms",
        token_hash=hash_token(raw_token),
    )

    calls = []

    def fake_process_incoming_alerts(alerts):
        calls.append(alerts)
        return {"ok": True, "count": len(alerts)}, 200

    monkeypatch.setattr(
        "app.views.integrations_view.process_incoming_alerts",
        fake_process_incoming_alerts,
    )

    response = client.post(
        "/api/integrations/librenms",
        headers={"Authorization": f"Bearer {raw_token}"},
        json=librenms_payload(
            fingerprint="librenms-router1-device-down",
        ),
    )

    assert response.status_code == 200, response.get_json()

    alert = calls[0][0]

    assert alert["dedup_key"] == "librenms-router1-device-down"


def test_librenms_endpoint_prefers_explicit_event_link(
    client,
    monkeypatch,
    db,
):
    raw_token = "test-route-token"

    group = create_group(slug="infra")
    team = create_team(group, slug="sre")
    create_route(
        team,
        source="librenms",
        token_hash=hash_token(raw_token),
    )

    calls = []

    def fake_process_incoming_alerts(alerts):
        calls.append(alerts)
        return {"ok": True, "count": len(alerts)}, 200

    monkeypatch.setattr(
        "app.views.integrations_view.process_incoming_alerts",
        fake_process_incoming_alerts,
    )

    response = client.post(
        "/api/integrations/librenms",
        headers={"Authorization": f"Bearer {raw_token}"},
        json=librenms_payload(
            event_link="https://librenms.example.com/alerts/12345",
            librenms_url="https://librenms.example.com",
        ),
    )

    assert response.status_code == 200, response.get_json()

    alert = calls[0][0]

    assert alert["labels"]["event_link"] == (
        "https://librenms.example.com/alerts/12345"
    )

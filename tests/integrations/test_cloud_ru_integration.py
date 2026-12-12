from unittest.mock import Mock

import pytest
import requests

from app.api.schemas.routes import RouteCreateSchema
from app.modules.db.models import Alert, AlertGroup
from app.services.integrations.cloud_ru_smn import (
    CloudRuSmnError,
    build_cloud_ru_smn_signing_string,
    validate_cloud_ru_signing_cert_url,
    validate_cloud_ru_smn_message,
)
from app.services.integrations.normalizers.cloud_ru import normalize_cloud_ru
from tests.factories import create_group, create_route, create_team


TOPIC_URN = "urn:smn:ru-moscow-1:project-123:incidentrelay"


def cloud_ru_envelope(*, alarm_status="alarm", alarm_level=2, alarm_id="alarm-123"):
    return {
        "type": "Notification",
        "message_id": "smn-message-1",
        "topic_urn": TOPIC_URN,
        "subject": "[Major Alarm] Cloud Eye notification",
        "message": {
            "message_type": "alarm",
            "alarm_id": alarm_id,
            "alarm_name": "checkout-api-cpu",
            "alarm_status": alarm_status,
            "alarm_level": alarm_level,
            "namespace": "SYS.ECS",
            "metric_name": "cpu_util",
            "dimension": "instance_id:instance-123",
            "alarm_description": "CPU usage crossed the configured threshold",
        },
        "timestamp": "2026-09-17T10:00:00Z",
        "signature_version": "v1",
        "signature": "c2lnbmF0dXJl",
        "signing_cert_url": "https://smn.ru-moscow-1.hc.cloud.ru/SMN_ru-moscow-1_test.pem",
    }


def test_normalize_cloud_ru_cloud_eye_alarm():
    alert = normalize_cloud_ru(cloud_ru_envelope())[0]

    assert alert["source"] == "cloud_ru"
    assert alert["status"] == "firing"
    assert alert["severity"] == "high"
    assert alert["dedup_key"] == "alarm-123"
    assert alert["title"] == "checkout-api-cpu"
    assert alert["labels"]["cloud_ru_alarm_id"] == "alarm-123"
    assert alert["labels"]["cloud_ru_namespace"] == "SYS.ECS"
    assert alert["labels"]["cloud_ru_metric_name"] == "cpu_util"
    assert alert["labels"]["cloud_ru_dimension_instance_id"] == "instance-123"


def test_cloud_ru_resolved_uses_same_dedup_key():
    firing = normalize_cloud_ru(cloud_ru_envelope(alarm_status="alarm"))[0]
    resolved = normalize_cloud_ru(cloud_ru_envelope(alarm_status="ok"))[0]

    assert firing["status"] == "firing"
    assert resolved["status"] == "resolved"
    assert firing["dedup_key"] == resolved["dedup_key"]


def test_route_schema_requires_cloud_ru_topic_urn():
    with pytest.raises(ValueError, match="Topic URN"):
        RouteCreateSchema(team_id=1, name="Cloud.ru alerts", source="cloud_ru")

    route = RouteCreateSchema(
        team_id=1,
        name="Cloud.ru alerts",
        source="cloud_ru",
        integration_config={"cloud_ru": {"topic_urn": TOPIC_URN}},
    )
    assert route.source == "cloud_ru"


def test_cloud_ru_signing_string_matches_documented_v1_order():
    envelope = cloud_ru_envelope()
    envelope["message"] = '{"alarm_id":"alarm-123"}'

    signing = build_cloud_ru_smn_signing_string(envelope)

    assert signing.startswith('message\n{"alarm_id":"alarm-123"}\nmessage_id\n')
    assert signing.endswith(f"topic_urn\n{TOPIC_URN}\ntype\nNotification\n")


@pytest.mark.parametrize(
    "url",
    [
        "https://127.0.0.1/cert.pem",
        "https://cloud.ru/cert.pem",
        "https://smn.ru-moscow-1.hc.cloud.ru.example.org/cert.pem",
        "https://other.smn.ru-moscow-1.hc.cloud.ru/cert.pem",
        "http://smn.ru-moscow-1.hc.cloud.ru/cert.pem",
        "https://smn.ru-moscow-1.hc.cloud.ru:8443/cert.pem",
        "https://user@smn.ru-moscow-1.hc.cloud.ru/cert.pem",
        "https://smn.ru-moscow-1.hc.cloud.ru/cert.pem?version=1",
        "https://smn.ru-moscow-1.hc.cloud.ru/cert.pem#fragment",
        "https://smn.ru-moscow-1.hc.cloud.ru/cert.txt",
    ],
)
def test_cloud_ru_rejects_invalid_signing_certificate_url(url):
    with pytest.raises(CloudRuSmnError) as exc:
        validate_cloud_ru_signing_cert_url(url)

    assert exc.value.status_code == 403
    assert exc.value.code == "cloud_ru_smn_invalid_certificate_url"


def test_cloud_ru_fetches_certificate_from_trusted_smn_host(monkeypatch):
    envelope = cloud_ru_envelope()
    expected_url = envelope["signing_cert_url"]
    envelope["signing_cert_url"] = expected_url.replace(
        "smn.ru-moscow-1.hc.cloud.ru", "SMN.RU-MOSCOW-1.HC.CLOUD.RU.:443"
    )
    get = Mock(side_effect=requests.ConnectionError)
    monkeypatch.setattr("app.services.integrations.cloud_ru_smn.requests.get", get)

    with pytest.raises(CloudRuSmnError) as exc:
        validate_cloud_ru_smn_message(envelope, TOPIC_URN)

    get.assert_called_once_with(expected_url, timeout=10, allow_redirects=False)
    assert exc.value.code == "cloud_ru_smn_certificate_unavailable"


@pytest.mark.parametrize(
    "message_type",
    ["Notification", "SubscriptionConfirmation", "UnsubscribeConfirmation"],
)
def test_cloud_ru_webhook_rejects_object_storage_certificate(
    client, db, monkeypatch, message_type
):
    team = create_team(create_group(slug="platform"), slug="sre")
    route = create_route(
        team,
        source="cloud_ru",
        integration_config={"cloud_ru": {"topic_urn": TOPIC_URN}},
    )
    envelope = cloud_ru_envelope()
    envelope["type"] = message_type
    envelope["signing_cert_url"] = "https://bucket.s3.cloud.ru/cert.pem"
    if message_type != "Notification":
        envelope["subscribe_url"] = "https://smn.ru-moscow-1.hc.cloud.ru/confirm"
    get = Mock(side_effect=AssertionError("Unexpected network request"))
    monkeypatch.setattr("app.services.integrations.cloud_ru_smn.requests.get", get)

    response = client.post(f"/api/integrations/cloud-ru/{route.id}", json=envelope)

    assert response.status_code == 403
    assert response.get_json()["error"] == "cloud_ru_smn_invalid_certificate_url"
    get.assert_not_called()
    assert not Alert.select().where(Alert.source == "cloud_ru").exists()


def test_cloud_ru_webhook_firing_and_resolved_update_same_alert(client, db, monkeypatch):
    group = create_group(slug="platform")
    team = create_team(group, slug="sre")
    route = create_route(
        team,
        source="cloud_ru",
        integration_config={"cloud_ru": {"topic_urn": TOPIC_URN}},
    )

    monkeypatch.setattr(
        "app.views.integrations_view.validate_cloud_ru_smn_message",
        lambda envelope, expected_topic_urn: True,
    )

    headers = {
        "X-SMN-MESSAGE-TYPE": "Notification",
        "X-SMN-MESSAGE-ID": "smn-message-1",
        "X-SMN-TOPIC-URN": TOPIC_URN,
    }

    response = client.post(
        f"/api/integrations/cloud-ru/{route.id}",
        headers=headers,
        json=cloud_ru_envelope(alarm_status="alarm"),
    )
    assert response.status_code in {200, 202}

    response = client.post(
        f"/api/integrations/cloud-ru/{route.id}",
        headers=headers,
        json=cloud_ru_envelope(alarm_status="ok"),
    )
    assert response.status_code in {200, 202}

    alerts = list(Alert.select().where(Alert.source == "cloud_ru"))
    assert len(alerts) == 1
    assert alerts[0].status == "resolved"

    groups = list(AlertGroup.select().where(AlertGroup.route == route.id))
    assert len(groups) == 1
    assert groups[0].status == "resolved"


def test_cloud_ru_webhook_rejects_header_mismatch(client, db, monkeypatch):
    group = create_group(slug="platform")
    team = create_team(group, slug="sre")
    route = create_route(
        team,
        source="cloud_ru",
        integration_config={"cloud_ru": {"topic_urn": TOPIC_URN}},
    )

    monkeypatch.setattr(
        "app.views.integrations_view.validate_cloud_ru_smn_message",
        lambda envelope, expected_topic_urn: True,
    )

    response = client.post(
        f"/api/integrations/cloud-ru/{route.id}",
        headers={"X-SMN-TOPIC-URN": "urn:smn:wrong"},
        json=cloud_ru_envelope(),
    )

    assert response.status_code == 400
    assert response.get_json()["error"] == "cloud_ru_smn_header_mismatch"

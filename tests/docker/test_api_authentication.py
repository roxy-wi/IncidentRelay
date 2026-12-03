"""Verify protected and public API requests with the shipped Docker auth settings."""

from pathlib import Path

import pytest

from app.modules.db.models import Alert, ServiceImpactSnapshot
from app.services.integrations.auth import hash_token
from app.settings import Config, Settings
from tests.factories import create_group, create_heartbeat, create_route, create_team


DOCKER_DIR = Path(__file__).resolve().parents[2] / "docker"


@pytest.fixture(params=["incidentrelay.docker.conf", "incidentrelay.postgres.conf"])
def docker_client(request, monkeypatch, client):
    """Use the packaged auth setting with the isolated test database."""
    settings = Settings(DOCKER_DIR / request.param, environ={})
    monkeypatch.setattr(Config, "API_AUTH_REQUIRED", settings.get_bool("auth", "api_auth_required"))
    return client


def test_snapshot_api_requires_authentication(docker_client, admin_headers):
    url = "/api/services/impact/snapshots"
    assert docker_client.get(url).status_code == 401
    assert docker_client.post(url, json={}).status_code == 401
    assert not ServiceImpactSnapshot.select().exists()

    assert docker_client.post(url, json={}, headers=admin_headers).status_code == 201


def test_webhook_accepts_route_token_without_login(docker_client):
    token = "test-webhook-route-token"
    team = create_team(create_group())
    route = create_route(team, source="webhook", token_hash=hash_token(token))
    url = "/api/integrations/webhook"
    payload = {"title": "Disk full", "status": "firing"}

    assert docker_client.post(url, json=payload).status_code == 401
    assert not Alert.select().exists()

    headers = {"Authorization": f"Bearer {token}"}
    assert docker_client.get("/api/services/impact/snapshots", headers=headers).status_code == 401
    assert docker_client.post(url, json=payload, headers=headers).status_code == 200
    assert Alert.get().route_id == route.id


def test_heartbeat_ping_accepts_its_own_token(docker_client):
    token = "test-heartbeat-token"
    team = create_team(create_group())
    route = create_route(team, source="heartbeat")
    heartbeat = create_heartbeat(team, route, token_hash=hash_token(token))

    assert docker_client.get("/api/heartbeats").status_code == 401
    assert docker_client.get("/api/heartbeats/ping/unknown-token").status_code == 404
    response = docker_client.get(f"/api/heartbeats/ping/{token}")
    assert response.status_code == 200
    assert response.get_json()["heartbeat"]["id"] == heartbeat.id

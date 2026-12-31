"""Exercise Argo CD Notifications through the authenticated HTTP endpoint."""

from importlib import import_module

import pytest
from peewee import SqliteDatabase
from pydantic import ValidationError

from app.api.openapi.spec import build_openapi_spec
from app.api.schemas.change_integrations import SourceUpdate
from app.modules.db.models import Change, ChangeEvent, SystemSettings
from app.services.change_intelligence import administration as admin
from tests.integrations.test_change_integrations import credential, grant, revision, setup_identity

__all__ = ["setup_identity"]


@pytest.fixture
def argo(setup_identity):
    integration, source, service, actor = setup_identity
    SystemSettings.update(change_intake_enabled=True).execute()
    permission = grant(setup_identity)
    mapping = {
        "namespace": "argocd", "application": "payments", "environment": "prod",
        "service_ids": [service.id],
    }
    source = admin.update_source(
        integration.id, source.id,
        SourceUpdate(expected_revision=revision(integration), argocd_mappings=[mapping]),
        actor_id=actor.id,
    )
    _, raw = credential(setup_identity)
    return source, permission, raw


def send(client, argo, **overrides):
    source, _, raw = argo
    payload = {
        "application": "payments", "namespace": "argocd", "uid": "app-1",
        "phase": "Succeeded", "started_at": "2026-01-01T10:00:00Z",
        "finished_at": "2026-01-01T10:01:00Z", "revision": "beef",
        "application_url": "https://cd.example.org/applications/argocd/payments",
    }
    payload.update(overrides)
    return client.post(
        f"/api/change-events/argocd/{source.id}", json=payload,
        headers={"Authorization": "Bearer " + raw},
    )


def test_operation_order_retry_and_resync(client, argo):
    completed = send(client, argo)
    assert completed.status_code == 201, completed.json
    assert completed.json["references"]["resolved"] == 1
    started = send(client, argo, phase="Running", finished_at=None, revision=None)
    assert started.status_code == 201
    assert started.json["change_uid"] == completed.json["change_uid"]
    assert started.json["status"] == "succeeded"
    change = Change.get()
    assert change.external_url == "https://cd.example.org/applications/argocd/payments"
    assert ChangeEvent.get(ChangeEvent.event_type == "change.succeeded").details["revision"] == "beef"
    assert change.environment == "prod"
    assert change.owner_team_id == argo[0].owner_team_id
    assert change.started_at.minute == 0 and change.completed_at.minute == 1
    assert send(client, argo, revision="changed").status_code == 409
    repeat = send(client, argo, started_at="2026-01-01T10:00:30Z")
    assert repeat.status_code == 201
    assert repeat.json["change_uid"] != completed.json["change_uid"]
    argo[0].argocd_mappings = []
    argo[0].save()
    retry = send(client, argo, started_at="2026-01-01T11:00:00+01:00")
    assert retry.status_code == 200
    assert retry.json["event_uid"] == completed.json["event_uid"]
    assert retry.json["revision"] == started.json["revision"]
    assert ChangeEvent.select().count() == 3


@pytest.mark.parametrize("phase", ["Failed", "Error"])
def test_failed_operation(client, argo, phase):
    assert send(client, argo, phase=phase).json["status"] == "failed"


def test_access_and_mapping(client, argo, admin_headers):
    source, permission, _ = argo
    url = f"/api/change-events/argocd/{source.id}"
    assert client.post(url, json={}, headers=admin_headers).status_code == 401
    assert client.post(url, json={}).status_code == 401
    assert send(client, argo, namespace="other").json["status"] == "ignored"
    assert send(client, argo, application="other").json["status"] == "ignored"
    permission.active = False
    permission.save()
    assert send(client, argo).status_code == 403
    assert not Change.select().exists()
    with pytest.raises(ValidationError):
        SourceUpdate(expected_revision=1, argocd_mappings=source.argocd_mappings * 2)


@pytest.mark.parametrize("patch", [
    {"finished_at": None}, {"phase": "Running"}, {"phase": "Healthy"},
    {"started_at": "2026-01-01T11:00:00Z"}, {"started_at": "2026-01-01T10:00:00"},
    {"application_url": "https://secret@cd.example.org"}, {"service_ids": [1]},
])
def test_bad_event(client, argo, patch):
    assert send(client, argo, **patch).status_code == 422
    assert not ChangeEvent.select().exists()


def test_argocd_api_contract():
    spec = build_openapi_spec()
    operation = spec["paths"]["/api/change-events/argocd/{source_id}"]["post"]
    assert operation["security"] == [{"bearerAuth": []}]
    assert "started_at" in spec["components"]["schemas"]["ArgoCDSync"]["required"]
    patch = spec["paths"]["/api/admin/change-integrations/{integration_id}/sources/{source_id}"]["patch"]
    properties = patch["requestBody"]["content"]["application/json"]["schema"]["properties"]
    assert "application" in properties["argocd_mappings"]["items"]["required"]


def test_upgrade_preserves_existing_sources(monkeypatch):
    migration = import_module("app.migrations.20261230010000_argocd_change_mappings")
    db = SqliteDatabase(":memory:")
    monkeypatch.setattr(migration, "init_database", lambda: db)
    with db:
        db.execute_sql("CREATE TABLE change_source (source TEXT, gitlab_mappings TEXT)")
        db.execute_sql("INSERT INTO change_source VALUES ('existing', '[{}]')")
        migration.upgrade()
        migration.upgrade()
        assert db.execute_sql("SELECT * FROM change_source").fetchall() == [("existing", "[{}]", "[]")]

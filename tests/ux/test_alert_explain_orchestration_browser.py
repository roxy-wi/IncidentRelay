"""Exercise the alert Explain viewer with recorded global and service executions."""

import json
import os
import shutil
import subprocess
import threading
from datetime import timedelta
from pathlib import Path

import pytest
from werkzeug.serving import make_server

from app.login import create_access_token
from app.modules.common import utc_now
from app.modules.db.models import Incident, IncidentAlertGroupLink, IncidentDraft, OnCallRole
from app.services.alerts.lifecycle import upsert_alert
from app.services.orchestration.webhooks import create_webhook_action
from app.settings import Config
from tests.factories import (
    add_user_to_team, create_group, create_rotation, create_route, create_service, create_team, create_user,
)
from tests.orchestration.test_orchestration_runtime import _publish
from tests.orchestration.test_orchestration_simulator import _event


@pytest.mark.skipif(os.environ.get("INCIDENTRELAY_BROWSER_TESTS") != "1", reason="Enable browser tests")
def test_alert_explain_orchestration_in_browser(app, db, monkeypatch):
    group = create_group()
    team = create_team(group)
    service = create_service(team)
    route = create_route(team, service=service)
    viewer = create_user(group=group, group_role="viewer")
    admin = create_user(group=group, is_admin=True)
    add_user_to_team(team, viewer)
    rotation = create_rotation(team, users=[viewer], start_at=utc_now() - timedelta(days=2))
    rotation.on_call_role = "incident_responder"
    rotation.save()
    duty = OnCallRole.get(team=team, slug="incident_responder")
    assign = {"type": "assign_incident_participant", "role": "responder"}
    orchestration = _publish(group, [
        {"name": "Stage only", "condition_tree": {"field": "labels.environment", "operator": "equals", "value": "stage"},
         "actions": [{"type": "set_title", "value": "Staging"}]},
        {"name": "Production <API>", "condition_tree": {"field": "labels.environment", "operator": "equals", "value": "prod"},
         "actions": [{"type": "set_title", "value": "Proposed title"}, {"type": "declare_incident"},
                     {"type": "attach_to_open_incident", "trigger": {"type": "escalation", "level": 2}},
                     assign,
                     {"type": "set_alert_group_classification", "classification": "known_issue"}]},
    ], mode="shadow")
    _publish(group, [
        {"name": "Page on call", "condition_tree": {}, "actions": [
            {"type": "set_severity", "value": "critical"}, {"type": "declare_incident"},
            {**assign, "on_call_role_id": duty.id},
            {"type": "set_alert_group_classification", "classification": "incident"},
        ]},
    ], scope="service", service=service)
    full = upsert_alert(_event(route, dedup="explain-full"))
    monkeypatch.setattr(Config, "ALERT_EXPLAIN_TRACE_LEVEL", "compact")
    repeated = upsert_alert(_event(route, dedup="explain-full"))
    assert repeated.group_id == full.group_id
    compact = upsert_alert(_event(route, dedup="explain-compact"))
    orphan = upsert_alert({**_event(route, dedup="orphan-resolve"), "status": "resolved"})
    assert orphan.alert_id is None
    draft_team = create_team(group)
    add_user_to_team(draft_team, viewer, "viewer")
    draft_service = create_service(draft_team)
    draft_route = create_route(draft_team, service=draft_service)
    _publish(group, [
        {"name": "Review", "condition_tree": {}, "actions": [
            {"type": "create_incident_draft"}, {**assign, "on_call_role_id": duty.id},
        ]},
    ], scope="service", service=draft_service)
    proposal = upsert_alert(_event(draft_route, title="Disk full", dedup="draft-one"))
    other = upsert_alert(_event(draft_route, title="Slow requests", dedup="draft-two"))
    assert IncidentDraft.select().count() == 2
    create_webhook_action(group_id=group.id, name="Page responder", url="https://example.com/oncall")

    server = make_server("127.0.0.1", 0, app, threaded=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        fixture = {
            "baseUrl": f"http://127.0.0.1:{server.server_port}",
            "token": create_access_token(viewer)[0],
            "compactId": compact.group_id,
            "alertId": full.group_id,
            "automatedIncidentId": IncidentAlertGroupLink.get(alert_group=full.group_id).incident_id,
            "firstTrace": full.trace_id,
            "latestTrace": repeated.trace_id,
            "childId": repeated.alert_id,
            "orchestrationId": orchestration.id,
            "routeId": route.id,
            "dutyId": duty.id,
            "participant": viewer.display_name or viewer.username,
            "source": route.source,
            "adminToken": create_access_token(admin)[0],
            "draftId": proposal.group_id,
        }
        result = subprocess.run(
            [shutil.which("node") or "node", "tests/ux/alert_explain_orchestration.browser.js"],
            cwd=Path(__file__).resolve().parents[2],
            env={**os.environ, "ALERT_EXPLAIN_FIXTURE": json.dumps(fixture)},
            capture_output=True, text=True, encoding="utf-8", timeout=90,
        )
        assert result.returncode == 0, result.stderr
        assert IncidentDraft.get(IncidentDraft.alert_group == other.group_id).state == "dismissed"
        incident = Incident.get(Incident.title == "Storage outage")
        assert incident.priority.slug == "p1" and incident.description == "Writes blocked"
    finally:
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()

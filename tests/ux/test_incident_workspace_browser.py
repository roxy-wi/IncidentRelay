"""Real-browser workspace regression suite against an isolated Flask database.

Run with INCIDENTRELAY_BROWSER_TESTS=1 and Node's `playwright` installed.
Use PLAYWRIGHT_CHANNEL=chrome for an installed Chrome, or install Chromium
with `npx playwright install chromium`. No production server is used.
"""

import json
import os
import shutil
import subprocess
import threading
from datetime import datetime
from pathlib import Path

import pytest
from werkzeug.serving import make_server

from app.login import create_access_token
from app.modules.db.models import Incident, IncidentAlertGroupLink, IncidentEvent, OnCallRole, Rotation
from app.services.incidents.coordinator import resolve_coordinator, set_coordinator
from tests.factories import (
    add_user_to_team, create_group, create_impact_alert_group, create_rotation, create_service,
    create_team, create_user,
)


@pytest.mark.skipif(os.environ.get("INCIDENTRELAY_BROWSER_TESTS") != "1",
                    reason="Enable INCIDENTRELAY_BROWSER_TESTS and install Node playwright")
def test_incident_workspace_in_browser(app, db, monkeypatch):
    """Exercise production HTML/JS, real APIs, navigation and failure handling."""
    monkeypatch.setattr("app.services.incidents.stakeholders.notify_stakeholders", lambda *a, **k: None)
    group = create_group()
    team = create_team(group)
    team.classification_policy = "required_before_manual_close"
    team.save()
    admin = create_user(group=group, is_admin=True)
    user = create_user(group=group)
    add_user_to_team(team, user, role="responder")
    reader = create_user(group=group, group_role="viewer")
    add_user_to_team(team, reader, role="viewer")
    for person in (user, reader):
        duty = create_rotation(team, users=[person])
        duty.on_call_role = "incident_responder"
        duty.save(only=[Rotation.on_call_role])
    support = OnCallRole.create(team=team, slug="db_support", name="Database support")
    duty = create_rotation(team, name="Database shift", users=[reader])
    duty.on_call_role = support.slug
    duty.save(only=[Rotation.on_call_role])
    help_team = create_team(group, name="Database response")
    helper = create_user(group=group, group_role="viewer", email=None)
    add_user_to_team(help_team, helper, role="responder")
    create_rotation(help_team, users=[helper])
    set_coordinator(group, OnCallRole.get(team=help_team, slug="primary").id)
    helper_token, _ = create_access_token(helper)
    service = create_service(team, name="Workspace service")
    incident = Incident.create(team=team, title="Workspace browser regression",
                               coordinator=resolve_coordinator(group.id, None))
    alert_group = create_impact_alert_group(team=team, service=service)
    declaration_group = create_impact_alert_group(team=team, service=service, summary="Capacity exhausted")
    related_group = create_impact_alert_group(team=team, service=service, summary="Requests timing out")
    IncidentAlertGroupLink.create(incident=incident, alert_group=alert_group)
    IncidentEvent.create(
        incident=incident, user=admin, event_type="incident_reopened_by_alert_group",
        created_at=datetime(2026, 10, 25, 1, 30),
        data={"from": "resolved", "to": "investigating", "alert_group_id": alert_group.id},
    )
    token, _ = create_access_token(admin)
    merge_source = Incident.create(team=team, title="Merge browser source")
    merge_target = Incident.create(team=team, title="Merge browser target")
    for item in (merge_source, merge_target):
        primary = create_impact_alert_group(team=team, service=service, summary=item.title + " primary")
        IncidentAlertGroupLink.create(incident=item, alert_group=primary, relation_type="primary")
    reader_token, _ = create_access_token(reader)
    server = make_server("127.0.0.1", 0, app, threaded=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    root = Path(__file__).resolve().parents[2]
    env = {**os.environ, "INCIDENT_WORKSPACE_FIXTURE": json.dumps({
        "baseUrl": f"http://127.0.0.1:{server.server_port}", "token": token,
        "readerToken": reader_token, "incidentId": incident.id, "userId": user.id, "readerId": reader.id,
        "helpTeamId": help_team.id, "helperToken": helper_token, "helperId": helper.id,
        "serviceId": service.id, "groupId": alert_group.id, "actorName": admin.display_name or admin.username,
        "declarationGroupId": declaration_group.id, "relatedGroupId": related_group.id,
        "mergeSource": merge_source.id, "mergeTarget": merge_target.id,
    })}
    try:
        result = subprocess.run(
            [shutil.which("node") or "node", str(root / "tests/ux/incident_workspace.browser.js")],
            cwd=root, env=env, capture_output=True, text=True, encoding="utf-8", timeout=180,
        )
        assert result.returncode == 0, result.stdout + result.stderr
    finally:
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()

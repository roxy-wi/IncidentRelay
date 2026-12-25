"""Exercise incident response from both entry points with real API writes."""

import json
import os
import shutil
import subprocess
import threading
from pathlib import Path

import pytest
from werkzeug.serving import make_server

from app.login import create_access_token
from app.modules.db import incidents_repo
from app.modules.db.models import AlertGroup, Incident, IncidentComment, IncidentResponder
from tests.alerts.test_alerts_involvement_filter import alert_group, linked_incident
from tests.factories import add_user_to_team, create_group, create_team, create_user


@pytest.mark.skipif(os.environ.get("INCIDENTRELAY_BROWSER_TESTS") != "1", reason="Enable browser tests")
def test_incident_response_in_browser(app, db, monkeypatch):
    """Check role-scoped response, conflicting writes and ambiguous delivery."""
    monkeypatch.setattr("app.services.incidents.stakeholders.notify_stakeholders", lambda *a, **k: None)
    incidents_repo.ensure_default_priorities()
    group = create_group()
    team = create_team(group, name="Checkout")
    responder = create_user("responder", group, group_role="viewer")
    recipient = create_user("recipient", group, group_role="viewer")
    add_user_to_team(team, responder, "responder")
    add_user_to_team(team, recipient, "responder")
    cases = []
    for name in ("Payments", "Orders"):
        primary = alert_group(team, name, assignee=recipient)
        primary.priority_slug = "p1"
        primary.save(only=[AlertGroup.priority_slug])
        incident = linked_incident(primary)
        symptom = alert_group(team, f"Slow {name}")
        cases.append({"id": incident.id, "primary": primary.id, "symptom": symptom.id, "name": name})
    IncidentResponder.create(
        incident=cases[0]["id"], target_type="user", target_user=responder,
        requested_by=recipient, message="Please investigate payments",
    )
    with make_server("127.0.0.1", 0, app, threaded=True) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            fixture = {
                "baseUrl": f"http://127.0.0.1:{server.server_port}",
                "token": create_access_token(responder)[0],
                "otherToken": create_access_token(recipient)[0],
                "user": responder.id, "team": team.id, "cases": cases,
            }
            result = subprocess.run(
                [shutil.which("node") or "node", "tests/ux/incident_response.browser.js"],
                cwd=Path(__file__).resolve().parents[2],
                env={**os.environ, "INCIDENT_RESPONSE_FIXTURE": json.dumps(fixture)},
                capture_output=True, text=True, encoding="utf-8", timeout=150,
            )
            assert result.returncode == 0, result.stdout + result.stderr
            for case in cases:
                incident = Incident.get_by_id(case["id"])
                assert incident.workflow_status == "investigating"
                assert incident.assignee_id == responder.id
                assert IncidentComment.select().where(IncidentComment.incident == incident).count() == 1
                assert AlertGroup.get_by_id(case["primary"]).assignee_id == recipient.id
                for field in ("primary", "symptom"):
                    assert AlertGroup.get_by_id(case[field]).status == "firing"
        finally:
            server.shutdown()
            thread.join(timeout=5)

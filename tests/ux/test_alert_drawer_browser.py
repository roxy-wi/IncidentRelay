"""Check the Alerts drawer and selection against a real, scoped inbox."""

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
from app.modules.db.models import AlertGroup
from tests.alerts.test_alerts_involvement_filter import alert_group, linked_incident
from tests.factories import add_user_to_team, create_group, create_team, create_user


@pytest.mark.skipif(os.environ.get("INCIDENTRELAY_BROWSER_TESTS") != "1", reason="Enable browser tests")
def test_alert_drawer_and_bulk_actions(app, db):
    """Distinguish owners, protect drafts and retry only explicitly selected groups."""
    incidents_repo.ensure_default_priorities()
    group = create_group()
    team = create_team(group, name="Checkout")
    responder = create_user("recipient", group, group_role="viewer")
    reader = create_user("reader", group, group_role="viewer")
    owner = create_user("coordinator", group)
    add_user_to_team(team, responder, "responder")
    add_user_to_team(team, reader, "viewer")
    add_user_to_team(team, owner, "manager")

    linked = alert_group(team, "Gateway" * 17, assignee=responder)
    incident = linked_incident(linked, assignee=owner)
    ids = [alert_group(team, f"Queue delay {i}").id for i in range(5)]
    with make_server("127.0.0.1", 0, app, threaded=True) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            fixture = {
                "baseUrl": f"http://127.0.0.1:{server.server_port}",
                "responder": create_access_token(responder)[0],
                "reader": create_access_token(reader)[0],
                "team": team.id,
                "linked": linked.id,
                "incident": incident.id,
                "ids": ids,
            }
            result = subprocess.run(
                [shutil.which("node") or "node", "tests/ux/alert_drawer.browser.js"],
                cwd=Path(__file__).resolve().parents[2],
                env={**os.environ, "ALERT_DRAWER_FIXTURE": json.dumps(fixture)},
                capture_output=True, text=True, encoding="utf-8", timeout=175,
            )
            assert result.returncode == 0, result.stdout + result.stderr
            assert [AlertGroup.get_by_id(pk).status for pk in ids[:3]] == ["acknowledged"] * 3
            assert AlertGroup.get_by_id(ids[3]).status == "firing"
            assert AlertGroup.get_by_id(ids[4]).merged_into_id == ids[3]
        finally:
            server.shutdown()
            thread.join(timeout=5)

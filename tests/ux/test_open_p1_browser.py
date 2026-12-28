"""Check scoped critical signals against real lists and browser requests."""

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
from app.modules.db.models import AlertGroup, IncidentPriority
from tests.alerts.test_alerts_involvement_filter import linked_incident
from tests.alerts.test_open_p1 import OPEN, signal
from tests.factories import add_user_to_team, create_group, create_team, create_user


def test_shell_reads_p1_catalog_without_creating_defaults(client, admin_user):
    headers = {"Authorization": f"Bearer {create_access_token(admin_user)[0]}"}
    incidents_repo.ensure_default_priorities()
    p1 = IncidentPriority.get(IncidentPriority.slug == "p1")
    p1.enabled = False
    p1.save()
    assert b'class="open-p1" data-enabled="false"' in client.get("/alerts", headers=headers).data
    p1.delete_instance()
    assert b'class="open-p1" data-enabled="false"' in client.get("/", headers=headers).data
    assert not incidents_repo.is_priority_enabled("p1")


@pytest.mark.skipif(os.environ.get("INCIDENTRELAY_BROWSER_TESTS") != "1", reason="Enable browser tests")
def test_open_p1_browser(app, db):
    incidents_repo.ensure_default_priorities()
    IncidentPriority.create(slug="p0", name="Emergency", level=0)
    group = create_group()
    reader = create_user(group=group, group_role="viewer")
    first = create_team(group, name="Payments")
    second = create_team(group, name="Platform")
    for team in first, second:
        add_user_to_team(team, reader, "responder")
    signal(create_team(group, name="Hidden"))
    for i in range(103):
        signal(first, status=OPEN[i % 3])
    for status in OPEN:
        signal(second, status=status)
    alert = signal(first, priority="p3")
    urgent = signal(first, priority="p0")
    incident = linked_incident(alert)
    with make_server("127.0.0.1", 0, app, threaded=True) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            fixture = {
                "baseUrl": f"http://127.0.0.1:{server.server_port}",
                "token": create_access_token(reader)[0],
                "team": first.id,
                "other": second.id,
                "id": alert.id,
                "urgent": urgent.id,
                "incident": incident.id,
            }
            result = subprocess.run(
                [shutil.which("node") or "node", "tests/ux/open_p1.browser.js"],
                cwd=Path(__file__).resolve().parents[2],
                env={**os.environ, "OPEN_P1_FIXTURE": json.dumps(fixture)},
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=150,
            )
            assert result.returncode == 0, result.stdout + result.stderr
            assert AlertGroup.get_by_id(alert.id).status == "firing"
        finally:
            server.shutdown()
            thread.join(timeout=5)

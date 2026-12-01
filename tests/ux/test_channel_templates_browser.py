"""Exercise template management and channel assignment through the real UI."""

import json
import os
import shutil
import subprocess
import threading
from pathlib import Path

import pytest
from werkzeug.serving import make_server

from app.login import create_access_token
from app.modules.db.models import NotificationChannel, NotificationTemplate
from tests.factories import create_group, create_team, create_user


@pytest.mark.skipif(os.environ.get("INCIDENTRELAY_BROWSER_TESTS") != "1", reason="Enable browser tests")
def test_channel_template_editor(app, db):
    tenant = create_group()
    team = create_team(tenant, name="Operations")
    other_team = create_team(tenant, name="Billing")
    NotificationTemplate.create(team=other_team, name="Billing webhook", kind="json", subject="", body={})
    actor = create_user(group=tenant, is_admin=True)
    server = make_server("127.0.0.1", 0, app, threaded=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        fixture = {
            "baseUrl": f"http://127.0.0.1:{server.server_port}",
            "token": create_access_token(actor)[0],
            "teamId": str(team.id),
        }
        result = subprocess.run(
            [shutil.which("node") or "node", "tests/ux/channel_templates.browser.js"],
            env={**os.environ, "CHANNEL_TEMPLATE_FIXTURE": json.dumps(fixture)},
            cwd=Path(__file__).resolve().parents[2],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=120,
        )
        assert result.returncode == 0, result.stderr
        assert NotificationChannel.get(name="Operations mail").template.name == "Incident summary"
    finally:
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()

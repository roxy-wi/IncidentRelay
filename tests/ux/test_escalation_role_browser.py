"""Exercise the on-call role selector in the policy editor."""

import json
import os
import shutil
import subprocess
import threading
from pathlib import Path

import pytest
from werkzeug.serving import make_server

from app.login import create_access_token
from app.modules.db.models import OnCallRole
from tests.factories import create_escalation_policy, create_group, create_rotation, create_team, create_user


@pytest.mark.skipif(os.environ.get("INCIDENTRELAY_BROWSER_TESTS") != "1", reason="Enable browser tests")
def test_select_on_call_role_in_escalation_rule(app, db):
    group = create_group()
    team = create_team(group)
    create_rotation(team)
    policy = create_escalation_policy(team)
    role = OnCallRole.create(team=team, slug="storage", name="Storage")
    OnCallRole.create(team=create_team(group), slug="other", name="Other team")
    actor = create_user(group=group, is_admin=True)
    server = make_server("127.0.0.1", 0, app, threaded=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        fixture = {
            "baseUrl": f"http://127.0.0.1:{server.server_port}",
            "token": create_access_token(actor)[0],
            "teamId": team.id, "policyName": policy.name, "roleId": role.id,
        }
        result = subprocess.run(
            [shutil.which("node") or "node", "tests/ux/escalation_role.browser.js"],
            cwd=Path(__file__).resolve().parents[2],
            env={**os.environ, "ESCALATION_ROLE_FIXTURE": json.dumps(fixture)},
            capture_output=True, text=True, encoding="utf-8", timeout=90,
        )
        assert result.returncode == 0, result.stderr
    finally:
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()

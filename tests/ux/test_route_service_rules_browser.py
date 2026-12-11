"""Verify service match rule editing through the routes page."""

import json
import os
import shutil
import subprocess
import threading
from pathlib import Path

import pytest
from werkzeug.serving import make_server

from app.login import create_access_token
from tests.factories import create_group, create_route, create_service, create_team, create_user


@pytest.mark.skipif(os.environ.get("INCIDENTRELAY_BROWSER_TESTS") != "1", reason="Enable browser tests")
def test_route_service_rule_match_all_checkbox(app, db):
    group = create_group()
    team = create_team(group)
    route = create_route(team)
    service = create_service(team)
    actor = create_user(group=group, is_admin=True)
    server = make_server("127.0.0.1", 0, app, threaded=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        fixture = {
            "baseUrl": f"http://127.0.0.1:{server.server_port}",
            "token": create_access_token(actor)[0],
            "teamId": team.id, "routeName": route.name, "serviceId": service.id,
        }
        result = subprocess.run(
            [shutil.which("node") or "node", "tests/ux/route_service_rules.browser.js"],
            cwd=Path(__file__).resolve().parents[2],
            env={**os.environ, "ROUTE_RULE_FIXTURE": json.dumps(fixture)},
            capture_output=True, text=True, encoding="utf-8", timeout=90,
        )
        assert result.returncode == 0, result.stderr
    finally:
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()

"""Exercise queue invalidation using authorized snapshots from the real API."""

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
from app.modules.db.models import UserGroup
from tests.alerts.test_open_p1 import OPEN, signal
from tests.factories import add_user_to_team, create_group, create_team, create_user


@pytest.mark.skipif(os.environ.get("INCIDENTRELAY_BROWSER_TESTS") != "1", reason="Enable browser tests")
def test_alert_invalidation(app, db, client, tmp_path):
    """Compare two real pages across a burst, then edit the selection from another client."""
    incidents_repo.ensure_default_priorities()
    group = create_group()
    responder = create_user(group=group, group_role="viewer")
    second_group = create_group()
    UserGroup.create(user=responder, group=second_group, role="viewer", active=True)
    foreign_team = create_team(second_group, name="Operations")
    add_user_to_team(foreign_team, responder, "responder")
    foreign = signal(foreign_team)
    team = create_team(group, name="Checkout")
    other = create_team(group, name="Support")
    for item in (team, other):
        add_user_to_team(item, responder, "responder")
    signal(other)

    def create_signal(level):
        return signal(team, priority=f"p{level}", priority_order=level).id

    ids = [create_signal(level) for level in (1, 3, 2, 2, 2, 2)]
    token = create_access_token(responder)[0]
    headers = {"Authorization": f"Bearer {token}"}

    def snapshot(**params):
        response = client.get(
            "/api/alert-groups", headers=headers, query_string={"team_id": team.id, **params}
        )
        assert response.status_code == 200
        return response.get_json()

    # Only the initial pair is replayed. Keep the fixture out of the environment
    # because serialized inbox responses can exceed Windows process limits.
    initial = tmp_path / "before-burst.json"
    initial.write_text(json.dumps({
        "list": snapshot(sort="priority", order="asc", page=1, page_size=25),
        "p1": snapshot(priority="p1", status=OPEN),
    }), encoding="utf-8")
    with db.atomic():
        arrivals = [create_signal(1 if i < 3 else 2) for i in range(100)]
    promotion = client.put(
        f"/api/alert-groups/{ids[1]}/priority", headers=headers, json={"priority": "p1"}
    )
    assert promotion.status_code == 200
    with make_server("127.0.0.1", 0, app, threaded=True) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            fixture = {
                "baseUrl": f"http://127.0.0.1:{server.server_port}",
                "token": token,
                "team": team.id,
                "other": other.id,
                "secondGroup": second_group.id,
                "foreign": foreign.id,
                "ids": ids,
                "arrivals": arrivals,
                "initial": str(initial),
            }
            result = subprocess.run(
                [shutil.which("node") or "node", "tests/ux/alert_invalidation.browser.js"],
                cwd=Path(__file__).resolve().parents[2],
                env={**os.environ, "ALERT_INVALIDATION_FIXTURE": json.dumps(fixture)},
                capture_output=True, text=True, encoding="utf-8", timeout=150,
            )
            assert result.returncode == 0, result.stdout + result.stderr
        finally:
            server.shutdown()
            thread.join(timeout=5)

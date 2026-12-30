"""Run label search against real alert groups in Chromium."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.alerts.test_alert_search import add_alert, make_group
from tests.factories import add_user_to_team, create_group, create_service, create_team, create_user
from tests.ux.test_dashboard_filters_browser import run_dashboard_browser


def test_label_completion_context():
    """Check caret parsing without requiring a browser or database."""
    result = subprocess.run(
        [shutil.which("node") or "node", "--test", "tests/ux/alert_label_completion.test.js"],
        cwd=Path(__file__).resolve().parents[2],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.skipif(os.environ.get("INCIDENTRELAY_BROWSER_TESTS") != "1", reason="Enable browser tests")
@pytest.mark.parametrize("style", ["classic", "console", "journal"])
@pytest.mark.parametrize("scenario", ["search", "actions", "matrix"])
def test_label_search_browser(app, db, style, scenario):
    group = create_group()
    team = create_team(group)
    viewer = scenario == "actions"
    user = create_user(group=group, group_role="viewer" if viewer else "user_admin")
    add_user_to_team(team, user, "viewer" if viewer else "responder")
    user.interface_style = style
    user.save(only=[type(user).interface_style])
    service = create_service(team)
    other = create_service(team)
    cpu = make_group(team, service=service, common_labels={
        "priority": 2, "alertname": "HighCPU", "invalid key": "<img src=x>", "nested": {"a": 1},
    })
    memory = make_group(team)
    split = make_group(team)
    quoted = ' rack "A" \\ (1) '
    add_alert(cpu, labels={
        "quoted": quoted, "empty": "", "long": "x" * 220,
        "alertname": "HighCPU", "priority": 2, "alertgroup": "NET_GOBGPD_GROUP", "note": "А+Б &#",
    })
    add_alert(memory, labels={"alertname": "HighMemory"})
    add_alert(split, labels={"alertgroup": "NET_GOBGPD_GROUP"})
    add_alert(split, labels={"priority": 2})
    run_dashboard_browser(app, user, f"alert_label_{scenario}.browser.js", {
        "quoted": quoted, "services": [service.id, other.id],
        "style": style, "team": team.id, "cpu": cpu.id, "memory": memory.id, "split": split.id,
    })

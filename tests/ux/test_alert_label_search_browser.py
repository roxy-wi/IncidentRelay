"""Run label search against real alert groups in Chromium."""

import os

import pytest

from tests.alerts.test_alert_search import add_alert, make_group
from tests.factories import add_user_to_team, create_group, create_team, create_user
from tests.ux.test_dashboard_filters_browser import run_dashboard_browser


@pytest.mark.skipif(os.environ.get("INCIDENTRELAY_BROWSER_TESTS") != "1", reason="Enable browser tests")
@pytest.mark.parametrize("style", ["classic", "console", "journal"])
def test_label_search_browser(app, db, style):
    group = create_group()
    team = create_team(group)
    user = create_user(group=group, group_role="user_admin")
    add_user_to_team(team, user, "responder")
    user.interface_style = style
    user.save(only=[type(user).interface_style])
    cpu = make_group(team)
    memory = make_group(team)
    split = make_group(team)
    add_alert(cpu, labels={
        "alertname": "HighCPU", "priority": 2, "alertgroup": "NET_GOBGPD_GROUP", "note": "А+Б &#",
    })
    add_alert(memory, labels={"alertname": "HighMemory"})
    add_alert(split, labels={"alertgroup": "NET_GOBGPD_GROUP"})
    add_alert(split, labels={"priority": 2})
    run_dashboard_browser(app, user, "alert_label_search.browser.js", {
        "style": style, "team": team.id, "cpu": cpu.id, "memory": memory.id, "split": split.id,
    })

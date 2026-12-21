"""Shared status-color conventions across notification providers."""

from types import SimpleNamespace

import pytest

from app.notifiers.max import templates as max_templates
from app.notifiers.telegram import templates as telegram_templates


@pytest.mark.parametrize("provider", ["max", "telegram"])
@pytest.mark.parametrize("status,event", [
    ("acknowledged", "notification"),
    ("firing", "acknowledged"),
    ("resolved", "resolved"),
])
def test_acknowledged_is_orange_and_resolved_stays_green(monkeypatch, provider, status, event):
    module = max_templates if provider == "max" else telegram_templates
    monkeypatch.setattr(module, "get_active_shelve", lambda alert: None)
    monkeypatch.setattr(module, "format_correlation_plain", lambda alert: [])
    alert = SimpleNamespace(
        id=123, title="DiskFull", message="Details", severity="critical", status=status,
        source="test", team=None, service=None, service_id=None, assignee=None,
        priority=None, priority_slug=None, priority_order=None, labels={},
    )
    formatter = module.format_max_alert_message if provider == "max" else module.format_telegram_alert_message
    text = formatter(alert, event)
    if status == "resolved":
        assert text.startswith("🟢 <b>RESOLVED")
        assert "🟢 <b>Alert has been resolved.</b>" in text
    else:
        assert text.startswith("🟠 <b>ACKNOWLEDGED")
        assert "🟠 <b>Alert has been acknowledged.</b>" in text


@pytest.mark.parametrize("status,event", [
    ("acknowledged", "notification"), ("firing", "acknowledged"), ("resolved", "resolved"),
])
def test_slack_and_mattermost_acknowledged_colors(monkeypatch, status, event):
    from app.notifiers.mattermost.notifier import MattermostNotifier
    from app.notifiers.slack import notifier as slack

    monkeypatch.setattr(slack, "is_alert_group_shelved", lambda alert: False)
    alert = SimpleNamespace(
        title="DiskFull", status=status, severity="critical",
        priority=None, priority_slug=None, priority_order=None,
    )
    title = slack.SlackNotifier()._title_for_alert(alert, event)
    color = MattermostNotifier()._color_for_alert(alert, event)
    if status == "resolved":
        assert title.startswith("✅ RESOLVED:")
        assert color == "#2e7d32"
    else:
        assert title.startswith("🟠 ACKNOWLEDGED:")
        assert color == "#f0ad4e"

from datetime import datetime
from html.parser import HTMLParser
import re
from types import SimpleNamespace

import pytest

from app.notifiers.max import templates


class CardParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=False)
        self.stack = []

    def handle_starttag(self, tag, attrs):
        assert tag in {"b", "a", "blockquote"}
        assert not self.stack  # No undocumented nested markup.
        if tag == "a":
            assert dict(attrs)["href"].startswith(("https://", "http://"))
        self.stack.append(tag)

    def handle_endtag(self, tag):
        assert self.stack.pop() == tag

    def handle_entityref(self, name):
        assert name in {"amp", "lt", "gt", "quot"}

    def handle_charref(self, name):
        assert name == "x27"


@pytest.fixture
def alert(monkeypatch):
    monkeypatch.setattr(templates, "get_active_shelve", lambda alert: None)
    monkeypatch.setattr(templates, "format_correlation_plain", lambda alert: [])
    monkeypatch.setattr(templates, "get_alert_service_links", lambda alert: [])
    monkeypatch.setattr(templates, "get_alert_service_runbooks", lambda alert: [])
    return SimpleNamespace(
        id=123, title="DiskFull", message="/var is 95% full", severity="critical",
        status="firing", source="alertmanager", priority=None, priority_slug="p1",
        priority_order=1, labels={"event_link": "https://monitoring.example/events/123"},
        team=SimpleNamespace(slug="infra"), service=None, service_id=None, assignee=None,
    )


def assert_card(text):
    assert len(text) <= 4000
    parser = CardParser()
    parser.feed(text)
    parser.close()
    assert not parser.stack
    # The generated text must not contain partially truncated HTML entities.
    assert "&" not in re.sub(r"&(?:amp|lt|gt|quot|#x27);", "", text)


def test_card_matches_telegram_layout(alert):
    text = templates.format_max_alert_message(alert)
    assert "🚨 <b>CRITICAL · [P1] DiskFull</b>" in text
    assert "Priority: P1 Critical" in text
    assert "Team: infra" in text
    assert "<blockquote>/var is 95% full</blockquote>" in text
    assert '<a href="https://monitoring.example/events/123">Open source event</a>' in text
    assert_card(text)


@pytest.mark.parametrize("event,label", [
    ("notification", "CRITICAL"), ("acknowledged", "ACKNOWLEDGED"),
    ("resolved", "RESOLVED"), ("shelved", "SHELVED"),
    ("unshelved", "UNSHELVED"), ("shelve_expired", "UNSHELVED"),
    ("reminder", "REMINDER"), ("escalation", "ESCALATION"),
])
def test_lifecycle_cards(alert, event, label):
    actor = SimpleNamespace(display_name="<Admin & ops>")
    text = templates.format_max_alert_message(alert, event, actor)
    assert f"<b>{label} · " in text
    if event in {"acknowledged", "resolved"}:
        assert "&lt;Admin &amp; ops&gt;" in text
    assert_card(text)


def test_saved_actor_and_shelve_details(alert, monkeypatch):
    alert.status = "resolved"
    alert.resolved_by = SimpleNamespace(username="alice")
    alert.resolved_at = datetime(2026, 11, 25, 10, 30)
    text = templates.format_max_alert_message(alert)
    assert "Resolved by:</b> alice" in text
    assert "25.11.2026 10:30:00 UTC" in text
    alert.status = "firing"
    monkeypatch.setattr(templates, "get_active_shelve", lambda alert: SimpleNamespace(
        ends_at=datetime(2026, 11, 25, 11, 30), reason="<maintenance>",
    ))
    text = templates.format_max_alert_message(alert)
    assert "<b>SHELVED" in text
    assert "&lt;maintenance&gt;" in text
    assert_card(text)


def test_links_runbooks_correlation_and_url_safety(alert, monkeypatch):
    monkeypatch.setattr(templates, "get_alert_service_links", lambda alert: [
        SimpleNamespace(label='Dashboard <ops>', url='https://example.com/?a=1&b="two"'),
        SimpleNamespace(label="Unsafe", url="javascript:alert(1)"),
        SimpleNamespace(label="Invalid", url="https://["),
    ])
    monkeypatch.setattr(templates, "get_alert_service_runbooks", lambda alert: [
        SimpleNamespace(title="Recovery", url="https://example.com/runbook"),
    ])
    monkeypatch.setattr(templates, "format_correlation_plain", lambda alert: [
        "Correlation:", "Role: possible_symptom", "- <root & cause>",
    ])
    text = templates.format_max_alert_message(alert)
    assert "<b>Links:</b>" in text
    assert "<b>Runbooks:</b>" in text
    assert "<b>Correlation:</b>" in text
    assert "Dashboard &lt;ops&gt;" in text
    assert 'href="https://example.com/?a=1&amp;b=&quot;two&quot;"' in text
    assert "javascript:" not in text
    assert "• &lt;root &amp; cause&gt;" in text
    assert_card(text)


@pytest.mark.parametrize("value", ["<>&" * 10000, "Я😀" * 10000, "", None],
                         ids=["escaped", "unicode", "empty", "null"])
def test_oversized_metadata_and_optional_context(alert, monkeypatch, value):
    for field in ("title", "message", "severity", "status", "source"):
        setattr(alert, field, value)
    alert.team.slug = value
    alert.assignee = SimpleNamespace(display_name=value)
    alert.service = SimpleNamespace(name=value, criticality=value, status=value)
    monkeypatch.setattr(templates, "get_alert_service_links", lambda alert: [
        SimpleNamespace(label=value, url="https://example.com/" + "a" * 1800)
        for _ in range(5)
    ])
    monkeypatch.setattr(templates, "format_correlation_plain", lambda alert: [
        "Correlation:", *(str(value) for _ in range(10)),
    ])
    text = templates.format_max_alert_message(alert, "resolved", alert.assignee)
    assert_card(text)
    assert "<b>Message:</b>" in text


@pytest.mark.parametrize("limit", range(0, 30))
def test_encoded_clipping_preserves_entities(limit):
    text = templates._html("<>&" * 50, limit)
    assert len(text) <= limit
    assert_card(text)


def test_optional_links_are_omitted_whole_when_over_budget(alert, monkeypatch):
    alert.title = "x" * 400
    alert.team.slug = "t" * 120
    alert.message = "x" * 10000
    url = "https://example.com/" + "a" * 2000
    monkeypatch.setattr(templates, "get_alert_service_links", lambda alert: [
        SimpleNamespace(label="Too long for remaining space", url=url),
        SimpleNamespace(label="Short", url="https://example.com/short"),
    ])
    text = templates.format_max_alert_message(alert)
    assert url not in text
    assert 'href="https://example.com/short"' in text
    assert text.endswith("\n…")
    assert_card(text)

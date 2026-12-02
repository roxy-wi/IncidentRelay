"""Optional alert context must not break Telegram delivery.

A dashboard value can be a name, a relative path or a scheme without a host;
only an absolute HTTP(S) URL becomes a link. Long label values and long bodies
full of escaped characters are budgeted before the HTML is assembled, so the
message never exceeds the limit, never splits a tag or an entity, and keeps
the title, state and ACK link.
"""

import re
from html.parser import HTMLParser

import pytest

from app.modules.db.models import AlertGroup
from app.notifiers.telegram.templates import (
    MAX_TELEGRAM_MESSAGE_LENGTH,
    format_telegram_alert_message,
)
from app.settings import Config
from tests.factories import (
    create_group,
    create_route,
    create_team,
    create_user,
)


_ENTITY_RE = re.compile(r"&(?!(?:lt|gt|amp|quot|#x27|#39);)")


class _TagBalance(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=False)
        self.stack = []
        self.errors = []

    def handle_starttag(self, tag, attrs):
        self.stack.append(tag)

    def handle_endtag(self, tag):
        if not self.stack or self.stack[-1] != tag:
            self.errors.append(tag)
        else:
            self.stack.pop()


def _assert_valid_telegram_html(text):
    assert len(text) <= MAX_TELEGRAM_MESSAGE_LENGTH
    assert not _ENTITY_RE.search(text), "incomplete or raw entity"
    parser = _TagBalance()
    parser.feed(text)
    parser.close()
    assert parser.errors == []
    assert parser.stack == []


def _alert(name, **fields):
    group = create_group()
    team = create_team(group)
    assignee = create_user(group=group, is_admin=True)
    route = create_route(team)
    values = {
        "message": "test",
        "severity": "info",
        "status": "firing",
        **fields,
    }
    return AlertGroup.create(
        team=team,
        route=route,
        assignee=assignee,
        source="pytest",
        group_key_hash=f"hash-{name[:40]}",
        group_key=f"key-{name[:40]}",
        title=name,
        **values,
    )


@pytest.fixture
def ack_url(monkeypatch):
    monkeypatch.setattr(Config, "PUBLIC_BASE_URL", "https://relay.example.com")


@pytest.mark.parametrize(
    "labels, href",
    [
        ({"dashboard": "https://grafana.example.com/d/abc123"}, "https://grafana.example.com/d/abc123"),
        ({"dashboard_url": "http://localhost:3000/d/xyz"}, "http://localhost:3000/d/xyz"),
    ],
)
def test_absolute_dashboard_url_is_linked(db, labels, href):
    text = format_telegram_alert_message(_alert("DashboardLink", common_labels=labels))

    assert f'href="{href}"' in text
    assert "📊" in text


@pytest.mark.parametrize(
    "value",
    ["My Dashboard", "/d/abc123", "https://", "https:///d/abc123", "javascript:alert(1)"],
)
def test_dashboard_without_an_absolute_http_url_is_omitted(db, value):
    text = format_telegram_alert_message(
        _alert("DashboardOmitted", common_labels={"dashboard": value})
    )

    assert "📊" not in text
    assert "DashboardOmitted" in text
    assert "Message:" in text
    _assert_valid_telegram_html(text)


@pytest.mark.parametrize("label", ["environment", "namespace", "cluster"])
def test_long_rendered_label_is_bounded(db, label):
    text = format_telegram_alert_message(
        _alert("LongLabel", common_labels={label: "A" * 5000})
    )

    assert "LongLabel" in text
    assert "Message:" in text
    assert "A" * 100 in text
    _assert_valid_telegram_html(text)


def test_label_with_escapes_keeps_whole_entities(db):
    text = format_telegram_alert_message(
        _alert("LongEscapes", common_labels={"cluster": "<tag>&" * 800})
    )

    assert "&lt;tag&gt;&amp;" in text
    _assert_valid_telegram_html(text)


def test_near_limit_body_with_escapes_keeps_footer(db, ack_url):
    alert = _alert(
        "NearLimit",
        message="<b>&" * 2000,
        severity="critical",
        common_labels={"cluster": "<c>&" * 400, "namespace": "ns&<>" * 300},
    )

    text = format_telegram_alert_message(alert)

    _assert_valid_telegram_html(text)
    assert "NearLimit" in text
    assert "Status: firing" in text
    assert f'href="https://relay.example.com/api/alert-groups/{alert.id}/acknowledge"' in text
    assert text.rstrip().endswith("ACK URL</a>")
    assert "<blockquote>&lt;b&gt;&amp;" in text
    assert "…</blockquote>" in text


def test_core_fields_survive_oversized_body_title_and_labels(db, ack_url):
    alert = _alert(
        "CoreFields" + "&" * 5000,
        message="x&" * MAX_TELEGRAM_MESSAGE_LENGTH,
        severity="critical",
        common_labels={"environment": "Y" * MAX_TELEGRAM_MESSAGE_LENGTH},
    )

    text = format_telegram_alert_message(alert)

    _assert_valid_telegram_html(text)
    assert "CoreFields" in text
    assert "Status:" in text
    assert "Priority:" in text
    assert "ACK URL</a>" in text

"""Labeled ``[label](url)`` links in message templates are formed from template source only."""

from types import SimpleNamespace

import pytest

from app.notifiers.plugins import DiscordNotifier
from app.notifiers.slack.notifier import SlackNotifier
from app.notifiers.telegram.templates import format_channel_message
from app.services.notifications.templates import (
    Link,
    RenderedMessage,
    html_message,
    markdown_message,
    render_definition,
    slack_message,
    split_links,
    validate_definition,
)

from tests.factories import create_group, create_team

RUNBOOK = "https://example.org/run?a=1&b=2"


def context(**annotations):
    return {
        "annotations": {"runbook_url": RUNBOOK, **annotations},
        "labels": {"panel_url": "https://example.org/panel", "name": "db"},
    }


def render(body, subject="", **annotations):
    return render_definition("message", subject, body, context(**annotations))


def test_split_links_finds_source_links_with_expressions():
    parts = split_links("A [Runbook]({{ annotations.runbook_url | default('') }}) B [x](https://a.example/p) C")
    assert parts == [
        "A ",
        ("Runbook", "{{ annotations.runbook_url | default('') }}"),
        " B ",
        ("x", "https://a.example/p"),
        " C",
    ]


def test_brackets_inside_expressions_do_not_break_parsing():
    parts = split_links("[{{ labels.name | replace(']', ')') }}]({{ annotations.runbook_url | replace(')', ']') }})")
    assert len(parts) == 1 and isinstance(parts[0], tuple)


@pytest.mark.parametrize(
    "text",
    ["[x](y)", "[x](javascript:alert(1))", "[x]( https://a.example)", "[[x]](https://a.example", "[x] (https://a.example)"],
)
def test_text_without_a_valid_link_shape_stays_literal(text):
    assert split_links(text) == [text]


def test_rendered_message_has_label_and_url_segments_and_plain_projection():
    message = render("Go [Runbook]({{ annotations.runbook_url }}) now")
    assert message.segments == ("Go ", Link("Runbook", RUNBOOK), " now")
    assert message.body == f"Go Runbook: {RUNBOOK} now"
    assert message.text == message.body


def test_label_and_url_both_accept_expressions():
    message = render("[{{ labels.name }} panel]({{ labels.panel_url }})")
    assert message.segments == (Link("db panel", "https://example.org/panel"),)


@pytest.mark.parametrize("url", ["", "javascript:alert(1)", "data:text/html,x", "https://a.example/x y", 'https://a.example/"'])
def test_invalid_rendered_url_keeps_only_the_label(url):
    message = render("[Runbook]({{ annotations.runbook_url }}) end", runbook_url=url)
    assert message.segments[0] == Link("Runbook", "")
    assert message.body == "Runbook end"
    assert "<a" not in html_message(message.body_segments) and "](" not in markdown_message(message.body_segments)


def test_data_can_never_create_a_link():
    evil = "[x](https://evil.example) <https://evil.example|x>"
    message = render("Note {{ annotations.note }}", note=evil)
    assert message.segments == (f"Note {evil}",)
    assert "<https://evil.example|x>" not in slack_message(message.segments)
    assert "|x&gt;" in slack_message(message.segments)
    assert "\\[x\\]\\(" in markdown_message(message.segments)
    assert ">x</a>" not in html_message(message.segments)


def test_data_in_label_and_url_is_escaped_in_every_format():
    message = render(
        "[{{ annotations.note }}]({{ annotations.runbook_url }})",
        note='<b>"x"</b> | [y](https://evil.example)',
        runbook_url="https://example.org/a)(b|c",
    )
    assert message.segments[0].url == ""
    labeled = render("[{{ annotations.note }}]({{ annotations.runbook_url }})", note="a|b <i>")
    assert slack_message(labeled.segments) == f"<{RUNBOOK.replace('&', '&amp;')}|a\u2223b &lt;i&gt;>"
    assert html_message(labeled.segments) == f'<a href="{RUNBOOK.replace("&", "&amp;")}">a|b &lt;i&gt;</a>'


def test_slack_telegram_and_markdown_forms():
    segments = render("See [Runbook]({{ annotations.runbook_url }}) · [Panel]({{ labels.panel_url }})").segments
    assert slack_message(segments) == "See <https://example.org/run?a=1&amp;b=2|Runbook> · <https://example.org/panel|Panel>"
    assert html_message(segments) == (
        'See <a href="https://example.org/run?a=1&amp;b=2">Runbook</a> · '
        '<a href="https://example.org/panel">Panel</a>'
    )
    assert markdown_message(segments) == f"See [Runbook]({RUNBOOK}) · [Panel](https://example.org/panel)"


def test_markdown_url_parentheses_are_percent_encoded():
    segments = (Link("Wiki", "https://example.org/a_(b)"),)
    assert markdown_message(segments) == "[Wiki](https://example.org/a_%28b%29)"


def test_bare_urls_in_plain_segments_are_still_autolinked():
    assert html_message(f"open {RUNBOOK}") == 'open <a href="https://example.org/run?a=1&amp;b=2">https://example.org/run?a=1&amp;b=2</a>'
    assert slack_message("open https://a.example/x") == "open <https://a.example/x>"
    assert markdown_message("open https://a.example/x") == "open <https://a.example/x>"


def test_plain_text_input_format_functions_still_accept_strings():
    assert html_message("<b>x</b>") == "&lt;b&gt;x&lt;/b&gt;"


def test_truncation_never_splits_a_link():
    segments = ("abcdef ", Link("Runbook", RUNBOOK), " tail")
    link = "<https://example.org/run?a=1&amp;b=2|Runbook>"
    full = slack_message(segments)
    assert full == f"abcdef {link} tail"
    for limit in range(len(full) + 1):
        cut = slack_message(segments, limit)
        assert len(cut) <= limit
        assert cut.count("<") == cut.count(">") <= 1
        assert "&amp" not in cut.replace("&amp;", "")


def test_truncation_keeps_escaped_entities_whole():
    cut = markdown_message(("a*b*c",), 4)
    assert cut == "a\\*b"
    assert slack_message("a&b", 3) == "a"


def test_subject_links_are_rejected_on_validation():
    with pytest.raises(ValueError, match="body only"):
        validate_definition("message", "[Run](https://a.example)", "body")
    validate_definition("message", "Title", "[Run]({{ annotations.runbook_url }})")


def test_empty_url_and_label_renders_nothing_visible():
    with pytest.raises(ValueError, match="empty"):
        render("[{{ annotations.n }}]({{ annotations.u }})", n="", u="")


def test_json_templates_ignore_link_syntax():
    body = {"text": "[x](https://a.example)"}
    assert render_definition("json", "", body, context()) == body


def test_slack_section_and_fallback(monkeypatch):
    message = render("Go [Runbook]({{ annotations.runbook_url }})", subject="Title")
    monkeypatch.setattr("app.notifiers.slack.notifier.channel_content", lambda *args: message)
    payload = SlackNotifier()._build_message_payload(None, None, "t", "notification", include_actions=False)
    assert payload["blocks"][0]["text"]["text"] == "Title\n\nGo <https://example.org/run?a=1&amp;b=2|Runbook>"
    assert payload["text"] == f"Title\n\nGo Runbook: {RUNBOOK}".replace("&", "&amp;")


def test_telegram_message_has_html_link(monkeypatch):
    message = render("Go [Runbook]({{ annotations.runbook_url }})")
    monkeypatch.setattr("app.notifiers.telegram.templates.channel_content", lambda *args: message)
    assert format_channel_message(None, None, "notification") == (
        'Go <a href="https://example.org/run?a=1&amp;b=2">Runbook</a>'
    )


def test_discord_content_uses_markdown_link(monkeypatch):
    message = render("Go [Runbook]({{ annotations.runbook_url }})")
    sent = {}

    def fake_request(method, url, json, timeout):
        sent.update(json)
        return SimpleNamespace(raise_for_status=lambda: None)

    monkeypatch.setattr("app.notifiers.plugins.channel_content", lambda *args: message)
    monkeypatch.setattr("app.notifiers.plugins.safe_request", fake_request)
    channel = SimpleNamespace(config={"webhook_url": "https://discord.example/hook"})
    DiscordNotifier().send(channel, None, "plain")
    assert sent["content"] == f"Go [Runbook]({RUNBOOK})"


def test_rendered_message_without_segments_behaves_as_before():
    message = RenderedMessage("Title", "Body")
    assert message.text == "Title\n\nBody" and message.text_segments == ("Title", "\n\n", "Body")


def test_preview_api_returns_plain_body_and_rejects_subject_links(client, admin_headers):
    team_id = create_team(create_group()).id
    draft = {"team_id": team_id, "subject": "Title", "body": "[Panel](https://example.org/p) {{ labels.instance }}"}
    response = client.post("/api/channels/templates/preview", headers=admin_headers, json=draft)
    assert response.status_code == 200, response.json
    assert response.json["result"] == {"subject": "Title", "body": "Panel: https://example.org/p db-01"}
    bad = client.post(
        "/api/channels/templates/preview", headers=admin_headers, json={**draft, "subject": "[x](https://a.example)"}
    )
    assert bad.status_code == 400 and "body only" in str(bad.json)


def test_label_newlines_are_collapsed():
    message = render("[{{ annotations.note }}]({{ annotations.runbook_url }})", note="line one\r\n\nline two")
    assert message.segments == (Link("line one line two", RUNBOOK),)
    assert "\n" not in slack_message(message.segments) + markdown_message(message.segments)


def test_multiline_expressions_are_masked_and_rendered():
    parts = split_links("[Runbook]({{\n annotations.runbook_url\n}})")
    assert parts == [("Runbook", "{{\n annotations.runbook_url\n}}")]
    body = "{{\n annotations.note | replace('x', '[Runbook](https://example.org)')\n}}"
    assert render(body, note="x").segments == ("[Runbook](https://example.org)",)


def test_link_that_does_not_fit_degrades_to_its_label_text():
    url = "https://example.org/" + "a" * 1970
    out = markdown_message((Link("Runbook", url),), 2000)
    assert out == "Runbook"
    assert markdown_message((Link("A" * 30, url),), 10) == "A" * 10


def test_empty_label_with_valid_url_shows_the_url_once():
    message = render("[{{ annotations.note }}]({{ annotations.runbook_url }})", note="")
    assert message.body == RUNBOOK


@pytest.mark.parametrize("formatter", [markdown_message, slack_message, html_message])
def test_cut_link_without_label_never_prints_a_url_prefix(formatter):
    message = render("[{{ annotations.n }}]({{ annotations.u }})", n="", u="https://example.org/" + "a" * 100)
    assert formatter(message.segments, 20) == ""


def test_html_limit_counts_visible_characters():
    urls = " ".join(f"https://example.org/p?a={i}&b=2" for i in range(60))
    cut = html_message(urls, 4096)
    assert cut.count("<a ") == 60 and len(cut) > 4096
    visible = " ".join(f"https://example.org/p?a={i}&b=2" for i in range(200))
    out = html_message(visible, 100)
    assert out.count("<a ") == out.count("</a>") and out.count("<a ") <= 3


def test_html_limit_counts_label_length_of_labeled_links():
    segments = (Link("Run", RUNBOOK), " ", Link("Run", RUNBOOK))
    assert html_message(segments, 7).count("<a ") == 2
    assert html_message(segments, 6).count("<a ") == 1

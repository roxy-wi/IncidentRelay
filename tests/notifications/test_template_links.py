"""Labeled ``[label](url)`` links in message templates are formed from template source only."""

from types import SimpleNamespace

import pytest

from app.notifiers.max.notifier import MaxNotifier
from app.notifiers.plugins import DiscordNotifier
from app.notifiers.slack.notifier import SlackNotifier
from app.notifiers.telegram.templates import format_channel_message
from app.services.notifications.templates import (
    Link,
    RenderedMessage,
    _valid_url,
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


@pytest.mark.parametrize(
    "url",
    [
        "",
        "javascript:alert(1)",
        "data:text/html,x",
        "https://a.example/x y",
        'https://a.example/"',
        "https:///docs",
        "http://:80/x",
        "https://host:99999/",
        "https://host:abc/",
        "https://[::1/x",
    ],
)
def test_invalid_rendered_url_keeps_only_the_label(url):
    message = render("[Runbook]({{ annotations.runbook_url }}) end", runbook_url=url)
    assert message.segments[0] == Link("Runbook", "")
    assert message.body == "Runbook end"
    assert "<a" not in html_message(message.body_segments) and "](" not in markdown_message(message.body_segments)


EVIL = "[x](https://example.org/doc)"


@pytest.mark.parametrize("evil", [EVIL, "see https://example.org/doc", "[x](https://evil.example) <https://evil.example|x>"])
def test_data_can_never_create_a_link(evil):
    message = render("Note {{ annotations.note }}", note=evil)
    assert message.segments == (f"Note {evil}",)
    assert message.body == f"Note {evil}"
    for out in (html_message(message.segments), slack_message(message.segments), markdown_message(message.segments)):
        unescaped = out.replace("\\<", "")
        assert "<a" not in unescaped and "<https" not in unescaped


def test_substituted_markdown_link_is_literal_in_every_format():
    message = render("{{ annotations.note }}", note=EVIL)
    assert message.body == EVIL
    assert html_message(message.segments) == EVIL
    assert slack_message(message.segments) == EVIL
    assert markdown_message(message.segments) == r"\[x\]\(https://example.org/doc\)"
    assert html_message(message.text_segments) == EVIL


def test_substituted_subject_is_not_autolinked():
    message = render("body", subject="{{ annotations.note }}", note="see https://example.org/doc")
    assert "<a" not in html_message(message.text_segments)


def test_value_that_is_exactly_one_url_is_still_linked():
    message = render("Open {{ annotations.runbook_url }}.", runbook_url=" https://example.org/doc ")
    assert html_message(message.segments) == 'Open  <a href="https://example.org/doc">https://example.org/doc</a> .'
    assert slack_message(message.segments) == "Open  <https://example.org/doc> ."
    assert markdown_message(message.segments) == "Open  <https://example.org/doc> ."


def test_url_in_template_source_absorbs_the_substituted_part_up_to_the_space():
    message = render("https://example.org/{{ annotations.n }}", n="1 [x](https://evil.example)")
    out = html_message(message.segments)
    assert out.startswith('<a href="https://example.org/1">') and out.count("<a ") == 1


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


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ("x" * 3975 + " [Runbook]({{ annotations.runbook_url }}) end", "x" * 3975 + " Runbook end"),
        ("https://example.org/" + "a" * 4000 + " next step", " next step"),
        ("https://example.org/" + "a" * 4000, "…"),
    ],
    ids=["labeled-link", "long-url-before-text", "long-url-only"],
)
def test_max_and_slack_fallback_keep_whole_links(monkeypatch, body, expected):
    message = render(body)
    monkeypatch.setattr("app.notifiers.max.notifier.channel_content", lambda *args: message)
    monkeypatch.setattr("app.notifiers.slack.notifier.channel_content", lambda *args: message)
    assert MaxNotifier()._text(None, None, "notification") == (expected, False)
    payload = SlackNotifier()._build_message_payload(None, None, "t", "notification", include_actions=False)
    assert payload["text"] == expected


def test_plain_text_limit_counts_escaped_slack_text_but_keeps_max_literal(monkeypatch):
    prefix = "x" * (4000 - len("Runbook: " + RUNBOOK))
    message = render(prefix + "[Runbook]({{ annotations.runbook_url }})")
    monkeypatch.setattr("app.notifiers.max.notifier.channel_content", lambda *args: message)
    monkeypatch.setattr("app.notifiers.slack.notifier.channel_content", lambda *args: message)
    assert MaxNotifier()._text(None, None, "notification") == (prefix + "Runbook: " + RUNBOOK, False)
    payload = SlackNotifier()._build_message_payload(None, None, "t", "notification", include_actions=False)
    assert payload["text"] == prefix + "Runbook"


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


LONG_URL = "https://example.org/" + "a" * 100
FORMATTERS = pytest.mark.parametrize("formatter", [markdown_message, slack_message, html_message])


@FORMATTERS
def test_link_or_url_that_does_not_fit_is_skipped_and_the_rest_is_kept(formatter):
    message = render("[{{ annotations.n }}]({{ annotations.u }}) rest of message", n="", u=LONG_URL)
    assert formatter(message.segments, 50) == " rest of message"
    assert formatter(f"{LONG_URL} rest of message", 50) == " rest of message"


@FORMATTERS
def test_nothing_fitting_falls_back_to_an_ellipsis_never_a_cut_url(formatter):
    assert formatter((Link(LONG_URL, LONG_URL),), 10) == "\u2026"
    assert formatter(LONG_URL, 10) == "\u2026"
    assert "https://" not in formatter(f"see {LONG_URL}", 3)


@FORMATTERS
def test_whitespace_only_output_uses_the_fallback(formatter):
    assert formatter("  " + LONG_URL, 20) == "\u2026"


@FORMATTERS
def test_skipped_url_keeps_its_closing_parenthesis(formatter):
    assert formatter(f"({LONG_URL}) rest", 30).replace("\\", "") == "() rest"


def test_empty_label_link_that_fits_is_formatted_as_an_autolink():
    url = "https://example.org/" + "a" * 20
    link = (Link(url, url),)
    assert slack_message(link, 45) == f"<{url}>"
    assert markdown_message(link, 45) == f"<{url}>"
    assert html_message(link, 45) == f'<a href="{url}">{url}</a>'


@pytest.mark.parametrize(
    "url",
    [
        "https://.",
        "https://)",
        "https://a)@x",
        "https://a)@everyone",
        "https://..",
        "https://.example.org/docs",
        "https://wiki..example.org/docs",
        "https://example.org../docs",
        "https://[::1/x",
        "https://example.org:/x",
        "https://example.org/\x01x",
        "https://[fe80::1%25eth0]/x",
        "https://[fe80::1%eth0]/x",
    ],
)
def test_urls_with_malformed_hosts_are_invalid(url):
    assert not _valid_url(url)


@pytest.mark.parametrize(
    "url",
    [
        "https://a.example/x",
        "https://example.org./docs",
        "https://[::1]:8080/x",
        "https://u:p@host.example/x",
        "http://127.0.0.1",
        "https://пример.рф/x",
        "https://my_host.internal/x",
    ],
)
def test_urls_with_plain_hosts_are_valid(url):
    assert _valid_url(url)


@pytest.mark.parametrize("url", ["https://пример.рф/x", "https://my_host.internal/x"])
def test_bare_urls_with_idn_or_underscore_hosts_are_still_autolinked(url):
    assert slack_message(f"see {url}") == f"see <{url}>"


@pytest.mark.parametrize("text", ["See https:///docs", "See https://.", "See https://)", "See https://a)@everyone"])
def test_bare_invalid_urls_in_source_are_not_linked(text):
    assert "<a" not in html_message(text)
    assert "<http" not in slack_message(text)
    assert "<http" not in markdown_message(text)


@pytest.mark.parametrize(
    ("url", "encoded"),
    [
        ("https://a)@everyone", "https://a%29@everyone"),
        ("https://u[1]@host/x", "https://u%5B1%5D@host/x"),
        ("https://u@[::1]/p[1]", "https://u@[::1]/p%5B1%5D"),
        ("https://host/a)b", "https://host/a%29b"),
    ],
)
def test_markdown_link_url_cannot_close_the_link_early(url, encoded):
    assert markdown_message((Link("Runbook", url),)) == f"[Runbook]({encoded})"


@FORMATTERS
def test_text_after_cut_plain_text_is_dropped(formatter):
    assert formatter(("abcdef", Link("Run", RUNBOOK), "tail"), 4) == "abcd"


@pytest.mark.parametrize(
    ("text", "url"),
    [
        ("see https://example.org/doc.", "https://example.org/doc"),
        ("see https://example.org/doc, ok", "https://example.org/doc"),
        ("(see https://example.org/doc)", "https://example.org/doc"),
        ("see https://example.org/doc?!", "https://example.org/doc"),
        ("see https://example.org/wiki/API_(v2).", "https://example.org/wiki/API_(v2)"),
        ("see https://[::1]:8080/x]", "https://[::1]:8080/x"),
        ("see https://[::1]:8080", "https://[::1]:8080"),
    ],
)
def test_autolink_excludes_trailing_punctuation_and_unmatched_brackets(text, url):
    assert slack_message(text) == text.replace(url, f"<{url}>")
    assert html_message(text).count(f'<a href="{url}">') == 1


@FORMATTERS
def test_balanced_parentheses_in_a_template_link(formatter):
    url = "https://example.org/wiki/API_(v2)"
    message = render(f"[Runbook]({url}) end")
    assert message.segments == (Link("Runbook", url), " end")
    expected = {
        slack_message: f"<{url}|Runbook> end",
        html_message: f'<a href="{url}">Runbook</a> end',
        markdown_message: "[Runbook](https://example.org/wiki/API_%28v2%29) end",
    }
    assert formatter(message.segments) == expected[formatter]


def test_unbalanced_parentheses_are_not_a_link():
    text = "[Runbook](https://example.org/wiki/API_(v2) end"
    assert split_links(text) == [text]


@pytest.mark.parametrize("url", ["https://[::1]:8080/x", "https://example.org:8443/a", "http://127.0.0.1/x"])
def test_valid_hosts_and_ports_are_accepted(url):
    assert render(f"[Doc]({url})").segments == (Link("Doc", url),)


def test_markdown_ipv6_host_keeps_brackets_and_encodes_only_the_rest():
    segments = (Link("v6", "https://[::1]:8080/a[1]?q=(2)#f[3]"), Link("v6", "https://[::1]/x"))
    assert markdown_message(segments) == "[v6](https://[::1]:8080/a%5B1%5D?q=%282%29#f%5B3%5D)[v6](https://[::1]/x)"
    assert slack_message(segments[1:]) == "<https://[::1]/x|v6>"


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


@FORMATTERS
def test_control_characters_in_data_never_end_an_autolink_early(formatter):
    url = "https://example.org/\x01[Click](https://evil.example)"
    out = formatter(render("{{ annotations.u }}", u=url).text_segments)
    assert "<http" not in out.replace("\\<", "") and "<a" not in out


@pytest.mark.parametrize(
    ("body", "values", "expected"),
    [
        ("path{{ annotations.u }}", {"u": "ttps://evil.example/phish"}, "pathttps://evil.example/phish"),
        ("see h{{ annotations.u }}", {"u": "ttps://evil.example"}, "see https://evil.example"),
        (
            "{{ annotations.a }}{{ annotations.b }}",
            {"a": "https://safe.example", "b": ".evil.com/steal"},
            '<a href="https://safe.example">https://safe.example</a>.evil.com/steal',
        ),
        (
            "{{ annotations.u }}/more",
            {"u": "https://safe.example"},
            '<a href="https://safe.example">https://safe.example</a>/more',
        ),
    ],
)
def test_data_cannot_complete_or_extend_a_link(body, values, expected):
    assert html_message(render(body, **values).segments) == expected


def test_text_is_never_cut_inside_a_url():
    url = "https://example.org/" + "a" * 2116
    assert markdown_message(render("Runbook: {{ annotations.u }}", u=url).segments, 2000) == "Runbook: "
    assert slack_message((Link("https://example.org/" + "a" * 100, ""),), 30) == "\u2026"
    message = render("note {{ annotations.n }}", n="see " + LONG_URL)
    assert slack_message(message.segments, 40) == "note see \u2026"


def test_long_bare_url_value_is_still_linked():
    message = render("{{ annotations.u }}", u="https://example.org/" + "a" * 3000)
    assert html_message(message.segments).count("<a ") == 1


def test_blank_looking_output_falls_back_to_visible_text():
    message = render("{{ annotations.p }}[R](https://example.org/x)", p=" " * 2000)
    assert markdown_message(message.segments, 2000) == "R: \u2026"
    assert slack_message("&https://example.org/" + "a" * 50, 4) == "\u2026"


@pytest.mark.parametrize("subject, body", [("\x00[Runbook](https://example.org)", "body"), ("", "\x00body")])
def test_nul_characters_are_rejected_in_templates(subject, body):
    with pytest.raises(ValueError, match="NUL"):
        validate_definition("message", subject, body)


def test_missing_subdomain_in_a_template_leaves_only_the_label():
    message = render("[Runbook](https://wiki.{{ annotations.env | default('') }}.example.org/docs)")
    assert message.body == "Runbook"
    assert html_message(message.segments) == "Runbook"


def test_markdown_link_with_an_invalid_url_shows_only_the_label():
    assert markdown_message((Link("x", "not-a-url"),)) == "x"

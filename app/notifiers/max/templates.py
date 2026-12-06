"""Telegram-style alert cards using MAX's HTML subset and raw 4000-character cap."""

from html import escape
from urllib.parse import urlsplit

from app.modules.notification_time import format_moment
from app.services.alerts.correlation import format_correlation_plain
from app.services.alerts.priority import alert_priority_label, format_alert_title_with_priority
from app.services.alerts.shelving import get_active_shelve
from app.services.links import build_source_event_url
from app.services.routing.service_context import (
    get_alert_service_links,
    get_alert_service_runbooks,
    link_display_label,
    runbook_display_label,
)

MAX_MESSAGE_LENGTH = 4000
MAX_ALERT_MESSAGE_LENGTH = 1600


def _raw(value, default="-"):
    return default if value is None else str(value).strip() or default


def _html(value, limit=120):
    """Escape data and fit the encoded text without splitting an HTML entity."""
    if limit <= 0:
        return ""
    raw = _raw(value)
    escaped = escape(raw[:limit], quote=False)
    if len(raw) <= limit and len(escaped) <= limit:
        return escaped
    parts = []
    length = 0
    for char in raw[:limit]:
        encoded = escape(char, quote=False)
        if length + len(encoded) > limit - 1:
            break
        parts.append(encoded)
        length += len(encoded)
    return "".join(parts) + "…"


def _person_name(user):
    return _html(getattr(user, "display_name", None) or getattr(user, "username", None))


def _date(value):
    return _html(format_moment(value) if hasattr(value, "strftime") else value, 60)


def _service_name(alert):
    service = getattr(alert, "service", None)
    if service:
        parts = [
            getattr(service, "name", None) or getattr(service, "slug", None)
            or f"Service #{getattr(service, 'id', '-')}",
            getattr(service, "criticality", None),
            getattr(service, "status", None),
        ]
        return _html(" / ".join(str(part) for part in parts if part), 200)
    service_id = getattr(alert, "service_id", None)
    return _html(f"Service #{service_id}" if service_id else "-", 200)


def _title(alert, event_type, shelf):
    title = _html(format_alert_title_with_priority(alert), 400)
    status = getattr(alert, "status", None)
    if event_type == "resolved" or status == "resolved":
        prefix = "🟢 RESOLVED"
    elif event_type == "shelved" or shelf:
        prefix = "🔕 SHELVED"
    elif event_type in {"unshelved", "shelve_expired"}:
        prefix = "🔔 UNSHELVED"
    elif event_type == "acknowledged" or status == "acknowledged":
        prefix = "🟠 ACKNOWLEDGED"
    elif event_type == "reminder":
        prefix = "🔔 REMINDER"
    elif event_type == "escalation":
        prefix = "⏫ ESCALATION"
    else:
        severity = _raw(getattr(alert, "severity", None), "").lower()
        icon = "🔔"
        if severity in {"critical", "crit", "high", "error"}:
            icon = "🚨"
        elif severity in {"warning", "warn", "medium"}:
            icon = "⚠️"
        elif severity in {"low", "info", "information", "informational"}:
            icon = "ℹ️"
        prefix = f"{icon} {_html(severity.upper(), 40)}" if severity else icon
    # Keep tags unnested: MAX does not document arbitrary mixed nesting.
    icon, _, label = prefix.partition(" ")
    return f"{icon} <b>{label + ' · ' if label else ''}{title}</b>"


def _state_lines(alert, event_type, actor, shelf):
    status = getattr(alert, "status", None)
    actor = actor or getattr(alert, "_action_user", None)
    if event_type == "resolved" or status == "resolved":
        actor = actor or getattr(alert, "resolved_by", None)
        return [
            "🟢 <b>Alert has been resolved.</b>",
            f"👤 <b>Resolved by:</b> {_person_name(actor)}",
            f"🕒 <b>Resolved at:</b> {_date(getattr(alert, 'resolved_at', None))}",
        ]
    if event_type == "shelved" or shelf:
        lines = [
            "🔕 <b>Alert is temporarily shelved.</b>",
            f"🕒 <b>Until:</b> {_date(getattr(shelf, 'ends_at', None))}",
        ]
        if shelf and getattr(shelf, "reason", None):
            lines.append(f"📝 <b>Reason:</b> {_html(shelf.reason, 200)}")
        return lines
    if event_type in {"unshelved", "shelve_expired"}:
        return ["🔔 <b>Alert is no longer shelved.</b>"]
    if event_type == "acknowledged" or status == "acknowledged":
        actor = actor or getattr(alert, "acknowledged_by", None)
        return [
            "🟠 <b>Alert has been acknowledged.</b>",
            f"👤 <b>Acknowledged by:</b> {_person_name(actor)}",
            f"🕒 <b>Acknowledged at:</b> {_date(getattr(alert, 'acknowledged_at', None))}",
        ]
    if event_type == "reminder":
        return [
            "🔔 <b>This alert is still firing.</b>",
            f"🔁 <b>Reminder count:</b> {_html(getattr(alert, 'reminder_count', 0), 40)}",
        ]
    if event_type == "escalation":
        return [
            "⏫ <b>Alert has been escalated.</b>",
            f"📈 <b>Escalation level:</b> {_html(getattr(alert, 'escalation_level', 0), 40)}",
        ]
    return []


def _link(label, value):
    """Never truncate URLs or permit arbitrary schemes from integration payloads."""
    label = _html(label, 160)
    url = _raw(value, "")
    if len(url) > 2048 or any(ord(char) < 32 or ord(char) == 127 for char in url):
        return label
    try:
        parsed = urlsplit(url)
    except ValueError:
        return label
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
        return label
    return f'<a href="{escape(url, quote=True)}">{label}</a>'


def format_max_alert_message(alert, event_type="notification", actor=None):
    """Build balanced MAX HTML; prioritize state/metadata/message over optional links."""
    shelf = get_active_shelve(alert)
    team = getattr(alert, "team", None)
    lines = [_title(alert, event_type, shelf), ""]
    state = _state_lines(alert, event_type, actor, shelf)
    if state:
        lines.extend([*state, ""])
    lines.extend([
        f"Team: {_html(getattr(team, 'slug', None) or getattr(team, 'name', None))}",
        f"Service: {_service_name(alert)}",
        f"Status: {_html(getattr(alert, 'status', None), 40)}",
        f"Severity: {_html(getattr(alert, 'severity', None), 40)}",
        f"Priority: {_html(alert_priority_label(alert), 80)}",
        f"Assignee: {_person_name(getattr(alert, 'assignee', None))}",
        f"Source: {_html(getattr(alert, 'source', None), 80)}",
        f"Alert ID: #{_html(getattr(alert, 'id', None), 40)}",
    ])
    header = "\n".join(lines)
    message_prefix = "\n\n<b>Message:</b>\n<blockquote>"
    message_suffix = "</blockquote>"
    # Reserve space for closing markup and an omission marker. The fixed
    # metadata fields above are individually bounded, even for escaped input.
    budget = MAX_MESSAGE_LENGTH - len(header) - len(message_prefix) - len(message_suffix) - 2
    message = _html(getattr(alert, "message", None), min(MAX_ALERT_MESSAGE_LENGTH, budget))
    text = header + message_prefix + message + message_suffix
    omitted = False

    def append_section(heading, items):
        nonlocal text, omitted
        started = False
        for item in items:
            prefix = ("\n\n" + heading + "\n" if heading else "\n\n") if not started else "\n"
            fragment = prefix + item
            if len(text) + len(fragment) <= MAX_MESSAGE_LENGTH - 2:
                text += fragment
                started = True
            else:
                omitted = True

    source_url = build_source_event_url(alert)
    if source_url:
        append_section("", ["🔗 " + _link("Open source event", source_url)])
    append_section("<b>Links:</b>", (
        "• " + _link(link_display_label(link), getattr(link, "url", None))
        for link in get_alert_service_links(alert)
    ))
    append_section("<b>Runbooks:</b>", (
        "• " + _link(runbook_display_label(runbook), getattr(runbook, "url", None))
        for runbook in get_alert_service_runbooks(alert)
    ))
    correlation = format_correlation_plain(alert)
    append_section("<b>Correlation:</b>", (
        "• " + _html(line[2:], 200) if line.startswith("- ") else _html(line, 200)
        for line in correlation[1:]
    ))
    return text + ("\n…" if omitted else "")

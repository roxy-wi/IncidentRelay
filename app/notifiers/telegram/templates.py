from datetime import datetime, timezone
from html import escape
from typing import Any

from app.notifiers.label_fields import alert_annotation, present_label_fields
from app.notifiers.telegram import timefmt
from app.services.notifications.templates import channel_content, html_message
from app.settings import Config
from app.services.routing.service_context import (
    get_alert_service_links,
    get_alert_service_runbooks,
    link_display_label,
    runbook_display_label,
)
from app.services.alerts.priority import (
    alert_priority_label,
    format_alert_title_with_priority,
)
from app.services.links import _normalize_external_url, build_source_event_url
from app.services.alerts.correlation import format_correlation_plain
from app.services.alerts.shelving import get_active_shelve

MAX_TELEGRAM_MESSAGE_LENGTH = 4096
MAX_ALERT_MESSAGE_LENGTH = 1600
MAX_FIELD_LENGTH = 300
TRUNCATION_MARKER = "…"


def format_channel_message(channel, alert, event_type):
    """Render a channel post using its configured template or the built-in format."""
    custom = channel_content(channel, alert, event_type)
    if custom is not None:
        return html_message(custom.text_segments, MAX_TELEGRAM_MESSAGE_LENGTH)
    return format_telegram_alert_message(alert, event_type)


def _service_context_lines(alert: Any) -> list[str]:
    """Return Telegram HTML lines with service links and runbooks."""
    lines = []

    links = get_alert_service_links(alert)
    if links:
        lines.append("")
        lines.append("<b>Links:</b>")
        for link in links:
            label = _html(link_display_label(link))
            url = _attr(getattr(link, "url", None), "")
            if url:
                lines.append(f'• <a href="{url}">{label}</a>')
            else:
                lines.append(f"• {label}")

    runbooks = get_alert_service_runbooks(alert)
    if runbooks:
        lines.append("")
        lines.append("<b>Runbooks:</b>")
        for runbook in runbooks:
            label = _html(runbook_display_label(runbook))
            url = _attr(getattr(runbook, "url", None), "")
            if url:
                lines.append(f'• <a href="{url}">{label}</a>')
            else:
                lines.append(f"• {label}")

    return lines


def _correlation_context_lines(alert: Any) -> list[str]:
    """Return Telegram HTML lines with saved correlation context."""
    lines = format_correlation_plain(alert)

    if not lines:
        return []

    result = ["", "<b>Correlation:</b>"]

    for line in lines[1:]:
        if line.endswith(":"):
            result.append(f"<b>{_html(line)}</b>")
        elif line.startswith("- "):
            result.append("• " + _html(line[2:]))
        else:
            result.append(_html(line))

    return result


def _raw(value: Any, default: str = "-") -> str:
    """Return a stripped string value."""

    if value is None:
        return default

    text = str(value).strip()

    return text or default


def _escape_within(text: str, limit: int) -> str:
    """Escape ``text`` so the escaped result is at most ``limit`` characters.

    Cuts between source characters, never inside an entity, and marks a cut
    with the truncation marker.
    """

    if limit <= 0:
        return ""

    escaped = escape(text, quote=False)

    if len(escaped) <= limit:
        return escaped

    pieces = []
    used = 0
    budget = limit - len(TRUNCATION_MARKER)

    for char in text:
        piece = escape(char, quote=False)

        if used + len(piece) > budget:
            break

        pieces.append(piece)
        used += len(piece)

    return "".join(pieces) + TRUNCATION_MARKER


def _html(value: Any, default: str = "-", limit: int = MAX_FIELD_LENGTH) -> str:
    """Return a Telegram-safe HTML value of bounded length."""

    return _escape_within(_raw(value, default), limit)


def _attr(value: Any, default: str = "-") -> str:
    """Return a Telegram-safe HTML attribute value."""

    return escape(_raw(value, default), quote=True)


def _person_name(user: Any) -> str:
    """Return a human-readable user name."""

    if not user:
        return "-"

    return _html(
        getattr(user, "display_name", None)
        or getattr(user, "username", None)
        or "-"
    )


def _team_name(alert: Any) -> str:
    """Return a human-readable team name."""

    team = getattr(alert, "team", None)

    if not team:
        return "-"

    return _html(
        getattr(team, "slug", None)
        or getattr(team, "name", None)
        or "-"
    )


def _service_name(alert: Any) -> str:
    """Return a human-readable affected service name."""
    service = getattr(alert, "service", None)

    if service:
        parts = [
            getattr(service, "name", None)
            or getattr(service, "slug", None)
            or f"Service #{getattr(service, 'id', '-')}",
        ]

        criticality = getattr(service, "criticality", None)
        status = getattr(service, "status", None)

        if criticality:
            parts.append(criticality)

        if status:
            parts.append(status)

        return _html(" / ".join(str(part) for part in parts if part))

    service_id = getattr(alert, "service_id", None)
    if service_id:
        return _html(f"Service #{service_id}")

    return "-"


def _action_user(alert: Any, event_type: str, actor: Any = None) -> Any:
    """Return the user who performed ACK or Resolve."""

    if actor:
        return actor

    transient_user = getattr(alert, "_action_user", None)
    if transient_user:
        return transient_user

    if event_type == "acknowledged" or getattr(alert, "status", None) == "acknowledged":
        return getattr(alert, "acknowledged_by", None)

    return None


def _format_dt(value: Any) -> str:
    """Format a datetime-like value in the configured Telegram zone."""

    return timefmt.format_moment(value)


def _started_line(alert: Any) -> list[str]:
    started = getattr(alert, "first_seen_at", None)

    if not started:
        return []

    return [f"🕒 <b>Started:</b> {_html(_format_dt(started))}"]


def _firing_for_line(alert: Any) -> list[str]:
    started = getattr(alert, "first_seen_at", None)

    if not started:
        return []

    try:
        if started.tzinfo is not None:
            started = started.astimezone(timezone.utc).replace(tzinfo=None)

        delta = datetime.now(timezone.utc).replace(tzinfo=None) - started
    except (AttributeError, TypeError):
        return []

    return [f"⏱ <b>Firing for:</b> {_html(timefmt.format_duration(delta))}"]


def _severity_icon(alert: Any) -> str:
    """Return an icon for alert severity."""

    severity = str(getattr(alert, "severity", "") or "").lower()

    if severity in {"critical", "crit", "fatal", "disaster", "emergency", "high", "error"}:
        return "🚨"

    if severity in {"warning", "warn", "medium"}:
        return "⚠️"

    if severity in {"low", "info", "information", "informational"}:
        return "ℹ️"

    return "🔔"


def _title(alert: Any, event_type: str) -> str:
    """Return a title line for Telegram."""

    title = _html(format_alert_title_with_priority(alert), "Alert")
    status = str(getattr(alert, "status", "") or "").lower()

    if event_type == "resolved" or status == "resolved":
        return f"🟢 <b>RESOLVED · {title}</b>"

    if event_type == "shelved" or get_active_shelve(alert):
        return f"🔕 <b>SHELVED · {title}</b>"

    if event_type == "acknowledged" or status == "acknowledged":
        return f"👀 <b>ACKNOWLEDGED · {title}</b>"

    if event_type == "reminder":
        return f"🔔 <b>REMINDER · {title}</b>"

    if event_type == "escalation":
        return f"⏫ <b>ESCALATION · {title}</b>"

    severity = _html(getattr(alert, "severity", None), "-").upper()

    if severity != "-":
        return f"{_severity_icon(alert)} <b>{severity} · {title}</b>"

    return f"{_severity_icon(alert)} <b>{title}</b>"


def _state_note(alert: Any, event_type: str, actor: Any = None) -> list[str]:
    """Return state-specific Telegram lines."""

    status = str(getattr(alert, "status", "") or "").lower()
    user = _action_user(alert, event_type, actor)

    if event_type == "resolved" or status == "resolved":
        return [
            "🟢 <b>Alert has been resolved.</b>",
            f"👤 <b>Resolved by:</b> {_person_name(user)}",
            *_started_line(alert),
            f"🕒 <b>Resolved at:</b> {_html(_format_dt(getattr(alert, 'resolved_at', None)))}",
        ]

    shelf = get_active_shelve(alert)
    if event_type == "shelved" or shelf:
        until = _format_dt(getattr(shelf, "ends_at", None)) if shelf else "-"
        reason = getattr(shelf, "reason", None) if shelf else None
        lines = [
            "🔕 <b>Alert is temporarily shelved.</b>",
            *_started_line(alert),
            f"🕒 <b>Until:</b> {_html(until)}",
        ]
        if reason:
            lines.append(f"📝 <b>Reason:</b> {_html(reason)}")
        return lines

    if event_type == "acknowledged" or status == "acknowledged":
        return [
            "👀 <b>Alert has been acknowledged.</b>",
            f"👤 <b>Acknowledged by:</b> {_person_name(user)}",
            *_started_line(alert),
            f"🕒 <b>Acknowledged at:</b> {_html(_format_dt(getattr(alert, 'acknowledged_at', None)))}",
        ]

    if event_type == "reminder":
        return [
            "🔔 <b>This alert is still firing.</b>",
            f"🔁 <b>Reminder count:</b> {_html(getattr(alert, 'reminder_count', 0))}",
            *_started_line(alert),
            *_firing_for_line(alert),
        ]

    if event_type == "escalation":
        return [
            "⏫ <b>Alert has been escalated.</b>",
            f"📈 <b>Escalation level:</b> {_html(getattr(alert, 'escalation_level', 0))}",
            *_started_line(alert),
        ]

    return _started_line(alert)


def _joined_length(lines: list[str]) -> int:
    """Length of ``lines`` joined by newlines, plus the newline before them."""

    return sum(len(line) + 1 for line in lines)


def _fit_blocks(blocks: list[list[str]], budget: int) -> tuple[list[str], int]:
    """Keep whole blocks that fit the budget; mark skipped ones once.

    Each block is a list of complete HTML lines, so dropping a block can never
    leave an open tag or a partial entity behind.
    """

    kept = []
    used = 0
    skipped = False
    marker_cost = len(TRUNCATION_MARKER) + 1

    for block in blocks:
        cost = _joined_length(block)

        if used + cost + marker_cost <= budget:
            kept.extend(block)
            used += cost
        else:
            skipped = True

    if skipped and used + marker_cost <= budget:
        kept.append(TRUNCATION_MARKER)
        used += marker_cost

    return kept, used


def _ack_url(alert: Any) -> str:
    """Return the ACK API URL."""

    base_url = str(Config.PUBLIC_BASE_URL or "").rstrip("/")
    alert_id = getattr(alert, "id", None)

    if not base_url or not alert_id:
        return ""

    return f"{base_url}/api/alert-groups/{alert_id}/acknowledge"


def format_telegram_alert_message(
    alert: Any,
    event_type: str = "notification",
    actor: Any = None,
) -> str:
    """Build a rich Telegram HTML message for an alert."""

    core_lines = [
        _title(alert, event_type),
        "",
    ]

    state_lines = _state_note(alert, event_type, actor)
    if state_lines:
        core_lines.extend(state_lines)
        core_lines.append("")

    core_lines.extend(
        [
            f"Team: {_team_name(alert)}",
            f"Service: {_service_name(alert)}",
            f"Status: {_html(getattr(alert, 'status', None))}",
            f"Severity: {_html(getattr(alert, 'severity', None))}",
            f"Priority: {_html(alert_priority_label(alert))}",
            f"Assignee: {_person_name(getattr(alert, 'assignee', None))}",
            f"Source: {_html(getattr(alert, 'source', None))}",
            f"Alert ID: #{_html(getattr(alert, 'id', None))}",
        ]
    )

    context_blocks = [
        [f"{title}: {_html(value)}"] for title, value in present_label_fields(alert)
    ]

    source_event_url = build_source_event_url(alert)

    if source_event_url:
        context_blocks.append(
            [f'🔗 <a href="{_attr(source_event_url)}">Open source event</a>']
        )

    dashboard_url = _normalize_external_url(
        alert_annotation(alert, "dashboard", "dashboard_url")
    )

    if dashboard_url:
        context_blocks.append([f'📊 <a href="{_attr(dashboard_url)}">Dashboard</a>'])

    service_lines = _service_context_lines(alert)

    if service_lines:
        context_blocks.append(service_lines)

    footer_lines = []

    if (
        getattr(alert, "status", None) == "firing"
        and not get_active_shelve(alert)
    ):
        ack_url = _ack_url(alert)
        if ack_url:
            footer_lines.extend(
                [
                    "",
                    f"🔗 <a href=\"{_attr(ack_url)}\">ACK URL</a>",
                ]
            )

    correlation_lines = _correlation_context_lines(alert)

    message_open = ["", "<b>Message:</b>"]
    blockquote_markup = len("<blockquote></blockquote>") + 1

    # The title, state, core fields, the message frame and the ACK link are
    # required; the body and then the optional context share what is left.
    required = (
        _joined_length(core_lines)
        + _joined_length(message_open)
        + blockquote_markup
        + _joined_length(footer_lines)
    )
    remaining = MAX_TELEGRAM_MESSAGE_LENGTH - required

    body = _escape_within(
        _raw(getattr(alert, "message", None)),
        max(min(MAX_ALERT_MESSAGE_LENGTH, remaining), 0),
    )
    remaining -= len(body)

    context_lines, used = _fit_blocks(context_blocks, remaining)
    remaining -= used

    correlation_kept, _ = _fit_blocks(
        [correlation_lines] if correlation_lines else [], remaining
    )

    return "\n".join(
        core_lines
        + context_lines
        + message_open
        + [f"<blockquote>{body}</blockquote>"]
        + footer_lines
        + correlation_kept
    )

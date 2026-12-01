"""Restricted, provider-independent message and structured payload rendering."""

import json
import logging
import re
from dataclasses import dataclass
from html import escape

from app.modules.redaction import is_sensitive_key, redact_secrets
from app.notifiers.types import template_channel_types
from app.services.notifications.template_context import notification_context, sample_context
from app.services.orchestration.limits import MAX_TEMPLATE_LENGTH, MAX_TEMPLATE_OUTPUT_LENGTH
from app.services.orchestration.templates import (
    expression_value,
    parse_expression,
    render_template,
    validate_template,
)


ROOTS = frozenset(
    {
        "event",
        "group",
        "alert",
        "labels",
        "annotations",
        "incident",
        "team",
        "route",
        "service",
        "assignee",
        "recipient",
    }
)
URL = re.compile(r"""https?://[^\s<>"'|\\]+""", re.I)
logger = logging.getLogger("oncall.notifications")


@dataclass(frozen=True)
class RenderedMessage:
    subject: str
    body: str

    @property
    def text(self):
        return "\n\n".join(part for part in (self.subject, self.body) if part)


def html_message(text):
    """Return provider-safe HTML with clickable HTTP(S) URLs."""
    return _format_links(text, escape, lambda url: f'<a href="{escape(url)}">{escape(url)}</a>')


def slack_message(text):
    """Slack requires angle-bracket links when automatic mentions are disabled."""

    def slack_escape(part):
        return escape(part, quote=False)

    return _format_links(text, slack_escape, lambda url: f"<{slack_escape(url)}>")


def markdown_message(text):
    """Keep monitoring data literal in chat Markdown, including broadcast mentions."""

    def literal(part):
        part = re.sub(r"([\\*\x60_~\[\]()#!>|<])", r"\\\1", part)
        return part.replace("@", "@\u200b")

    return _format_links(text, literal, lambda url: f"<{url}>")


def _format_links(text, literal, link):
    parts = []
    start = 0
    for match in URL.finditer(text):
        parts.append(literal(text[start : match.start()]))
        parts.append(link(match.group()))
        start = match.end()
    parts.append(literal(text[start:]))
    return "".join(parts)


def _json_node(value, path, context=None, depth=0):
    if depth > 12:
        raise ValueError("JSON template exceeds the nesting limit")
    if isinstance(value, dict):
        output = {}
        for key, item in value.items():
            if "{{" in key or "}}" in key:
                raise ValueError("JSON keys must be literal strings")
            if is_sensitive_key(key):
                raise ValueError("Keep credentials in the channel configuration")
            output[key] = _json_node(item, f"{path}.{key}", context, depth + 1)
        return output
    if isinstance(value, list):
        return [_json_node(item, f"{path}[{i}]", context, depth + 1) for i, item in enumerate(value)]
    if not isinstance(value, str):
        return value
    issues = validate_template(value, path=path, roots=ROOTS)
    if issues:
        raise ValueError(f"{issues[0].path}: {issues[0].message}")
    if context is None:
        return None
    try:
        if value.startswith("{{") and value.endswith("}}") and value.count("{{") == value.count("}}") == 1:
            return expression_value(parse_expression(value[2:-2], roots=ROOTS), context, roots=ROOTS)
        return render_template(value, context, roots=ROOTS).value
    except ValueError as exc:
        raise ValueError(f"{path}: {exc}") from exc


def validate_definition(kind, subject, body):
    """Check syntax, structural bounds and credential restrictions before storing a draft."""
    if "\r" in subject or "\n" in subject:
        raise ValueError("Subject must be one line")
    if kind not in {"message", "json"}:
        raise ValueError("Unknown template kind")
    if kind == "message" and (not isinstance(body, str) or not body.strip()):
        raise ValueError("Message body must be nonempty text")
    if kind == "json" and (subject or not isinstance(body, (dict, list))):
        raise ValueError("A JSON template needs an object or array and no subject")
    if isinstance(body, str):
        if len(body) + len(subject) > MAX_TEMPLATE_LENGTH:
            raise ValueError("Template exceeds the size limit")
    else:
        _check_json_size(body, MAX_TEMPLATE_LENGTH - len(subject))
    if redact_secrets(body) != body or redact_secrets(subject) != subject:
        raise ValueError("Keep credentials in the channel configuration")
    for name, value in (("subject", subject), ("body", body)):
        _json_node(value, name)


def _check_json_size(value, limit):
    """Stop serializing as soon as the budget is exhausted, including repeated structured references."""
    for chunk in json.JSONEncoder(ensure_ascii=False, allow_nan=False).iterencode(value):
        limit -= len(chunk)
        if limit < 0:
            raise ValueError("JSON template exceeds the size limit")


def render_definition(kind, subject, body, context):
    """Return a message with separate title/body or a typed JSON tree for a transport."""
    if kind == "json":
        result = _json_node(body, "body", context)
        _check_json_size(result, MAX_TEMPLATE_OUTPUT_LENGTH)
        return result
    title = render_template(subject, context, roots=ROOTS).value
    message = render_template(body, context, roots=ROOTS).value
    if "\r" in title or "\n" in title or len(title) > 255:
        raise ValueError("Rendered subject must be one line of at most 255 characters")
    if not message.strip():
        raise ValueError("Rendered body is empty")
    return RenderedMessage(title, message)


def channel_content(channel, group, event_type, *, recipient=None):
    """Render assigned content once a provider knows the effective recipient."""
    if not isinstance(getattr(channel, "template_id", None), int):
        return None
    template = channel.template
    if template.team_id != channel.team_id or (
        getattr(group, "id", None) and getattr(group, "team_id", None) != channel.team_id
    ):
        raise ValueError("Notification template is unavailable for this team")
    if channel.channel_type not in template_channel_types(template.kind):
        raise ValueError("This channel does not support the template's output kind")
    if event_type == "test" and not getattr(group, "id", None):
        context = sample_context(event_type)
        if recipient:
            context["recipient"] = recipient
    else:
        context = notification_context(group, event_type, recipient=recipient)
    try:
        return render_definition(template.kind, template.subject, template.body, context)
    except ValueError:
        if template.kind == "json":
            raise
        logger.warning("Using built-in notification after message template %s could not render", template.id)
        return None

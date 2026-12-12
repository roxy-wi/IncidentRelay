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
MAX_LINK_URL_LENGTH = 2000
logger = logging.getLogger("oncall.notifications")


@dataclass(frozen=True)
class Link:
    """A link written as ``[label](url)`` in the template source; ``url`` is empty when invalid."""

    label: str
    url: str

    @property
    def plain(self):
        return f"{self.label}: {self.url}" if self.url and self.label != self.url else self.label


@dataclass(frozen=True)
class RenderedMessage:
    subject: str
    body: str
    segments: tuple = ()

    @property
    def text(self):
        return "\n\n".join(part for part in (self.subject, self.body) if part)

    @property
    def body_segments(self):
        return self.segments or (self.body,)

    @property
    def text_segments(self):
        subject = (self.subject, "\n\n") if self.subject and self.body else (self.subject,)
        return subject + self.body_segments


def html_message(message, limit=None):
    """Return provider-safe HTML with clickable HTTP(S) URLs and labeled links.

    The limit counts visible characters, as Telegram does after parsing entities.
    """
    return _format_segments(
        message,
        escape,
        lambda url: f'<a href="{escape(url)}">{escape(url)}</a>',
        lambda link: f'<a href="{escape(link.url)}">{escape(link.label)}</a>',
        limit,
        visible=True,
    )


def slack_message(message, limit=None):
    """Slack requires angle-bracket links when automatic mentions are disabled."""

    def slack_escape(part):
        return escape(part, quote=False)

    return _format_segments(
        message,
        slack_escape,
        lambda url: f"<{slack_escape(url)}>",
        lambda link: f"<{slack_escape(link.url)}|{slack_escape(link.label).replace('|', chr(0x2223))}>",
        limit,
    )


def markdown_message(message, limit=None):
    """Keep monitoring data literal in chat Markdown, including broadcast mentions."""

    def literal(part):
        part = re.sub(r"([\\*\x60_~\[\]()#!>|<])", r"\\\1", part)
        return part.replace("@", "@\u200b")

    def labeled(link):
        url = link.url.replace("(", "%28").replace(")", "%29").replace("[", "%5B").replace("]", "%5D")
        return f"[{literal(link.label)}]({url})"

    return _format_segments(message, literal, lambda url: f"<{url}>", labeled, limit)


def _format_segments(message, literal, autolink, labeled, limit, visible=False):
    """Format text segments and links; a link is never cut, only dropped when it does not fit."""
    segments = (message,) if isinstance(message, str) else message
    output = []
    room = [limit]

    def add(piece, shown):
        size = shown if visible else len(piece)
        if room[0] is not None:
            if size > room[0]:
                return False
            room[0] -= size
        output.append(piece)
        return True

    def add_text(raw):
        if add(literal(raw), len(raw)):
            return True
        for char in raw:  # the literal text does not fit: keep the longest escaped prefix
            if not add(literal(char), 1):
                break
        return False

    for segment in segments:
        if isinstance(segment, Link) and segment.url:
            if add(labeled(segment), len(segment.label)):
                continue
            # never cut a link: show its label as text, but never print a cut url
            if segment.label == segment.url or not add_text(segment.label):
                break
            continue
        text = segment.label if isinstance(segment, Link) else segment
        start = 0
        for match in URL.finditer(text):
            if not add_text(text[start : match.start()]) or not add(autolink(match.group()), len(match.group())):
                return "".join(output)
            start = match.end()
        if not add_text(text[start:]):
            break
    return "".join(output)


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


_LINK = re.compile(r"\[([^\[\]\n]*)\]\(((?:\x00|https?://)[^()\s]*)\)", re.I)
_EXPRESSION = re.compile(r"{{.*?}}", re.DOTALL)


def split_links(source):
    """Split template source into plain text and ``(label, url)`` templates for ``[label](url)`` links.

    Only source text can form a link: ``{{ }}`` expressions are masked while scanning, and the url must start
    with an expression or ``http(s)://``. Rendered data is never scanned.
    """
    if "\x00" in source:
        return [source]
    masked = _EXPRESSION.sub(lambda match: "\x00" * len(match.group()), source)
    parts = []
    start = 0
    for match in _LINK.finditer(masked):
        parts.append(source[start : match.start()])
        parts.append((source[match.start(1) : match.end(1)], source[match.start(2) : match.end(2)]))
        start = match.end()
    parts.append(source[start:])
    return [part for part in parts if part]


def _render_link(label, url, context):
    url = render_template(url, context, roots=ROOTS).value.strip()
    label = re.sub(r"[\r\n]+", " ", render_template(label, context, roots=ROOTS).value).strip()
    if not URL.fullmatch(url) or len(url) > MAX_LINK_URL_LENGTH:
        url = ""
    return Link(label or url, url)


def validate_definition(kind, subject, body):
    """Check syntax, structural bounds and credential restrictions before storing a draft."""
    if "\r" in subject or "\n" in subject:
        raise ValueError("Subject must be one line")
    if kind not in {"message", "json"}:
        raise ValueError("Unknown template kind")
    if kind == "message" and (not isinstance(body, str) or not body.strip()):
        raise ValueError("Message body must be nonempty text")
    if any(isinstance(part, tuple) for part in split_links(subject)):
        raise ValueError("Links are supported in the message body only")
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
    segments = tuple(
        _render_link(*part, context) if isinstance(part, tuple) else render_template(part, context, roots=ROOTS).value
        for part in split_links(body)
    )
    message = "".join(part.plain if isinstance(part, Link) else part for part in segments)
    if "\r" in title or "\n" in title or len(title) > 255:
        raise ValueError("Rendered subject must be one line of at most 255 characters")
    if len(message) > MAX_TEMPLATE_OUTPUT_LENGTH:
        raise ValueError("Rendered body exceeds the output limit")
    if not message.strip():
        raise ValueError("Rendered body is empty")
    return RenderedMessage(title, message, segments)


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

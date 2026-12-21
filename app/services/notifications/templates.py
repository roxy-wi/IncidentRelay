"""Restricted, provider-independent message and structured payload rendering."""

import ipaddress
import json
import logging
import re
from dataclasses import dataclass
from html import escape
from urllib.parse import urlsplit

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
URL = re.compile(r"""(?<![A-Za-z0-9])https?://[^\s<>"'|\\\x00-\x1f\x7f]+""", re.I)
MAX_LINK_URL_LENGTH = 2000
_URL_TAIL = ".,;:!?"
_CLOSERS = {")": "(", "]": "[", "}": "{"}
logger = logging.getLogger("oncall.notifications")


@dataclass(frozen=True)
class Link:
    """A link written as ``[label](url)`` in the template source; ``url`` is empty when invalid."""

    label: str
    url: str

    @property
    def plain(self):
        return f"{self.label}: {self.url}" if self.url and self.label != self.url else self.label


class Text(str):
    """Rendered template text with ``(start, end)`` spans of substituted values.

    ``data`` spans hold arbitrary text and never start a link; ``urls`` spans hold a value that is exactly one URL.
    """

    data = ()
    urls = ()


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


def plain_message(message, limit=None, *, literal=str):
    """Fit plain text and complete URLs within the limit after provider escaping."""
    return _format_segments(message, literal, literal, lambda link: literal(link.plain), limit)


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
        # percent-encode brackets and parentheses, except the brackets of an IPv6 host literal
        def encode(text, chars):
            return re.sub(chars, lambda char: "%{:02X}".format(ord(char.group())), text)

        match = re.match(r"(https?://)([^/?#]*)(.*)", link.url, re.I | re.S)
        if not match:
            return literal(link.label)
        scheme, netloc, rest = match.groups()
        userinfo, at, hostport = netloc.rpartition("@")
        hostport = encode(hostport, r"[()]" if hostport.startswith("[") else r"[()\[\]]")
        url = scheme + encode(userinfo, r"[()\[\]]") + at + hostport + encode(rest, r"[()\[\]]")
        return f"[{literal(link.label)}]({url})"

    return _format_segments(message, literal, lambda url: f"<{url}>", labeled, limit)


def _trim_url(url):
    """Split trailing sentence punctuation and unmatched closing brackets off an autolinked URL."""
    end = len(url)
    while end:
        char = url[end - 1]
        if char in _URL_TAIL or (char in _CLOSERS and url[:end].count(_CLOSERS[char]) < url[:end].count(char)):
            end -= 1
        else:
            break
    return url[:end], url[end:]


def _format_segments(message, literal, autolink, labeled, limit, visible=False):
    """Format text segments and links.

    A link or URL that does not fit is skipped, never cut, and text is never cut inside a URL (it is cut
    before the URL and an ellipsis is added). Formatting stops only when plain text is cut; if nothing
    visible fits, the plain text with every URL replaced by an ellipsis is cut to the limit instead.
    """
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
        fit, left = 0, room[0]
        for char in raw:  # the longest escaped prefix that fits
            piece = literal(char)
            size = 1 if visible else len(piece)
            if size > left:
                break
            left -= size
            fit += 1
        inside_url = False
        for match in URL.finditer(raw):
            if match.start() < fit < match.end():
                fit, inside_url = match.start(), True
                break
        add(literal(raw[:fit]), fit)
        if inside_url:
            add("\u2026", 1)
        return False

    def add_plain(text):
        data, singles = getattr(text, "data", ()), getattr(text, "urls", ())
        start = 0
        for match in URL.finditer(text):
            begin, end = match.start(), match.end()
            scheme_end = begin + text[begin:].index("://") + 3
            if any(a <= begin < b for a, b in data):
                continue
            owner = next((span for span in singles if span[0] <= begin < span[1]), None)
            if owner:  # a single-URL value: the scheme must be inside it and the link ends with it
                if scheme_end > owner[1]:
                    continue
                end = min(end, owner[1])
            elif any(a < scheme_end and begin < b for a, b in data + singles):  # data completes the scheme
                continue
            url, tail = _trim_url(text[begin:end])
            if begin < start or not _valid_url(url):
                continue
            if not add_text(text[start:begin]):
                return False
            add(autolink(url), len(url))  # a URL that does not fit is skipped, never cut
            start = begin + len(url)
        return add_text(text[start:])

    for segment in segments:
        if isinstance(segment, Link):
            if segment.url and segment.label == segment.url:
                add(autolink(segment.url), len(segment.url))
                continue
            if segment.url and add(labeled(segment), len(segment.label)):
                continue
            if not add_text(segment.label):
                break
        elif not add_plain(segment):
            break
    if not "".join(output).strip() and limit is not None:
        output.clear()
        room[0] = limit
        plain = "".join(part.plain if isinstance(part, Link) else part for part in segments)
        plain = URL.sub("\u2026", plain).lstrip()  # a cut URL must never be left to client autolinking
        add_text(plain)
        if plain and not "".join(output).strip():
            output.clear()
            room[0] = limit
            add("\u2026", 1)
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


_LINK = re.compile(r"\[([^\[\]\n]*)\]\(((?:\x00|https?://)(?:[^()\s]|\([^()\s]*\))*)\)", re.I)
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
    if len(url) > MAX_LINK_URL_LENGTH or not _valid_url(url):
        url = ""
    return Link(label or url, url)


def _valid_url(url):
    """An http(s) URL with a plain host (domain or bracketed IPv6 without a zone id) and a valid port."""
    if not URL.fullmatch(url):
        return False
    try:
        parts = urlsplit(url)
        parts.port  # noqa: B018 - raises ValueError for a malformed port
    except ValueError:
        return False
    host = parts.hostname
    hostport = parts.netloc.rpartition("@")[2]
    if not host or "(" in parts.netloc or ")" in parts.netloc or hostport.endswith(":"):
        return False
    if hostport.startswith("["):
        try:
            ipaddress.IPv6Address(host)
        except ValueError:  # includes a zone id such as fe80::1%eth0
            return False
        return "%" not in host
    # A fully qualified name may end in one dot, but its labels must be nonempty.
    if host.startswith(".") or ".." in host:
        return False
    return bool(re.fullmatch(r"[\w.-]+", host)) and any(char.isalnum() for char in host)


def _render_text(template, context):
    """Render text, remembering which spans came from substituted values.

    A value that is exactly one URL stays linkable; any other substituted text is marked as data.
    """
    text = Text(render_template(template, context, roots=ROOTS).value)
    data, singles = [], []
    position = 0
    cursor = 0
    for match in _EXPRESSION.finditer(template):
        position += match.start() - cursor
        value = render_template(match.group(), context, roots=ROOTS).value
        if value:
            (singles if _valid_url(value.strip()) else data).append((position, position + len(value)))
        position += len(value)
        cursor = match.end()
    text.data, text.urls = tuple(data), tuple(singles)
    return text


def validate_definition(kind, subject, body):
    """Check syntax, structural bounds and credential restrictions before storing a draft."""
    if "\r" in subject or "\n" in subject:
        raise ValueError("Subject must be one line")
    if "\x00" in subject or (isinstance(body, str) and "\x00" in body):
        raise ValueError("Templates cannot contain NUL characters")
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
    title = _render_text(subject, context)
    segments = tuple(
        _render_link(*part, context) if isinstance(part, tuple) else _render_text(part, context)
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

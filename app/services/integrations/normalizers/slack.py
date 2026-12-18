import re
from collections.abc import Mapping

from app.services.integrations.normalizers.common import canonical_label_key, stable_labels
from app.services.urls import external_url


MESSAGE_LINK = re.compile(r"<(https?://[^|<>\s]+)(?:\|[^<>]*)?>|\]\((https?://[^\s)]+)\)")
COLOR_SEVERITY = {"danger": "critical", "warning": "warning", "good": "info"}
RICH_TEXT_CHILD_TYPES = {
    "rich_text": ("rich_text_section", "rich_text_list", "rich_text_quote", "rich_text_preformatted"),
    "rich_text_list": ("rich_text_section",),
}


def _objects(value):
    if isinstance(value, list):
        yield from (item for item in value if isinstance(item, Mapping))


def _text(value):
    return value.strip() if isinstance(value, str) else ""


def _block_text(value):
    if isinstance(value, Mapping):
        return _text(value.get("text"))
    return ""


def _rich_text_sections(block):
    child_types = RICH_TEXT_CHILD_TYPES.get(block.get("type"))
    if child_types:
        for element in _objects(block.get("elements")):
            if element.get("type") in child_types:
                yield from _rich_text_sections(element)
    else:
        yield block


def _rich_text_lines(block):
    for section in _rich_text_sections(block):
        fragments = []
        for element in _objects(section.get("elements")):
            text = element.get("text")
            if element.get("type") == "link":
                url = _text(element.get("url"))
                if url:
                    label = _text(text)
                    text = f"{label} ({url})" if label and label != url else url
            if isinstance(text, str):
                fragments.append(text)
        line = "".join(fragments)
        if line.strip():
            yield line


def _text_urls(text):
    if isinstance(text, str):
        for slack_url, markdown_url in MESSAGE_LINK.findall(text):
            yield slack_url.replace("&amp;", "&") or markdown_url


def _link_candidates(payload):
    """Prefer attachment title links, then buttons, then links in message text."""
    attachments = list(_objects(payload.get("attachments")))
    for attachment in attachments:
        title_link = attachment.get("title_link")
        if isinstance(title_link, str):
            yield from _text_urls(title_link)
            yield title_link

    rich_links = []
    texts = [section.get("activitySubtitle") for section in _objects(payload.get("sections"))]
    for container in [*attachments, payload]:
        for block in _objects(container.get("blocks")):
            if block.get("type") in ("rich_text", "rich_text_section"):
                for section in _rich_text_sections(block):
                    rich_links.extend(
                        element.get("url") for element in _objects(section.get("elements"))
                        if element.get("type") == "link"
                    )
            for element in _objects(block.get("elements")):
                if element.get("type") == "button":
                    yield element.get("url")
            texts.append(_block_text(block.get("text")))
            if block.get("type") == "section":
                accessory = block.get("accessory")
                if isinstance(accessory, Mapping) and accessory.get("type") == "button":
                    yield accessory.get("url")
                texts.extend(_block_text(field) for field in _objects(block.get("fields")))
            elif block.get("type") == "context":
                texts.extend(_block_text(element) for element in _objects(block.get("elements")))
        texts.append(container.get("text"))

    for text in texts:
        yield from _text_urls(text)
    yield from rich_links


def slack_source_event_url(payload):
    if isinstance(payload, Mapping):
        for candidate in _link_candidates(payload):
            if url := external_url(candidate):
                return url
    return ""


def is_slack_webhook(data):
    return (
        data.get("title") is None
        and not data.get("event_action")
        and any(key in data for key in ("text", "attachments", "blocks"))
    )


def slack_webhook_fields(data):
    """Extract generic alert defaults from a single Slack incoming message."""
    titles = []
    lines = []
    labels = {}
    defaults = {}
    blocks = list(_objects(data.get("blocks")))
    for attachment in _objects(data.get("attachments")):
        titles.append(_text(attachment.get("title")))
        lines.append(_text(attachment.get("pretext")))
        lines.append(_text(attachment.get("text")) or _text(attachment.get("fallback")))
        blocks.extend(_objects(attachment.get("blocks")))
        severity = COLOR_SEVERITY.get(_text(attachment.get("color")).lower())
        if severity:
            defaults.setdefault("severity", severity)
        for field in _objects(attachment.get("fields")):
            key = canonical_label_key(_text(field.get("title")))
            value = _text(field.get("value"))
            if key and value:
                labels.setdefault(key, value)

    for block in blocks:
        if block.get("type") in ("rich_text", "rich_text_section"):
            lines.extend(_rich_text_lines(block))
            continue
        text = _block_text(block.get("text"))
        if block.get("type") == "header":
            titles.append(text)
        lines.append(text)
        for key in ("fields", "elements"):
            lines.extend(_block_text(item) for item in _objects(block.get(key)))

    message = "\n".join(filter(None, lines)) or _text(data.get("text"))
    title = next(filter(None, titles), "") or _text(data.get("text")) or message
    title = title.lstrip()
    if title:
        defaults["title"] = title.splitlines()[0][:255]
    if message:
        defaults["message"] = message
    if labels:
        defaults["labels"] = stable_labels(labels)
    if link := slack_source_event_url(data):
        defaults["event_link"] = link
    return defaults

"""Delivery, edits and interactive keyboard construction for MAX."""

from app.notifiers.max.actions import build_max_action_data
from app.notifiers.max.client import MaxClient, bot_key
from app.services.alerts.shelving import is_alert_group_shelved
from app.services.links import build_alert_web_url


def build_alert_keyboard(channel, alert):
    rows = []
    if (channel.config or {}).get("actions_enabled", True) and alert.status in {"firing", "acknowledged"}:
        def button(action, text):
            return {"type": "callback", "text": text, "payload": build_max_action_data(action, alert.id, channel.id)}
        if is_alert_group_shelved(alert):
            rows.append([button("uns", "Unshelve"), button("resolve", "Resolve")])
        elif alert.status == "acknowledged":
            rows.append([button("s1h", "Shelve 1h"), button("resolve", "Resolve")])
        else:
            rows.append([button("ack", "Acknowledge"), button("resolve", "Resolve")])
            rows.append([button("s1h", "Shelve 1h")])
    url = build_alert_web_url(alert)
    if url and url.startswith(("https://", "http://")) and len(url) <= 2048:
        rows.append([{"type": "link", "text": "Open alert", "url": url}])
    return [{"type": "inline_keyboard", "payload": {"buttons": rows}}] if rows else []


def _result(chat_id, message_id, event_type, token, updated=False):
    return {
        "provider": "max", "external_channel_id": str(chat_id),
        "external_message_id": str(message_id),
        "provider_payload": {"chat_id": str(chat_id), "message_id": str(message_id),
                             "event_type": event_type, "updated": updated, "bot_key": bot_key(token)},
    }


def send_max_alert(channel, alert, text, event_type="notification", *, html=True):
    config = channel.config or {}
    chat_id = config.get("chat_id")
    if not chat_id:
        raise ValueError("MAX chat_id is missing")
    result = MaxClient(config.get("bot_token")).request(
        "POST", "/messages", params={"chat_id": chat_id, "disable_link_preview": "true"},
        body={"text": text, **({"format": "html"} if html else {}), "attachments": build_alert_keyboard(channel, alert)},
    )
    message = result.get("message") or {}
    mid = (message.get("body") or {}).get("mid")
    if not mid:
        raise RuntimeError("MAX send response contains no message ID")
    return _result(chat_id, mid, event_type, config.get("bot_token"))


def update_max_alert(channel, alert, text, delivery, event_type="resolved", *, html=True):
    if not same_destination(channel, delivery):
        raise ValueError("MAX delivery belongs to a different chat or bot")
    mid = delivery.external_message_id
    if not mid:
        raise ValueError("MAX message_id is missing")
    MaxClient((channel.config or {}).get("bot_token")).request(
        "PUT", "/messages", params={"message_id": mid},
        body={"text": text, **({"format": "html"} if html else {}), "attachments": build_alert_keyboard(channel, alert)},
    )
    return _result(delivery.external_channel_id, mid, event_type, channel.config.get("bot_token"), updated=True)


def same_destination(channel, delivery):
    config = channel.config or {}
    token = config.get("bot_token")
    return bool(delivery and token and delivery.external_message_id
                and str(config.get("chat_id")) == delivery.external_channel_id
                and (delivery.provider_payload or {}).get("bot_key") == bot_key(token))


def answer_max_callback(channel, callback_id, text, chat_id=None):
    return MaxClient(channel.config.get("bot_token")).request(
        "POST", "/answers", params={"callback_id": callback_id},
        body={"notification": text}, destination=chat_id,
    )

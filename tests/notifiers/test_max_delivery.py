"""Outbound cards stay bound to the chat and bot that created them."""

from types import SimpleNamespace

import pytest

from app.notifiers.max.bot import update_max_alert
from app.notifiers.max.client import bot_key
from app.notifiers.max.notifier import MaxNotifier
from app.services.notifications.templates import RenderedMessage


def test_max_update_requires_original_chat_and_bot(monkeypatch):
    notifier = MaxNotifier()
    channel = SimpleNamespace(config={"bot_token": "original", "chat_id": "-10"})
    delivery = SimpleNamespace(external_message_id="42", external_channel_id="-10",
                               provider_payload={"bot_key": bot_key("original")})
    assert notifier.can_update(channel, delivery)
    for change in ({"chat_id": "-11"}, {"bot_token": "rotated"}):
        altered = SimpleNamespace(config={**channel.config, **change})
        assert not notifier.can_update(altered, delivery)
        with pytest.raises(ValueError, match="different chat or bot"):
            update_max_alert(altered, None, "resolved", delivery)


def test_custom_max_template_is_sent_as_literal_text(monkeypatch):
    import app.notifiers.max.notifier as module

    monkeypatch.setattr(module, "channel_content", lambda *args: RenderedMessage("", "<b>team</b>"))
    monkeypatch.setattr(module, "send_max_alert", lambda ch, alert, text, event, *, html: (text, html))
    assert MaxNotifier().send(None, None, "") == ("<b>team</b>", False)

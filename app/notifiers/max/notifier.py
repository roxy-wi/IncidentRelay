from app.notifiers.base import BaseNotifier
from app.notifiers.max.bot import same_destination, send_max_alert, update_max_alert
from app.notifiers.max.templates import MAX_MESSAGE_LENGTH, format_max_alert_message
from app.services.notifications.templates import channel_content, plain_message


class MaxNotifier(BaseNotifier):
    name = "max"
    supports_update = True

    def can_update(self, channel, delivery=None):
        return same_destination(channel, delivery)

    def _text(self, channel, alert, event_type):
        custom = channel_content(channel, alert, event_type)
        if custom is not None:
            return plain_message(custom.text_segments, MAX_MESSAGE_LENGTH), False
        return format_max_alert_message(alert, event_type), True

    def send(self, channel, alert, text, event_type="notification"):
        body, html = self._text(channel, alert, event_type)
        return send_max_alert(channel, alert, body, event_type, html=html)

    def update(self, channel, alert, text, delivery, event_type="resolved"):
        body, html = self._text(channel, alert, event_type)
        return update_max_alert(channel, alert, body, delivery, event_type, html=html)

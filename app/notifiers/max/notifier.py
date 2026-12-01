from app.notifiers.base import BaseNotifier
from app.notifiers.max.bot import send_max_alert, update_max_alert
from app.notifiers.max.templates import format_max_alert_message


class MaxNotifier(BaseNotifier):
    name = "max"
    supports_update = True

    def send(self, channel, alert, text, event_type="notification"):
        return send_max_alert(channel, alert, format_max_alert_message(alert, event_type), event_type)

    def update(self, channel, alert, text, delivery, event_type="resolved"):
        return update_max_alert(channel, alert, format_max_alert_message(alert, event_type), delivery, event_type)

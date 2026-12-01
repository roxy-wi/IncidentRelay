from app.notifiers.base import BaseNotifier
from app.notifiers.telegram.bot import send_telegram_alert, update_telegram_alert
from app.notifiers.telegram.templates import format_telegram_alert_message
from app.services.notifications.templates import channel_content, html_message


class TelegramNotifier(BaseNotifier):
    """Send and update Telegram notifications."""

    name = "telegram"
    supports_update = True

    def send(self, channel, alert, text, event_type="notification"):
        """Send a formatted Telegram alert message."""
        telegram_text = self._message(channel, alert, event_type)
        return send_telegram_alert(channel, alert, telegram_text, event_type)

    def update(self, channel, alert, text, delivery, event_type="resolved"):
        """Update a formatted Telegram alert message."""
        telegram_text = self._message(channel, alert, event_type)
        return update_telegram_alert(
            channel,
            alert,
            telegram_text,
            delivery,
            event_type,
        )

    @staticmethod
    def _message(channel, alert, event_type):
        custom = channel_content(channel, alert, event_type)
        if custom is not None:
            return html_message(custom.text[:4096])
        return format_telegram_alert_message(alert, event_type)

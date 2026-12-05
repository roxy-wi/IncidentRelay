"""Telegram profile contact validation."""


def telegram_chat_id(user):
    """Return the private chat id (the numeric Telegram user id), or None."""

    if not user:
        return None

    telegram_id = str(getattr(user, "telegram_user_id", "") or "").strip()

    if not telegram_id.isascii() or not telegram_id.isdigit() or int(telegram_id) <= 0:
        return None

    return telegram_id

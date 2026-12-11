"""Display notification times in the recipient or installation timezone."""

from datetime import timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.settings import Config


def display_zone(user=None):
    """Return the configured display zone, or UTC when the name is unknown."""

    name = (getattr(user, "timezone", None) or Config.DEFAULT_TIMEZONE or "UTC").strip()

    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        return timezone.utc


def format_moment(value, user=None):
    """Return a local timestamp. UTC keeps seconds and the UTC suffix."""

    if not value:
        return "-"

    try:
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)

        local = value.astimezone(display_zone(user))
    except (AttributeError, ValueError, OverflowError):
        return str(value)

    if getattr(local.tzinfo, "key", "UTC") == "UTC":
        return local.strftime("%d.%m.%Y %H:%M:%S UTC")

    return local.strftime("%d.%m.%Y %H:%M %Z")

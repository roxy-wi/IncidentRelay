"""Formatting for Telegram alert cards."""

from app.modules.notification_time import format_moment as format_moment


def format_duration(delta):
    """Return a short duration: less than a minute, 45m, 3h 05m, 2d 3h."""

    seconds = max(int(delta.total_seconds()), 0)

    if seconds < 60:
        return "less than a minute"

    if seconds < 3600:
        return f"{seconds // 60}m"

    if seconds < 86400:
        return f"{seconds // 3600}h {seconds % 3600 // 60:02d}m"

    return f"{seconds // 86400}d {seconds % 86400 // 3600}h"

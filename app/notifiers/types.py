"""Notification channel type constants.

Keep channel type names in one place so API schemas, OpenAPI docs,
views and notifier registry cannot drift apart.
"""

from typing import Literal, get_args


PersonalMessenger = Literal["telegram", "mattermost", "slack", "max"]
PERSONAL_MESSENGERS = get_args(PersonalMessenger)

TELEGRAM_CHANNEL = "telegram"
MAX_CHANNEL = "max"
SLACK_CHANNEL = "slack"
LARK_CHANNEL = "lark"
MATTERMOST_CHANNEL = "mattermost"
WEBHOOK_CHANNEL = "webhook"
DISCORD_CHANNEL = "discord"
TEAMS_CHANNEL = "teams"
EMAIL_CHANNEL = "email"

CHANNEL_TYPE_VALUES = (
    TELEGRAM_CHANNEL,
    MAX_CHANNEL,
    SLACK_CHANNEL,
    LARK_CHANNEL,
    MATTERMOST_CHANNEL,
    WEBHOOK_CHANNEL,
    DISCORD_CHANNEL,
    TEAMS_CHANNEL,
    EMAIL_CHANNEL,
)

CHANNEL_TYPE_PATTERN = (
    r"^(telegram|max|slack|lark|mattermost|webhook|discord|teams|email)$"
)

WEBHOOK_STYLE_CHANNELS = frozenset(
    (WEBHOOK_CHANNEL, DISCORD_CHANNEL, TEAMS_CHANNEL)
)


def template_channel_types(kind):
    """Return transports that can consume the template's rendered output."""
    if kind == "message":
        return CHANNEL_TYPE_VALUES
    if kind == "json":
        return (WEBHOOK_CHANNEL,)
    return ()

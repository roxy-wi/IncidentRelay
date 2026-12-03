"""Helpers for safely exposing and updating channel configuration secrets."""

from copy import deepcopy


CHANNEL_SECRET_PLACEHOLDER = "__INCIDENTRELAY_SECRET__"


class MattermostTokenRequired(ValueError):
    """A stored bot token cannot be transferred to another API base URL."""


_CHANNEL_SECRET_KEYS = {
    "telegram": {"bot_token"},
    "max": {"bot_token"},
    "slack": {"bot_token", "app_token", "signing_secret", "webhook_url"},
    "lark": {"webhook_url", "signing_secret"},
    "mattermost": {"bot_token", "callback_secret", "webhook_url"},
    "webhook": {"webhook_url"},
    "discord": {"webhook_url"},
    "teams": {"webhook_url"},
}


def mask_channel_config(channel_type, config):
    """Return a copy of channel config with supported secrets replaced."""
    result = deepcopy(config or {})

    for key in _CHANNEL_SECRET_KEYS.get(channel_type, set()):
        if result.get(key):
            result[key] = CHANNEL_SECRET_PLACEHOLDER

    return result


def merge_channel_config_secrets(
    channel_type,
    incoming_config,
    existing_channel_type,
    existing_config,
):
    """Replace update placeholders with values from the stored config."""
    result = deepcopy(incoming_config or {})
    existing = existing_config or {}

    for key in _CHANNEL_SECRET_KEYS.get(channel_type, set()):
        if result.get(key) != CHANNEL_SECRET_PLACEHOLDER:
            continue

        if channel_type != existing_channel_type or not existing.get(key):
            raise ValueError(
                f"channel secret placeholder for {key} has no stored value"
            )

        if channel_type == "mattermost" and key == "bot_token":
            # Compare the same base used by the notifier, including any tenant path.
            previous_url = existing.get("api_url")
            next_url = result.get("api_url")
            if not (isinstance(previous_url, str) and isinstance(next_url, str)
                    and previous_url and previous_url.rstrip("/") == next_url.rstrip("/")):
                raise MattermostTokenRequired("Enter a new Mattermost bot token when changing the API URL.")
        result[key] = existing[key]

    return result


def contains_channel_secret_placeholder(channel_type, config):
    """Return whether config contains a masked secret placeholder."""
    return any(
        (config or {}).get(key) == CHANNEL_SECRET_PLACEHOLDER
        for key in _CHANNEL_SECRET_KEYS.get(channel_type, set())
    )

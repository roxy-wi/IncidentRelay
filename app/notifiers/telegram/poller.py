import hashlib
import re
import logging
from datetime import timedelta
from types import SimpleNamespace

from urllib.parse import urlsplit
from telebot.apihelper import ApiTelegramException
from requests import exceptions as requests_exceptions

from app.settings import Config
from app.db import database_proxy as db
from app.modules.db import alerts_repo, channels_repo, notifications_repo, users_repo
from app.services.alerts.actions import acknowledge_alert, resolve_alert
from app.services.alerts.review_policy import ClassificationRequired
from app.services.alerts.shelving import shelve_alert_group, unshelve_alert_group
from app.services.rbac import can_respond_team
from app.services.notifications import personal
from app.notifiers.telegram.templates import format_channel_message
from app.notifiers.telegram.actions import (
    parse_telegram_action_data,
    shelve_duration_label,
)
from app.notifiers.telegram.bot import (
    answer_telegram_callback,
    get_telegram_bot,
    refresh_assignee_message,
    update_telegram_alert,
)
from app.notifiers.telegram.direct import (
    DIRECT_PAYLOAD_KEY,
    post_url_from_message,
)
from app.modules.common import utc_now


logger = logging.getLogger("oncall.telegram")

# getUpdates confirms offsets per bot token, not per channel. Channels that
# share a token must share this offset, or the first channel to poll consumes
# the button press and the channel named in the button never sees it.
_token_offsets = {}
_channel_auth_failed_until = {}
_channel_transport_failed_until = {}

TELEGRAM_AUTH_RETRY_SECONDS = 300
TELEGRAM_TRANSPORT_RETRY_SECONDS = 60
_TOKEN_IN_URL_RE = re.compile(r"/bot[^/\s]+")
_PROXY_AUTH_RE = re.compile(r"://([^:@/\s]+):([^@/\s]+)@")


def _sanitize_error_message(message):
    """Return safe error text without Telegram bot token or proxy credentials."""
    message = str(message or "")
    message = _TOKEN_IN_URL_RE.sub("/bot***REDACTED***", message)
    message = _PROXY_AUTH_RE.sub("://***:***@", message)
    return message[:500]


def _safe_proxy_label():
    """Return proxy endpoint without credentials."""
    proxy_url = (getattr(Config, "TELEGRAM_PROXY_URL", "") or "").strip()

    if not proxy_url:
        return None

    parsed = urlsplit(proxy_url)

    if not parsed.scheme or not parsed.hostname:
        return "configured"

    port = f":{parsed.port}" if parsed.port else ""

    return f"{parsed.scheme}://{parsed.hostname}{port}"


def _friendly_transport_error(exc):
    """Convert transport exception into a short human-readable reason."""
    message = str(exc).lower()

    if "connection refused" in message and "socks" in message:
        return "telegram proxy refused connection"

    if "connection refused" in message:
        return "connection refused"

    if "timed out" in message or "timeout" in message:
        return "connection timed out"

    if "proxy" in message:
        return "telegram proxy connection failed"

    if "name or service not known" in message or "temporary failure in name resolution" in message:
        return "dns resolution failed"

    return exc.__class__.__name__


def _is_channel_transport_backoff_active(channel_id):
    retry_at = _channel_transport_failed_until.get(channel_id)
    return bool(retry_at and retry_at > utc_now())


def _mark_channel_transport_failed(channel_id):
    _channel_transport_failed_until[channel_id] = (
        utc_now() + timedelta(seconds=TELEGRAM_TRANSPORT_RETRY_SECONDS)
    )


def _telegram_exception_error_code(exc):
    return getattr(exc, "error_code", None) or (
        getattr(exc, "result_json", {}) or {}
    ).get("error_code")


def _is_telegram_unauthorized(exc):
    return _telegram_exception_error_code(exc) == 401


def _is_channel_auth_backoff_active(channel_id):
    retry_at = _channel_auth_failed_until.get(channel_id)
    return bool(retry_at and retry_at > utc_now())


def _mark_channel_auth_failed(channel_id):
    _channel_auth_failed_until[channel_id] = (
        utc_now() + timedelta(seconds=TELEGRAM_AUTH_RETRY_SECONDS)
    )


def list_polling_telegram_channels():
    """
    Return enabled Telegram channels with action polling enabled.
    """
    channels = channels_repo.list_channels(enabled_only=True)

    return [
        channel
        for channel in channels
        if channel.channel_type == "telegram"
        and (channel.config or {}).get("polling_enabled", True)
        and (channel.config or {}).get("actions_enabled", True)
        and (channel.config or {}).get("bot_token")
    ]


def _token_key(token):
    """Stable offset key that is not the bot token itself."""

    return hashlib.sha256(str(token).encode()).hexdigest()


def _channels_by_token():
    """Group polling channels by bot token, keeping list order inside a group."""

    grouped = {}

    for channel in list_polling_telegram_channels():
        token = (channel.config or {}).get("bot_token")

        if not token:
            continue

        grouped.setdefault(token, []).append(channel)

    return grouped


def _group_in_backoff(channels):
    return any(
        _is_channel_auth_backoff_active(channel.id)
        or _is_channel_transport_backoff_active(channel.id)
        for channel in channels
    )


def _mark_group_auth_failed(channels):
    for channel in channels:
        _mark_channel_auth_failed(channel.id)


def _mark_group_transport_failed(channels):
    for channel in channels:
        _mark_channel_transport_failed(channel.id)


def _channel_log_fields(channels):
    return {
        "channel_id": channels[0].id,
        "channel_ids": [channel.id for channel in channels],
        "channel_name": getattr(channels[0], "name", None),
    }


def _channel_for_callback(callback, channels):
    """Return the channel named in the button, when it shares this bot.

    A press that does not parse, or names a channel this bot does not serve,
    stays on the first channel. handle_telegram_callback then answers
    "Invalid action" or "Action belongs to another channel" and does not
    edit the message.
    """

    action_data = parse_telegram_action_data(getattr(callback, "data", None))

    if not action_data:
        return channels[0]

    wanted = int(action_data["channel_id"])

    for channel in channels:
        if int(channel.id) == wanted:
            return channel

    return channels[0]


def poll_telegram_channels_once(timeout=20):
    """Poll each distinct Telegram bot token once."""

    processed = 0

    for token, channels in _channels_by_token().items():
        if _group_in_backoff(channels):
            continue

        try:
            processed += poll_telegram_token_once(token, channels, timeout=timeout)

        except ApiTelegramException as exc:
            if _is_telegram_unauthorized(exc):
                _mark_group_auth_failed(channels)

                logger.error(
                    "telegram channel token is unauthorized; polling temporarily suspended",
                    extra={
                        "extra": {
                            "event_type": "telegram_poll_auth_error",
                            **_channel_log_fields(channels),
                            "retry_after_seconds": TELEGRAM_AUTH_RETRY_SECONDS,
                            "telegram_error_code": _telegram_exception_error_code(exc),
                            "telegram_error": getattr(exc, "description", str(exc)),
                        }
                    },
                )
                continue

            logger.warning(
                "telegram api error while polling channel",
                extra={
                    "extra": {
                        "event_type": "telegram_poll_api_error",
                        **_channel_log_fields(channels),
                        "telegram_error_code": _telegram_exception_error_code(exc),
                        "telegram_error": _sanitize_error_message(
                            getattr(exc, "description", str(exc))
                        ),
                    }
                },
            )
            continue

        except requests_exceptions.RequestException as exc:
            _mark_group_transport_failed(channels)

            logger.warning(
                "telegram channel poll transport error; polling temporarily suspended",
                extra={
                    "extra": {
                        "event_type": "telegram_poll_transport_error",
                        **_channel_log_fields(channels),
                        "reason": _friendly_transport_error(exc),
                        "retry_after_seconds": TELEGRAM_TRANSPORT_RETRY_SECONDS,
                        "proxy": _safe_proxy_label(),
                        "error_type": exc.__class__.__name__,
                        "error": _sanitize_error_message(exc),
                    }
                },
            )
            continue

        except Exception as exc:
            logger.exception(
                "telegram channel poll failed",
                extra={
                    "extra": {
                        "event_type": "telegram_poll_unexpected_error",
                        **_channel_log_fields(channels),
                        "error": str(exc),
                    }
                },
            )

    return processed


def poll_telegram_token_once(token, channels, timeout=20):
    """Poll one bot token and deliver each press to the channel stored in it."""

    bot = get_telegram_bot(token)
    offset = _token_offsets.get(_token_key(token))

    updates = bot.get_updates(
        offset=offset,
        timeout=timeout,
        allowed_updates=["callback_query"],
    )

    processed = 0

    for update in updates:
        _token_offsets[_token_key(token)] = update.update_id + 1

        if not update.callback_query:
            continue

        handle_telegram_callback(
            _channel_for_callback(update.callback_query, channels),
            update.callback_query,
        )
        processed += 1

    return processed


def _is_channel_post(channel, message):
    """True when the pressed button sits on the channel post itself."""

    chat = getattr(message, "chat", None)

    if not chat:
        return False

    chat_type = getattr(chat, "type", None)

    if chat_type == "private":
        return False

    configured_chat_id = (channel.config or {}).get("chat_id")

    if not configured_chat_id:
        return False

    configured_str = str(configured_chat_id).lstrip("@")
    message_username = getattr(chat, "username", None)

    if message_username and configured_str == message_username:
        return True

    try:
        return int(chat.id) == int(configured_chat_id)
    except (TypeError, ValueError):
        return str(chat.id) == str(configured_chat_id)


def _same_message(chat_id, message_id, stored_chat_id, stored_message_id):
    if stored_chat_id is None or stored_message_id is None:
        return False

    return (
        str(stored_chat_id) == str(chat_id)
        and str(stored_message_id) == str(message_id)
    )


def _is_stored_post(delivery, chat_id, message_id):
    """True when the pressed post is the one the delivery row points to."""

    if delivery is None:
        return False

    payload = delivery.provider_payload or {}

    return _same_message(
        chat_id, message_id,
        delivery.external_channel_id, delivery.external_message_id,
    ) or _same_message(
        chat_id, message_id, payload.get("chat_id"), payload.get("message_id"),
    )


def _is_stored_direct(delivery, chat_id, message_id):
    """True when the pressed private message is the stored direct message."""

    if delivery is None:
        return False

    stored = (delivery.provider_payload or {}).get(DIRECT_PAYLOAD_KEY) or {}

    return _same_message(
        chat_id, message_id, stored.get("chat_id"), stored.get("message_id"),
    )


def _refresh_pressed_message(channel, alert, event_type, callback, user_id):
    """Show the new alert state on the message whose button was pressed.

    The action services already refresh the post and the direct message stored
    in the delivery row, so those are left alone here to avoid a second edit.
    An older channel post gets the public template. A private message gets the
    journal only when it belongs to the currently authorized assignee; any
    other chat is left untouched.
    """

    message = getattr(callback, "message", None)
    chat = getattr(message, "chat", None)

    if message is None or chat is None:
        return

    chat_id = str(chat.id)
    message_id = int(message.message_id)
    delivery = notifications_repo.get_notification(
        group_id=alert.id,
        channel_id=channel.id,
    )

    try:
        if _is_channel_post(channel, message):
            if _is_stored_post(delivery, chat_id, message_id):
                return

            # The poll can outlive a channel template or destination change.
            current_channel = channels_repo.get_channel(channel.id)
            if (
                not current_channel.enabled
                or current_channel.team_id != alert.team_id
                or (current_channel.config or {}).get("bot_token") != (channel.config or {}).get("bot_token")
                or not _is_channel_post(current_channel, message)
            ):
                return
            update_telegram_alert(
                current_channel,
                alert,
                format_channel_message(current_channel, alert, event_type),
                SimpleNamespace(
                    external_channel_id=chat_id,
                    external_message_id=message_id,
                    provider_payload={},
                ),
                event_type,
            )
            return

        if getattr(chat, "type", None) != "private":
            return

        if _is_stored_direct(delivery, chat_id, message_id):
            return

        card = personal.latest_card(alert.id, user_id, "telegram")
        if card and _same_message(chat_id, message_id, card.external_channel_id, card.external_message_id):
            binding = card.provider_payload or {}
            if binding.get("channel_id") == channel.id and binding.get("bot_key") == personal.channel_key(channel):
                return

        bot = get_telegram_bot((channel.config or {}).get("bot_token"))
        stored = {
            "user_id": user_id,
            "chat_id": chat_id,
            "message_id": message_id,
            "post_url": post_url_from_message(message),
        }
        refresh_assignee_message(bot, channel, alert, stored)
    except Exception:
        logger.warning(
            "telegram pressed message was not refreshed after action",
            exc_info=True,
            extra={
                "extra": {
                    "event_type": "telegram_pressed_refresh_failed",
                    "channel_id": channel.id,
                    "alert_group_id": getattr(alert, "id", None),
                }
            },
        )


def handle_telegram_callback(channel, callback):
    """
    Handle Telegram ACK/Resolve callback.
    """
    if db.is_closed():
        db.connect(reuse_if_open=True)

    try:
        action_data = parse_telegram_action_data(callback.data)

        if not action_data:
            answer_telegram_callback(
                channel,
                callback.id,
                "Invalid action",
                show_alert=True,
            )
            return

        if int(action_data["channel_id"]) != int(channel.id):
            answer_telegram_callback(
                channel,
                callback.id,
                "Action belongs to another channel",
                show_alert=True,
            )
            return

        telegram_user_id = str(callback.from_user.id)
        user = users_repo.get_user_by_telegram_id(telegram_user_id)

        if not user:
            answer_telegram_callback(
                channel,
                callback.id,
                "Telegram user is not linked to IncidentRelay",
                show_alert=True,
            )
            return

        alert_id = int(action_data["alert_id"])
        action = action_data["action"]
        alert_group = alerts_repo.get_alert_group(alert_id)

        if (
            not alert_group.team_id
            or not getattr(channel, "team_id", None)
            or int(channel.team_id) != int(alert_group.team_id)
            or not can_respond_team(user, alert_group.team_id)
        ):
            answer_telegram_callback(
                channel,
                callback.id,
                "You are not authorized to act on this alert",
                show_alert=True,
            )
            return

        if action == "acknowledge":
            alert = acknowledge_alert(alert_id, user_id=user.id, source="telegram")
            event_type = "acknowledged"
            answer_text = f"Alert #{alert.id} acknowledged"
        elif action == "resolve":
            try:
                alert = resolve_alert(alert_id, user_id=user.id, source="telegram")
            except ClassificationRequired:
                answer_telegram_callback(
                    channel, callback.id, ClassificationRequired.user_message, show_alert=True,
                )
                return
            event_type = "resolved"
            answer_text = f"Alert #{alert.id} resolved"
        elif action == "shelve":
            duration_seconds = action_data.get("duration_seconds") or 3600
            alert, _ = shelve_alert_group(
                alert_id,
                user_id=user.id,
                duration_seconds=duration_seconds,
                source="telegram",
            )
            event_type = "shelved"
            answer_text = (
                f"Alert #{alert.id} shelved for "
                f"{shelve_duration_label(duration_seconds)}"
            )
        elif action == "unshelve":
            alert, _ = unshelve_alert_group(
                alert_id,
                user_id=user.id,
                source="telegram",
            )
            event_type = "unshelved"
            answer_text = f"Alert #{alert.id} unshelved"
        else:
            answer_telegram_callback(
                channel,
                callback.id,
                "Unsupported action",
                show_alert=True,
            )
            return

        _refresh_pressed_message(channel, alert, event_type, callback, user.id)

        answer_telegram_callback(channel, callback.id, answer_text)

        logger.info(
            "telegram action processed",
            extra={
                "extra": {
                    "event_type": "telegram_action",
                    "alert_id": alert.id,
                    "channel_id": channel.id,
                    "action": action,
                    "user_id": user.id,
                    "telegram_user_id": telegram_user_id,
                    "processed_at": utc_now().isoformat(),
                }
            },
        )

    except Exception as exc:
        logger.exception(
            "telegram callback failed",
            extra={
                "extra": {
                    "channel_id": channel.id,
                    "callback_id": getattr(callback, "id", None),
                    "error": str(exc),
                }
            },
        )

        try:
            answer_telegram_callback(
                channel,
                callback.id,
                "IncidentRelay action failed",
                show_alert=True,
            )
        except Exception:
            logger.exception("failed to answer telegram callback after error")

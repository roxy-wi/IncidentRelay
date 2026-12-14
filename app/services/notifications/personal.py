"""Deliver to an individual through the bot selected by the administrator."""

import hashlib
import json
import logging
import re
from functools import partial
from types import SimpleNamespace

from app.modules.db import notifications_repo
from app.modules.db.models import (
    NotificationChannel,
    UserNotificationDelivery,
    UserNotificationRule,
)
from app.modules.db.system_settings_repo import get_settings
from app.modules.notification_time import format_moment
from app.notifiers.mattermost.notifier import MattermostNotifier
from app.notifiers.types import PERSONAL_MESSENGERS
from app.notifiers.max.client import MaxClient
from app.notifiers.slack.notifier import SlackNotifier
from app.notifiers.telegram import bot as telegram
from app.notifiers.telegram.direct import refresh_direct, send_direct
from app.notifiers.telegram.direct_policy import telegram_chat_id
from app.services.alerts.assignment import (
    get_alert_for_assignee_notification,
    notification_recipient_ids,
)
from app.services.alerts.shelving import is_alert_group_shelved
from app.settings import Config


MESSENGERS = frozenset(PERSONAL_MESSENGERS)


class PersonalUnavailable(ValueError):
    """A permanent skip reason safe for the delivery history."""


def channel_key(channel):
    """Bind the administrator's selection to the workspace and bot credentials."""
    config = channel.config or {}
    identity = [channel.channel_type, config.get("api_url"), config.get("bot_token")]
    return hashlib.sha256(json.dumps(identity).encode()).hexdigest()


def usable_channel(channel, method):
    """Return whether this channel can initiate a private conversation."""
    if (
        not channel
        or channel.deleted
        or not channel.enabled
        or channel.channel_type != method
    ):
        return False
    config = channel.config or {}
    return bool(
        config.get("bot_token")
        and config.get("mode") != "webhook"
        and (method != "mattermost" or config.get("api_url"))
    )


def selected_channel(method):
    """Read the current selection and reject a changed bot or endpoint."""
    settings = get_settings()
    channel_id = (settings.personal_channels or {}).get(method)
    if channel_id:
        channel = NotificationChannel.get_or_none(NotificationChannel.id == channel_id)
        if usable_channel(channel, method) and (
            settings.personal_channel_keys or {}
        ).get(method) == channel_key(channel):
            return channel
        raise PersonalUnavailable("selected_bot_unavailable")
    if (
        method == "mattermost"
        and Config.MATTERMOST_API_URL
        and Config.MATTERMOST_BOT_TOKEN
    ):
        return SimpleNamespace(
            id=None,
            team_id=None,
            channel_type=method,
            config={
                "api_url": Config.MATTERMOST_API_URL,
                "bot_token": Config.MATTERMOST_BOT_TOKEN,
                "bot_user_id": Config.MATTERMOST_BOT_USER_ID,
            },
        )
    raise PersonalUnavailable("personal_bot_not_configured")


def responder_rules(user, priority):
    """Pick the earliest matching delay for each explicitly enabled messenger."""
    methods = {}
    rules = (
        UserNotificationRule.select()
        .where(
            UserNotificationRule.user == user.id,
            UserNotificationRule.enabled,
            ~UserNotificationRule.deleted,
            UserNotificationRule.method.in_(MESSENGERS),
        )
        .order_by(UserNotificationRule.delay_seconds)
    )
    for rule in rules:
        if "responder_requested" not in (rule.event_types or []):
            continue
        if not rule.priorities or priority in rule.priorities:
            methods.setdefault(rule.method, rule.delay_seconds)
    return methods


def send_message(method, user, text, *, group=None, event_type=None):
    """Send only to a private user destination. Never fall back to the shared chat."""
    if method not in MESSENGERS:
        raise ValueError("unsupported personal messenger")
    contact = str(getattr(user, method + "_user_id", None) or "").strip()
    if not contact:
        raise PersonalUnavailable("missing_" + method + "_user_id")
    channel = selected_channel(method)
    config = channel.config
    can_act = bool(group and channel.team_id and channel.team_id == group.team_id)
    post_url = None
    verify = partial(check_assignee, group, user.id, method, contact) if group else None

    if method == "telegram":
        chat_id = telegram_chat_id(user)
        if chat_id is None:
            raise PersonalUnavailable("invalid_telegram_user_id")
        bot = telegram.get_telegram_bot(config["bot_token"])
        if group:
            actions = telegram.build_alert_keyboard(channel, group) if can_act else None
            if can_act:
                post = notifications_repo.get_notification(
                    group_id=group.id, channel_id=channel.id
                )
                if post:
                    payload = post.provider_payload or {}
                    original_chat = (
                        payload.get("configured_chat_id") or post.external_channel_id
                    )
                    if (
                        str(original_chat).casefold()
                        == str(config.get("chat_id")).casefold()
                    ):
                        post_url = payload.get("post_url")
            stored = send_direct(bot, chat_id, group, event_type, post_url, actions)
            if not stored:
                raise PersonalUnavailable("assignee_changed")
            message_id = stored["message_id"]
        else:
            message_id = bot.send_message(
                chat_id, text[:4096], disable_web_page_preview=True
            ).message_id
    elif method == "mattermost":
        chat_id, message_id = MattermostNotifier().send_personal(
            channel,
            contact,
            text,
            alert=group if can_act else None,
            verify=verify,
        )
    elif method == "slack":
        if not re.fullmatch(r"[UW][A-Z0-9]+", contact):
            raise PersonalUnavailable("invalid_slack_user_id")
        chat_id, message_id = SlackNotifier().send_personal(
            config, contact, text, verify=verify
        )
    else:
        if not re.fullmatch(r"[1-9][0-9]{0,18}", contact):
            raise PersonalUnavailable("invalid_max_user_id")
        if verify:
            verify()
        response = MaxClient(config["bot_token"]).request(
            "POST",
            "/messages",
            params={"user_id": contact},
            body={"text": text[:4000]},
        )
        chat_id = contact
        message_id = response["message"]["body"]["mid"]
    return {
        "provider": method,
        "external_message_id": str(message_id),
        "external_channel_id": str(chat_id),
        "provider_payload": {
            "channel_id": channel.id,
            "bot_key": channel_key(channel),
            "contact": contact,
            "post_url": post_url,
        },
    }


def _alert_text(group, event_type):
    from app.services.notifications.delivery import format_alert_message

    message = format_alert_message(group, event_type)
    return message + "\nStarted: " + format_moment(group.first_seen_at, group.assignee)


def send_alert(delivery, group):
    """Deliver a matching rule to the current authorized assignee."""
    from app.services.notifications.rules import rule_matches_group

    current = get_alert_for_assignee_notification(group.id, group.team_id, delivery.user_id)
    if not current or current.assignee_id != delivery.user_id:
        raise PersonalUnavailable("assignee_changed")
    rule = delivery.rule
    if (
        not rule
        or rule.deleted
        or not rule.enabled
        or rule.method != delivery.method
        or not rule_matches_group(rule, current, delivery.event_type)
    ):
        raise PersonalUnavailable("notification_rule_changed")
    if delivery.event_type in {"notification", "reminder", "escalation"}:
        if current.status != "firing" or current.silenced:
            raise PersonalUnavailable("alert_no_longer_eligible")
        if is_alert_group_shelved(current):
            raise PersonalUnavailable("alert_shelved")
    # Telegram builds its own interactive journal after the recipient check.
    text = (
        ""
        if delivery.method == "telegram"
        else _alert_text(current, delivery.event_type)
    )
    return send_message(
        delivery.method,
        current.assignee,
        text,
        group=current,
        event_type=delivery.event_type,
    )


def check_assignee(group, user_id, method, contact):
    """Recheck group access, ownership and the current contact binding."""
    current = get_alert_for_assignee_notification(group.id, group.team_id, user_id)
    if (
        not current
        or current.assignee_id != user_id
        or current.status != group.status
        or str(getattr(current.assignee, method + "_user_id") or "") != contact
    ):
        raise PersonalUnavailable("assignee_changed")
    return current


def latest_card(group_id, user_id, method):
    """Find the latest successfully delivered private card for one recipient."""
    return (
        UserNotificationDelivery.select()
        .where(
            UserNotificationDelivery.group == group_id,
            UserNotificationDelivery.user == user_id,
            UserNotificationDelivery.method == method,
            UserNotificationDelivery.status == "sent",
        )
        .order_by(UserNotificationDelivery.id.desc())
        .first()
    )


def refresh_alert_cards(group, event_type):
    """Refresh both private messengers for every current recipient."""
    success = True
    for user_id in notification_recipient_ids(group):
        if not _refresh_recipient_cards(group, user_id, event_type):
            success = False
    return success


def _refresh_recipient_cards(group, user_id, event_type):
    success = True
    for method in ("telegram", "mattermost"):
        row = latest_card(group.id, user_id, method)
        if not row:
            continue
        stored = row.provider_payload or {}
        try:
            channel = selected_channel(row.method)
            key = channel_key(channel)
            if stored.get("channel_id") != channel.id or stored.get("bot_key") != key:
                continue
            current = check_assignee(
                group, row.user_id, row.method, stored.get("contact")
            )
            team_bot = channel.team_id == current.team_id
            if row.method == "telegram":
                bot = telegram.get_telegram_bot(channel.config["bot_token"])
                actions = (
                    telegram.build_alert_keyboard(channel, current)
                    if team_bot
                    else None
                )
                refresh_direct(
                    bot,
                    current,
                    {
                        "chat_id": row.external_channel_id,
                        "message_id": row.external_message_id,
                        "post_url": stored.get("post_url"),
                    },
                    actions,
                )
            else:
                MattermostNotifier().update_personal(
                    channel,
                    row.external_message_id,
                    _alert_text(current, event_type),
                    alert=current if team_bot else None,
                )
        except PersonalUnavailable:
            continue
        except Exception as error:
            success = False
            logging.getLogger(__name__).warning(
                "Personal card refresh failed: delivery=%s error=%s",
                row.id,
                type(error).__name__,
            )
    return success

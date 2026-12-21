"""Authenticated MAX updates dispatched to existing lifecycle/RBAC services."""

import hashlib
import json
import re
import secrets
from datetime import timedelta
from peewee import DoesNotExist

from app.modules.common import utc_now
from app.modules.db import alerts_repo, channels_repo, users_repo
from app.modules.db.models import MaxBotUpdate, User
from app.notifiers.max.actions import parse_max_action_data
from app.notifiers.max.client import MaxApiError, MaxClient, bot_key
from app.services.alerts.actions import acknowledge_alert, resolve_alert
from app.services.alerts.review_policy import ClassificationRequired
from app.services.alerts.shelving import get_active_shelve, shelve_alert_group, unshelve_alert_group
from app.services.rbac import can_respond_team
from app.services.audit import record_audit


def enabled_max_channels():
    return [channel for channel in channels_repo.list_channels(enabled_only=True)
            if channel.channel_type == "max" and (channel.config or {}).get("bot_token")]


def enqueue_update(channel, update, *, ingestion_source="webhook"):
    """Store before acknowledging a webhook or advancing the polling cursor."""
    if ingestion_source not in {"webhook", "polling"}:
        raise ValueError("Invalid MAX ingestion source")
    if not isinstance(update, dict) or update.get("update_type") not in {
        "message_callback", "message_created", "bot_started", "comment_created",
    }:
        return
    for key in ("callback", "message", "user"):
        if update.get(key) is not None and not isinstance(update[key], dict):
            raise ValueError("Invalid MAX update")
    message = update.get("message") or {}
    for key in ("body", "recipient", "sender"):
        if message.get(key) is not None and not isinstance(message[key], dict):
            raise ValueError("Invalid MAX message")
    callback = update.get("callback") or {}
    if callback.get("user") is not None and not isinstance(callback["user"], dict):
        raise ValueError("Invalid MAX callback user")
    if ingestion_source == "webhook" and update["update_type"] == "message_callback":
        action = parse_max_action_data(callback.get("payload"))
        if not action or action["channel_id"] != channel.id:
            # Ignore buttons outside the authenticated endpoint's scope.
            return
    mid = ((update.get("message") or {}).get("body") or {}).get("mid")
    identity = callback.get("callback_id") if update["update_type"] == "message_callback" else mid
    if update["update_type"] == "comment_created" and mid:
        recipient = message.get("recipient") or {}
        identity = f"{recipient.get('chat_id')}:{recipient.get('post_id')}:{mid}"
    identity = identity or json.dumps(update, sort_keys=True, separators=(",", ":"))
    key = hashlib.sha256(
        f"{bot_key(channel.config['bot_token'])}:{update['update_type']}:{identity}".encode()
    ).hexdigest()
    row, _ = MaxBotUpdate.get_or_create(event_key=key, defaults={
        "channel": channel.id, "payload": update, "bot_key": bot_key(channel.config["bot_token"]),
        "ingestion_source": ingestion_source,
    })
    # A webhook may arrive first with incomplete/forged actor metadata. Only
    # an actual authenticated polling response can upgrade this provenance.
    if ingestion_source == "polling" and not row.processed_at and row.ingestion_source != "polling":
        MaxBotUpdate.update(payload=update, ingestion_source="polling").where(
            MaxBotUpdate.id == row.id, MaxBotUpdate.processed_at.is_null(), MaxBotUpdate.reply_pending == False,
        ).execute()


def create_link_token(user):
    """A short-lived secret issued only through the authenticated profile API."""
    token = secrets.token_urlsafe(32)
    User.update(
        max_link_token_hash=hashlib.sha256(token.encode()).hexdigest(),
        max_link_expires_at=utc_now() + timedelta(minutes=10),
    ).where(User.id == user.id).execute()
    return token


def _consume_link_token(token, max_user_id):
    digest = hashlib.sha256(token.encode()).hexdigest()
    # The hash is cleared in the same UPDATE as the identity is set. Replays
    # cannot rebind the user, and the unique MAX ID prevents ambiguous actors.
    with User._meta.database.atomic():
        user = User.get_or_none(
            User.max_link_token_hash == digest, User.max_link_expires_at > utc_now(),
            User.active == True, User.deleted == False,
        )
        if not user:
            return False
        changed = User.update(
            max_user_id=str(max_user_id), max_user_verified=True,
            max_link_token_hash=None, max_link_expires_at=None,
        ).where(
            User.id == user.id, User.max_link_token_hash == digest,
            User.max_link_expires_at > utc_now(), User.active == True, User.deleted == False,
        ).execute()
        if changed:
            record_audit("profile.max.link", object_type="user", object_id=user.id, user_id=user.id, transport="integration")
        return bool(changed)


def _verified_command_sender(channel, message):
    """A channel webhook secret cannot attest to a global MAX identity."""
    body = message.get("body") or {}
    mid = body.get("mid")
    if not isinstance(mid, str) or not re.fullmatch(r"(?:mid\.)?[a-zA-Z0-9_-]{1,240}", mid):
        return None
    try:
        canonical = MaxClient(channel.config["bot_token"]).request("GET", f"/messages/{mid}")
    except MaxApiError as exc:
        if exc.status_code == 404:
            return None
        raise
    recipient = canonical.get("recipient") or {}
    verified_body = canonical.get("body") or {}
    sender = canonical.get("sender") or {}
    if (recipient.get("chat_type") == "dialog"
            and recipient.get("chat_id") == message["recipient"].get("chat_id")
            and verified_body.get("mid") == mid and verified_body.get("text") == body.get("text")
            and not sender.get("is_bot")):
        return sender.get("user_id")
    return None


def send_command_reply(channel, reply):
    key = "chat_id" if reply.get("chat_id") is not None else "user_id"
    MaxClient(channel.config["bot_token"]).request(
        "POST", "/messages", params={key: reply[key]}, body={"text": reply["text"]},
    )


def handle_command(source_channel, update, *, trusted_event=False, inbox_id=None):
    message = update.get("message") or {}
    recipient = message.get("recipient") or {}
    bot_started = update.get("update_type") == "bot_started"
    sender = (update.get("user") if bot_started else message.get("sender")) or {}
    chat_id = update.get("chat_id") if bot_started else recipient.get("chat_id")
    user_id = sender.get("user_id")
    if not user_id or sender.get("is_bot") or (bot_started and chat_id is None):
        return
    text = str((message.get("body") or {}).get("text") or "")
    if bot_started:
        text = "/start " + str(update.get("payload") or "")
    command, _, argument = text.strip().partition(" ")
    if command not in {"/start", "/help", "/whoami", "/link"}:
        return
    # Identity discovery/linking happens only in private dialogs. Never put
    # a link secret or an identity response into a shared operational chat.
    if not bot_started and recipient.get("chat_type") != "dialog":
        return
    linking = command == "/link" or (command == "/start" and argument)
    if not trusted_event and (linking or chat_id is None):
        if bot_started:
            # There is no original message to verify for this webhook event.
            send_command_reply(source_channel, {
                "chat_id": chat_id, "text": "Send /link CODE from your IncidentRelay profile in this private chat.",
            })
            return
        user_id = _verified_command_sender(source_channel, message)
        if not user_id:
            return
    destination = {"user_id": user_id} if chat_id is None else {"chat_id": chat_id}
    if linking:
        from peewee import IntegrityError
        with User._meta.database.atomic():
            try:
                linked = len(argument) <= 128 and _consume_link_token(argument.strip(), user_id)
            except IntegrityError:
                linked = False
            reply = "MAX account linked to IncidentRelay." if linked else "Invalid/expired link code or MAX account already linked."
            if inbox_id is not None:
                MaxBotUpdate.update(reply_pending=True, payload={**destination, "text": reply}).where(
                    MaxBotUpdate.id == inbox_id,
                ).execute()
    else:
        chat_info = f"Chat ID: {chat_id}\n" if chat_id is not None else ""
        reply = (
            f"Your MAX user ID: {user_id}\n{chat_info}"
            "Link your account: Profile → Link MAX, then send /link CODE here.\n"
            "Use alert buttons to Acknowledge, Resolve, Shelve 1h or Unshelve. "
            "Your IncidentRelay team responder permissions are required."
        )
    send_command_reply(source_channel, {**destination, "text": reply})


def handle_max_callback(source_channel, update, *, trusted_poll=False, message_updater=None):
    """Return callback answer after enforcing bot/channel/chat/team/user bounds."""
    callback = update.get("callback") or {}
    callback_id = callback.get("callback_id")
    if not callback_id:
        return None
    data = parse_max_action_data(callback.get("payload"))
    message = update.get("message") or {}
    chat_id = (message.get("recipient") or {}).get("chat_id")
    target = source_channel

    def answer(text):
        return target, callback_id, text, chat_id

    if not data:
        return answer("Invalid action")
    if not trusted_poll and data["channel_id"] != source_channel.id:
        return None
    target = next((channel for channel in enabled_max_channels()
                   if channel.id == data["channel_id"]
                   and channel.config["bot_token"] == source_channel.config["bot_token"]), None)
    if target is None:
        target = source_channel
        return answer("Action belongs to another bot or disabled channel")
    if not target.config.get("actions_enabled", True):
        return answer("ChatOps actions are disabled")
    if chat_id is None or str(chat_id) != str(target.config.get("chat_id")):
        return answer("Action belongs to another chat")
    sender = callback.get("user") or {}
    user = None if sender.get("is_bot") else users_repo.get_user_by_max_id(sender.get("user_id"))
    if not user:
        return answer("MAX user is not linked to an active IncidentRelay account")
    try:
        group = alerts_repo.get_alert_group(data["alert_id"])
    except DoesNotExist:
        return answer("Alert is no longer available")
    if not group.team_id or target.team_id != group.team_id or not can_respond_team(user, group.team_id):
        return answer("You are not authorized to act on this alert")
    if group.status not in {"firing", "acknowledged"} or group.merged_into_id:
        return answer(f"Alert #{group.id} is already {group.status}")
    action = data["action"]
    options = dict(user_id=user.id, source="max", message_updater=message_updater)
    if action == "acknowledge":
        acknowledge_alert(group.id, **options)
    elif action == "resolve":
        try:
            resolve_alert(group.id, **options)
        except ClassificationRequired:
            return answer(ClassificationRequired.user_message)
    elif action == "shelve":
        if not get_active_shelve(group):
            shelve_alert_group(group.id, duration_seconds=3600, **options)
    elif action == "unshelve":
        unshelve_alert_group(group.id, **options)
    # Shared lifecycle services update ALL stored provider messages and audit
    # the real responder. Do not issue a duplicate edit here.
    return answer(f"Alert #{group.id}: {action}")

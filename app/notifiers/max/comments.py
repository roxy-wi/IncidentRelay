"""Opt-in text comments on MAX channel posts; no edit/delete synchronization."""

import logging
import hashlib
import re
from datetime import timedelta
from urllib.parse import quote

from peewee import fn

from app.db import database_proxy as db
from app.modules.common import utc_now
from app.modules.db import users_repo
from app.modules.db.models import AlertNotification, MaxCommentDelivery, User
from app.notifiers.max.client import MaxApiError, MaxClient, bot_key
from app.services.audit import record_audit
from app.services.db_lock import acquire_db_lock, release_db_lock
from app.services.rbac import can_respond_team

logger = logging.getLogger("oncall.max")
_MID = re.compile(r"(?:mid\.)?[a-zA-Z0-9_-]{1,240}\Z")


def _enabled(channel):
    return (channel.enabled and channel.channel_type == "max"
            and (channel.config or {}).get("comments_enabled") is True
            and bool(channel.config.get("bot_token")))


def _matches(notification, channel, key):
    """Do not deliver queued comments to a replaced bot, chat, post or team."""
    return (
        _enabled(channel)
        and notification.provider == "max"
        and str(notification.external_channel_id) == str(channel.config.get("chat_id"))
        and (notification.provider_payload or {}).get("bot_key") == key
        and notification.group_id
        and notification.group.team_id == channel.team_id
        and channel.team_id is not None
    )


def queue_comment(group, comment):
    """Called in the comment transaction. Never perform HTTP in a web request."""
    if comment.source == "max":
        return
    author = comment.user if comment.user_id else None
    name = (getattr(author, "display_name", None) or getattr(author, "username", None) or "Unknown user")[:120]
    target = f" · child alert #{comment.alert_id}" if comment.alert_id else ""
    prefix = f"{name} · IncidentRelay{target}\n"
    # Plain text: MAX comments do not support hyperlinks/attachments.
    chunks = [comment.body[start:start + 3500] for start in range(0, len(comment.body), 3500)]
    for notification in AlertNotification.select().where(
        AlertNotification.group == group.id, AlertNotification.provider == "max",
        AlertNotification.external_message_id.is_null(False),
    ):
        channel = notification.channel
        key = bot_key((channel.config or {}).get("bot_token", ""))
        if not _matches(notification, channel, key) or not _MID.fullmatch(notification.external_message_id):
            continue
        for part, chunk in enumerate(chunks):
            text = prefix + (f"({part + 1}/{len(chunks)})\n" if len(chunks) > 1 else "") + chunk
            MaxCommentDelivery.get_or_create(
                comment=comment.id, notification=notification.id, part=part,
                defaults={
                    "direction": "outbound", "bot_key": key,
                    "post_id": notification.external_message_id,
                    "chat_id": str(notification.external_channel_id), "payload": {"text": text},
                },
            )


def _same_recipient(message, post_id, chat_id, mid):
    recipient = message.get("recipient") or {}
    return (
        (message.get("body") or {}).get("mid") == mid
        and recipient.get("chat_type") in {"channel", "chat"}
        and str(recipient.get("post_id")) == post_id
        and str(recipient.get("chat_id")) == chat_id
    )


def _default_comment_admin():
    """Prefer the conventional admin account; never pick arbitrarily among admins."""
    admins = User.select().where(User.is_admin == True, User.active == True, User.deleted == False)
    default = admins.where(User.username == "admin").first()
    if default:
        return default
    candidates = list(admins.limit(2))
    return candidates[0] if len(candidates) == 1 else None


def handle_comment(source_channel, update, *, trusted_event=False):
    """Resolve stored post, then re-fetch the comment: webhook actor is not trusted."""
    from app.notifiers.max.updates import enabled_max_channels
    from app.services.alerts.alert_comments import create_group_comment

    message = update.get("message") or {}
    recipient = message.get("recipient") or {}
    mid = (message.get("body") or {}).get("mid")
    post_id = recipient.get("post_id")
    chat_id = recipient.get("chat_id")
    event_sender = message.get("sender") or {}
    diagnostic = {
        "channel_id": source_channel.id,
        "event_sender_present": bool(event_sender.get("user_id")),
        "event_user_present": bool((update.get("user") or {}).get("user_id")),
        "trusted_event": trusted_event,
    }

    def skipped(reason):
        logger.info("MAX comment import skipped", extra={"extra": {**diagnostic, "reason": reason}})

    if not all(isinstance(value, str) and _MID.fullmatch(value) for value in (mid, post_id)):
        skipped("invalid_comment_or_post_id")
        return
    # MAX labels personal comments on channel posts as "chat", and anonymous
    # channel-authored comments as "channel". The post/chat IDs and dedicated
    # comments API below, not this discriminator alone, establish ownership.
    if chat_id is None or recipient.get("chat_type") not in {"channel", "chat"}:
        skipped("invalid_recipient")
        return
    chat_id = str(chat_id)
    key = bot_key(source_channel.config["bot_token"])
    if MaxCommentDelivery.select().where(
        MaxCommentDelivery.bot_key == key, MaxCommentDelivery.post_id == post_id,
        MaxCommentDelivery.external_comment_id == mid,
    ).exists():
        skipped("already_mapped")
        return
    candidates = []
    for channel in enabled_max_channels():
        if not _enabled(channel) or bot_key(channel.config["bot_token"]) != key:
            continue
        for notification in AlertNotification.select().where(
            AlertNotification.channel == channel.id, AlertNotification.provider == "max",
            AlertNotification.external_message_id == post_id,
            AlertNotification.external_channel_id == chat_id,
        ):
            if _matches(notification, channel, key):
                candidates.append(notification)
    # Ambiguous post ownership must not route a comment to an arbitrary alert.
    if len(candidates) != 1:
        skipped("unknown_post" if not candidates else "ambiguous_post")
        return
    notification = candidates[0]
    channel = notification.channel
    try:
        canonical = MaxClient(channel.config["bot_token"]).request(
            "GET", f"/messages/{quote(post_id, safe='')}/comments/{quote(mid, safe='')}",
        )
    except MaxApiError as exc:
        if exc.status_code == 404:  # Deleted before the worker read it.
            skipped("comment_not_found")
            return
        raise
    if not _same_recipient(canonical, post_id, chat_id, mid):
        skipped("canonical_recipient_mismatch")
        return
    sender = canonical.get("sender") or {}
    diagnostic["canonical_sender_present"] = bool(sender.get("user_id"))
    if sender.get("is_bot"):
        skipped("bot_sender")
        return
    # MAX's GET comment representation may omit the sender even when the
    # authenticated /updates response identifies a personal author. Preserve
    # that identity, but never trust a webhook's claimed actor as a fallback.
    if not sender.get("user_id") and trusted_event:
        sender = event_sender
    if sender.get("is_bot"):
        skipped("bot_sender")
        return
    author_is_fallback = not sender.get("user_id")
    if author_is_fallback:
        # A known but unverified webhook actor must not become an admin. Only
        # truly missing identity may use the explicitly requested default.
        if event_sender.get("user_id") or event_sender.get("is_bot"):
            skipped("missing_verified_sender")
            return
        user = _default_comment_admin()
        if not user:
            skipped("default_admin_unavailable_or_ambiguous")
            return
    else:
        user = users_repo.get_user_by_max_id(sender["user_id"])
    group = notification.group
    if not user or not can_respond_team(user, group.team_id):
        skipped("unlinked_or_unauthorized_sender")
        return
    body = (canonical.get("body") or {}).get("text")
    if not isinstance(body, str) or not body.strip() or len(body) > 4000:
        skipped("invalid_comment_text")
        return
    # A per-post lock prevents concurrent webhook/polling intake of the same
    # comment from creating two local comments, even after inbox retention.
    lock = "max:comment:" + hashlib.sha256(f"{key}:{post_id}:{mid}".encode()).hexdigest()
    owner = acquire_db_lock(lock, ttl_seconds=60)
    if not owner:
        raise RuntimeError("MAX comment is being imported")
    try:
        with db.atomic():
            if MaxCommentDelivery.select().where(
                MaxCommentDelivery.bot_key == key, MaxCommentDelivery.post_id == post_id,
                MaxCommentDelivery.external_comment_id == mid,
            ).exists():
                return
            comment = create_group_comment(
                group_id=group.id, body=body, user_id=user.id, source="max",
                author_is_fallback=author_is_fallback,
            )
            MaxCommentDelivery.create(
                comment=comment.id, notification=notification.id, direction="inbound",
                bot_key=key, post_id=post_id, chat_id=chat_id,
                external_comment_id=mid, status="delivered",
            )
            record_audit(
                "alert_group.comment", object_type="alert_group", object_id=group.id,
                team_id=group.team_id, user_id=None if author_is_fallback else user.id, transport="integration",
                data={
                    "comment_id": comment.id, "source": "max",
                    "author_is_fallback": author_is_fallback,
                    "system_author_id": user.id if author_is_fallback else None,
                },
            )
        logger.info("MAX comment imported", extra={"extra": {
            **diagnostic, "alert_group_id": group.id, "comment_id": comment.id,
            "sender_source": "default_admin" if author_is_fallback else (
                "canonical" if diagnostic["canonical_sender_present"] else "polling"
            ),
        }})
    finally:
        release_db_lock(lock, owner)


def process_comment_deliveries(limit=100):
    """Retry definite rejections only; ambiguous sends are not blindly replayed."""
    processed = 0
    now = utc_now()
    earlier = MaxCommentDelivery.alias()
    blocked = earlier.select(earlier.id).where(
        earlier.comment == MaxCommentDelivery.comment,
        earlier.notification == MaxCommentDelivery.notification,
        earlier.part < MaxCommentDelivery.part,
        (earlier.status == "sending") | ((earlier.status == "pending") & (earlier.retry_at > now)),
    )
    pending = MaxCommentDelivery.select().where(
        MaxCommentDelivery.direction == "outbound", MaxCommentDelivery.status == "pending",
        MaxCommentDelivery.retry_at <= now, ~fn.EXISTS(blocked),
    ).order_by(MaxCommentDelivery.id).limit(limit)
    for item in list(pending):
        lock = f"max:comment-delivery:{item.id}"
        owner = acquire_db_lock(lock, ttl_seconds=300)
        if not owner:
            continue
        try:
            item = MaxCommentDelivery.get_by_id(item.id)
            if item.status != "pending":
                continue
            notification = item.notification
            channel = notification.channel
            key = bot_key((channel.config or {}).get("bot_token", ""))
            if (not _matches(notification, channel, key) or item.bot_key != key
                    or item.post_id != notification.external_message_id
                    or item.chat_id != str(notification.external_channel_id) or item.comment.deleted):
                item.status = "cancelled"
                item.payload = None
                item.save()
                continue
            previous = list(MaxCommentDelivery.select().where(
                MaxCommentDelivery.comment == item.comment_id,
                MaxCommentDelivery.notification == item.notification_id,
                MaxCommentDelivery.part < item.part,
                MaxCommentDelivery.status != "delivered",
            ))
            if previous:
                if any(part.status in {"failed", "cancelled"} for part in previous):
                    item.status = "cancelled"
                    item.payload = None
                    item.save()
                continue
            # Mark before POST: a worker crash after provider acceptance must
            # leave an uncertain row, not a pending row that sends a duplicate.
            item.status = "sending"
            item.attempts += 1
            item.save()
            try:
                result = MaxClient(channel.config["bot_token"]).request(
                    "POST", f"/messages/{quote(item.post_id, safe='')}/comments",
                    params={"disable_link_preview": "true"}, body={"text": item.payload["text"]},
                )
                mid = ((result.get("message") or {}).get("body") or {}).get("mid")
                if not isinstance(mid, str) or not _MID.fullmatch(mid):
                    raise ValueError("MAX comment send response contains no valid ID")
                item.external_comment_id = mid
                item.status = "delivered"
                item.payload = None
                item.save()
                processed += 1
            except Exception as exc:
                # A 429 explicitly rejects the request. Network failures/5xx
                # may hide a successful send: require manual reconciliation.
                retry = isinstance(exc, MaxApiError) and exc.status_code == 429 and item.attempts < 5
                item.status = "pending" if retry else "failed"
                if retry:
                    item.retry_at = utc_now() + timedelta(seconds=exc.retry_after)
                item.save()
                logger.warning("MAX comment delivery failed", extra={"extra": {
                    "delivery_id": item.id, "error_type": type(exc).__name__,
                    "provider_error": exc.diagnostics if isinstance(exc, MaxApiError) else None,
                }})
        finally:
            release_db_lock(lock, owner)
    return processed

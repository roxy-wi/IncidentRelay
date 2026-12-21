"""One polling consumer per bot, and a durable inbox shared with webhooks."""

import logging
from datetime import timedelta

from app.db import database_proxy as db
from app.modules.common import utc_now
from app.modules.db import channels_repo
from app.modules.db.models import AlertGroup, MaxBotCursor, MaxBotUpdate
from app.notifiers.max.bot import answer_max_callback
from app.notifiers.max.client import MaxApiError, MaxClient, MaxResponseTooLarge, bot_key
from app.notifiers.max.comments import handle_comment
from app.notifiers.max.updates import enabled_max_channels, enqueue_update, handle_command, handle_max_callback, send_command_reply
from app.services.db_lock import acquire_db_lock, release_db_lock
from app.services.alerts.shelving import is_alert_group_shelved
from app.services.notifications.delivery import update_alert_messages

logger = logging.getLogger("oncall.max")
_backoff = {}
_page_limits = {}


def poll_max_channels_once(timeout=20):
    by_bot = {}
    for channel in enabled_max_channels():
        by_bot.setdefault(bot_key(channel.config["bot_token"]), []).append(channel)
    processed = 0
    for key, channels in by_bot.items():
        # Never silently remove an existing webhook. All channels sharing a
        # token must use the same transport; webhook takes precedence.
        if any(c.config.get("connection_mode", "polling") != "polling" for c in channels):
            continue
        if not any(c.config.get("polling_enabled", True) for c in channels):
            continue
        if _backoff.get(key, utc_now()) > utc_now():
            continue
        owner = acquire_db_lock(f"max:poll:{key}", ttl_seconds=timeout + 30)
        if not owner:
            continue
        limit = _page_limits.get(key, 100)
        try:
            cursor, _ = MaxBotCursor.get_or_create(bot_key=key)
            if cursor.paused_oversize:
                continue
            params = {"timeout": timeout, "limit": limit, "types": "message_callback,message_created,bot_started,comment_created"}
            if cursor.marker is not None:
                params["marker"] = cursor.marker
            result = MaxClient(channels[0].config["bot_token"]).request(
                "GET", "/updates", params=params, timeout=timeout + 5,
            )
            with db.atomic():
                for update in result.get("updates", []):
                    try:
                        enqueue_update(channels[0], update, ingestion_source="polling")
                    except ValueError:
                        logger.warning("Ignoring malformed MAX polling update")
                        continue
                    processed += 1
                if result.get("marker") is not None:
                    cursor.marker = int(result["marker"])
                    cursor.save()
            if len(result.get("updates", [])) < limit:
                _page_limits.pop(key, None)
        except Exception as exc:
            if isinstance(exc, MaxResponseTooLarge):
                if limit > 1:
                    # Retry the same marker under a fresh lease in the next cycle.
                    _page_limits[key] = max(1, limit // 2)
                    continue
                # The next marker is in the unread response; never guess it.
                cursor.paused_oversize = True
                cursor.save(only=[MaxBotCursor.paused_oversize])
                _page_limits.pop(key, None)
                logger.error("Single MAX update exceeds response limit; polling paused. "
                             "Resume with manage.py resume-max-polling %s", channels[0].id,
                             extra={"extra": {"channel_id": channels[0].id, "marker": cursor.marker}})
                continue
            retry = 300 if isinstance(exc, MaxApiError) and exc.status_code in {401, 403} else getattr(exc, "retry_after", 60)
            _backoff[key] = utc_now() + timedelta(seconds=retry)
            logger.warning("MAX polling suspended", extra={"extra": {
                "channel_id": channels[0].id, "error_type": type(exc).__name__, "retry_after": retry,
                "provider_error": exc.diagnostics if isinstance(exc, MaxApiError) else None,
            }})
        finally:
            release_db_lock(f"max:poll:{key}", owner)
    return processed


def _apply_callback(row, channel):
    """Commit the inbox claim, lifecycle mutation and pending edit together."""
    edit = {}

    def defer_edit(group, event_type):
        edit.update(group_id=group.id, status=group.status, event_type=event_type)

    with db.atomic():
        claimed = MaxBotUpdate.update(processed_at=utc_now(), payload={}).where(
            MaxBotUpdate.id == row.id, MaxBotUpdate.processed_at.is_null(),
        ).execute()
        if not claimed:
            return None
        answer = None
        trusted_poll = row.ingestion_source == "polling"
        if channel is not None and (trusted_poll or channel.id == row.channel_id):
            answer = handle_max_callback(
                channel, row.payload, trusted_poll=trusted_poll, message_updater=defer_edit,
            )
        if edit:
            MaxBotUpdate.update(reply_pending=True, payload=edit).where(MaxBotUpdate.id == row.id).execute()
    return answer, edit


def _current_card_event(group, edit):
    """Render the current state when another responder acted before a retry."""
    if group.status == "resolved":
        return "resolved"
    if is_alert_group_shelved(group):
        return "shelved"
    if edit["event_type"] == "unshelved" and group.status == edit["status"]:
        return "unshelved"
    if group.status == "acknowledged":
        return "acknowledged"
    return "update"


def _finish_card_edit(row_id, edit):
    """Complete only the pending provider edit, outside the action transaction."""
    group_id = edit["group_id"]
    lock = f"max:card:{group_id}"
    owner = acquire_db_lock(lock, ttl_seconds=300)
    if not owner:
        return
    try:
        group = AlertGroup.get_or_none(AlertGroup.id == group_id)
        if group and not group.merged_into_id:
            event = _current_card_event(group, edit)
            update_alert_messages(group, event_type=event, require_success=True)
            # A web action can commit while the provider request is in flight.
            current = AlertGroup.get_or_none(AlertGroup.id == group_id)
            if current and _current_card_event(current, edit) != event:
                return
        MaxBotUpdate.update(reply_pending=False, payload={}).where(MaxBotUpdate.id == row_id).execute()
    finally:
        release_db_lock(lock, owner)


def process_max_updates_once(limit=100):
    processed = 0
    pending = list(MaxBotUpdate.select().where(
        (MaxBotUpdate.processed_at.is_null() | MaxBotUpdate.reply_pending),
        MaxBotUpdate.retry_at <= utc_now(),
    ).order_by(MaxBotUpdate.id).limit(limit))
    for row in pending:
        name = f"max:update:{row.id}"
        owner = acquire_db_lock(name, ttl_seconds=300)
        if not owner:
            continue
        try:
            row = MaxBotUpdate.get_by_id(row.id)
            if row.processed_at:
                if row.reply_pending:
                    _finish_card_edit(row.id, row.payload)
                continue
            channel = channels_repo.get_channel(row.channel_id, include_deleted=True)
            if (channel.deleted or not channel.enabled or channel.channel_type != "max"
                    or bot_key((channel.config or {}).get("bot_token", "")) != row.bot_key):
                # The inbox is shared by bot, not by its original intake
                # channel. Another enabled channel may own this comment.
                channel = next((candidate for candidate in enabled_max_channels()
                                if bot_key(candidate.config["bot_token"]) == row.bot_key), None)
            answer = None
            edit = None
            if row.payload.get("update_type") == "message_callback":
                result = _apply_callback(row, channel)
                if result is None:
                    continue
                answer, edit = result
            else:
                if channel is not None:
                    if row.reply_pending:
                        send_command_reply(channel, row.payload)
                    elif row.payload.get("update_type") == "comment_created":
                        handle_comment(channel, row.payload, trusted_event=row.ingestion_source == "polling")
                    else:
                        handle_command(channel, row.payload, trusted_event=row.ingestion_source == "polling", inbox_id=row.id)
                row.processed_at = utc_now()
                row.payload = {}  # Do not retain private command/link payloads.
                row.reply_pending = False
                row.save(only=[MaxBotUpdate.processed_at, MaxBotUpdate.payload, MaxBotUpdate.reply_pending])
            processed += 1
            if answer:
                channel, callback_id, text, chat_id = answer
                try:
                    answer_max_callback(channel, callback_id, text, chat_id)
                except MaxApiError as exc:
                    # State is already committed: a failed toast must never
                    # rerun a successful lifecycle action.
                    logger.warning("MAX callback answer failed", extra={"extra": {
                        "provider_error": exc.diagnostics,
                    }})
            if edit:
                _finish_card_edit(row.id, edit)
        except Exception as exc:
            # A committed callback may now contain just an unfinished card edit.
            row = MaxBotUpdate.get_by_id(row.id)
            if row.processed_at and not row.reply_pending:
                logger.warning("MAX update already committed; follow-up failed", extra={"extra": {
                    "update_id": row.id, "error_type": type(exc).__name__,
                }})
                continue
            row.attempts += 1
            delay = min(300, 2 ** min(row.attempts, 8))
            if isinstance(exc, MaxApiError):
                delay = max(delay, exc.retry_after)
            row.retry_at = utc_now() + timedelta(seconds=delay)
            fields = [MaxBotUpdate.attempts, MaxBotUpdate.retry_at]
            # Re-fetching a comment is safe even after a prolonged MAX outage.
            retry_comment = (
                isinstance(exc, MaxApiError)
                and row.payload.get("update_type") == "comment_created"
                and (exc.status_code in {0, 408, 429} or 500 <= exc.status_code < 600
                     or (200 <= exc.status_code < 300 and exc.cause_type is not None))
            )
            if row.attempts >= 5 and not retry_comment and not row.processed_at:
                row.processed_at = utc_now()
                row.payload = {}
                row.reply_pending = False
                fields.extend([MaxBotUpdate.processed_at, MaxBotUpdate.payload, MaxBotUpdate.reply_pending])
            row.save(only=fields)
            logger.warning("MAX update failed", extra={"extra": {
                "update_id": row.id, "error_type": type(exc).__name__, "attempts": row.attempts,
                "provider_error": exc.diagnostics if isinstance(exc, MaxApiError) else None,
            }})
        finally:
            release_db_lock(name, owner)
    MaxBotUpdate.delete().where(
        MaxBotUpdate.processed_at < utc_now() - timedelta(days=7),
        MaxBotUpdate.reply_pending == False,
    ).execute()
    return processed

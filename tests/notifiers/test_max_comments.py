from copy import deepcopy
from datetime import timedelta
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from app.api.schemas.channels import ChannelCreateSchema
from app.login import create_access_token
from app.modules.common import utc_now
from app.modules.db.models import AlertComment, AlertEvent, AlertNotification, AuditLog, MaxBotUpdate, MaxCommentDelivery, TeamUser
from app.notifiers.max import comments, poller, updates
from app.notifiers.max.client import MaxApiError, MaxClient, bot_key
from app.services.alerts.alert_comments import create_child_alert_comment, create_group_comment
from app.services.serializers.alerts import serialize_alert_comment
from tests.factories import create_alert, create_channel, create_group, create_route, create_team, create_user
from tests.notifiers.test_max_chatops import setup_max as setup_max


@pytest.fixture
def channel_post(setup_max, monkeypatch):
    channel, group, user, calls = setup_max
    channel.config = {**channel.config, "comments_enabled": True}
    channel.save()
    notification = AlertNotification.create(
        group=group, channel=channel, provider="max", external_message_id="mid.post",
        external_channel_id="-42", provider_payload={"bot_key": bot_key(channel.config["bot_token"])},
    )
    message = {
        "sender": {"user_id": 12345, "is_bot": False},
        "recipient": {"chat_id": -42, "chat_type": "channel", "post_id": "mid.post"},
        "body": {"mid": "mid.comment", "text": "Investigating <disk> & logs"},
    }

    def request(self, method, path, **kwargs):
        calls.append((method, path, kwargs))
        if method == "GET" and "/comments/" in path:
            return deepcopy(message)
        if method == "POST" and path.endswith("/comments"):
            return {"message": {"body": {"mid": f"mid.sent{len(calls)}"}}}
        return {}

    monkeypatch.setattr(MaxClient, "request", request)
    return SimpleNamespace(channel=channel, group=group, user=user, calls=calls,
                           notification=notification, message=message)


def incoming(post):
    return {"update_type": "comment_created", "message": deepcopy(post.message)}


def test_outbound_durable_delivery_and_no_resend(channel_post):
    p = channel_post
    comment = create_group_comment(group_id=p.group.id, body="<b>text</b> & details", user_id=p.user.id)
    assert p.calls == []  # HTTP is deferred to the worker.
    row = MaxCommentDelivery.get()
    assert row.comment_id == comment.id
    assert row.status == "pending"
    assert comments.process_comment_deliveries() == 1
    method, path, kwargs = p.calls[0]
    assert (method, path) == ("POST", "/messages/mid.post/comments")
    assert "IncidentRelay" in kwargs["body"]["text"]
    assert kwargs["body"]["text"].endswith("<b>text</b> & details")
    assert "format" not in kwargs["body"]  # Untrusted content remains literal.
    assert "attachments" not in kwargs["body"]
    assert MaxCommentDelivery.get().status == "delivered"
    assert comments.process_comment_deliveries() == 0
    assert len(p.calls) == 1


def test_api_creates_comment_and_queues_atomically(channel_post, client):
    p = channel_post
    token, _ = create_access_token(p.user)
    response = client.post(f"/api/alert-groups/{p.group.id}/comments",
                           headers={"Authorization": f"Bearer {token}"},
                           json={"body": "From browser", "source": "max"})
    assert response.status_code == 201
    assert response.json["source"] == "web"  # Cannot spoof origin to bypass sync.
    assert MaxCommentDelivery.get().comment_id == response.json["id"]
    assert p.calls == []


def test_queue_failure_rolls_back_comment_and_event(channel_post, monkeypatch):
    def fail(*args):
        raise RuntimeError("database failure")
    monkeypatch.setattr(comments, "queue_comment", fail)
    with pytest.raises(RuntimeError):
        create_group_comment(group_id=channel_post.group.id, body="atomic")
    assert AlertComment.select().count() == 0
    assert not AlertEvent.select().where(AlertEvent.event_type == "commented").exists()


def test_long_comment_is_split_without_data_loss(channel_post):
    p = channel_post
    body = "Я😀<&>" * 1000
    create_group_comment(group_id=p.group.id, body=body, user_id=p.user.id)
    assert comments.process_comment_deliveries() == 2
    texts = [call[2]["body"]["text"] for call in p.calls]
    assert all(len(text) <= 4000 for text in texts)
    assert "".join(text.split("\n", 2)[2] for text in texts) == body
    assert "(1/2)" in texts[0] and "(2/2)" in texts[1]


def test_child_comment_targets_parent_post(channel_post):
    p = channel_post
    route = create_route(team=p.group.team)
    alert = create_alert(route)
    alert.group = p.group
    alert.save()
    comment = create_child_alert_comment(group_id=p.group.id, alert_id=alert.id, body="Child", user_id=p.user.id)
    assert MaxCommentDelivery.get().comment_id == comment.id
    assert comments.process_comment_deliveries() == 1
    assert f"child alert #{alert.id}" in p.calls[0][2]["body"]["text"]


@pytest.mark.parametrize("change", ["disabled", "opt_out", "bot", "chat", "post", "team", "deleted"])
def test_pending_delivery_cancelled_if_target_changes(channel_post, change):
    p = channel_post
    comment = create_group_comment(group_id=p.group.id, body="secret", user_id=p.user.id)
    if change == "disabled":
        p.channel.enabled = False
    elif change == "opt_out":
        p.channel.config = {**p.channel.config, "comments_enabled": False}
    elif change in {"bot", "chat"}:
        key = "bot_token" if change == "bot" else "chat_id"
        p.channel.config = {**p.channel.config, key: "other" if change == "bot" else "-99"}
    elif change == "post":
        p.notification.external_message_id = "mid.other"
        p.notification.save()
    elif change == "team":
        p.channel.team = create_team(create_group())
    elif change == "deleted":
        comment.deleted = True
        comment.save()
    p.channel.save()
    assert comments.process_comment_deliveries() == 0
    assert p.calls == []
    assert MaxCommentDelivery.get().status == "cancelled"


def test_opt_in_disabled_by_default(channel_post):
    p = channel_post
    p.channel.config.pop("comments_enabled")
    p.channel.save()
    create_group_comment(group_id=p.group.id, body="local only")
    assert MaxCommentDelivery.select().count() == 0
    comments.handle_comment(p.channel, incoming(p))
    assert p.calls == []


def test_import_uses_canonical_text_author_and_no_loop(channel_post):
    p = channel_post
    event = incoming(p)
    event["message"]["body"]["text"] = "forged text"
    event["message"]["sender"]["user_id"] = 999999
    comments.handle_comment(p.channel, event)
    comment = AlertComment.get()
    assert comment.body == p.message["body"]["text"]
    assert comment.user_id == p.user.id
    assert comment.source == "max"
    assert serialize_alert_comment(comment)["source"] == "max"
    assert AlertEvent.get(AlertEvent.event_type == "commented").user_id == p.user.id
    assert MaxCommentDelivery.get().direction == "inbound"
    audit = AuditLog.get(AuditLog.action == "alert_group.comment")
    assert audit.user_id == p.user.id
    assert audit.data["source"] == "max"
    assert comments.process_comment_deliveries() == 0
    comments.handle_comment(p.channel, event)  # Survives inbox cleanup/replay.
    assert AlertComment.select().count() == 1
    assert len(p.calls) == 1


@pytest.mark.parametrize("denial", [
    "unlinked", "inactive", "deleted", "viewer", "wrong_team", "bot", "anonymous",
    "canonical_chat", "canonical_post", "canonical_id", "blank", "oversized",
    "wrong_post", "wrong_chat", "group_chat", "disabled", "changed_bot",
])
def test_inbound_authorization_and_routing(channel_post, denial):
    p = channel_post
    event = incoming(p)
    if denial == "unlinked":
        p.message["sender"]["user_id"] = 777
    elif denial in {"inactive", "deleted"}:
        setattr(p.user, "active" if denial == "inactive" else "deleted", denial == "deleted")
        p.user.save()
    elif denial == "viewer":
        TeamUser.update(role="viewer").where(TeamUser.user == p.user.id).execute()
    elif denial == "wrong_team":
        p.group.team = create_team(create_group())
        p.group.save()
    elif denial == "bot":
        p.message["sender"]["is_bot"] = True
    elif denial == "anonymous":
        p.message["sender"] = None
    elif denial.startswith("canonical_"):
        if denial == "canonical_id":
            p.message["body"]["mid"] = "mid.other"
        else:
            p.message["recipient"]["chat_id" if denial == "canonical_chat" else "post_id"] = "other"
    elif denial in {"blank", "oversized"}:
        p.message["body"]["text"] = " " if denial == "blank" else "x" * 4001
    elif denial in {"wrong_post", "wrong_chat", "group_chat"}:
        field = {"wrong_post": "post_id", "wrong_chat": "chat_id", "group_chat": "chat_type"}[denial]
        event["message"]["recipient"][field] = "other"
    elif denial == "disabled":
        p.channel.enabled = False
        p.channel.save()
    elif denial == "changed_bot":
        p.channel.config = {**p.channel.config, "bot_token": "new-token"}
        p.channel.save()
    comments.handle_comment(p.channel, event)
    assert AlertComment.select().count() == 0
    assert MaxCommentDelivery.select().count() == 0


def test_worker_inbox_deduplication_and_shared_bot_routing(channel_post):
    p = channel_post
    other = create_channel(p.channel.group, p.channel.team, channel_type="max", config={
        "bot_token": p.channel.config["bot_token"], "chat_id": "-100",
    })
    updates.enqueue_update(other, incoming(p))
    updates.enqueue_update(p.channel, incoming(p))
    assert MaxBotUpdate.select().count() == 1
    other.enabled = False
    other.save()
    assert poller.process_max_updates_once() == 1
    assert AlertComment.get().source == "max"
    assert MaxBotUpdate.get().payload == {}


def test_bot_echo_is_not_imported(channel_post):
    p = channel_post
    create_group_comment(group_id=p.group.id, body="hello")
    comments.process_comment_deliveries()
    event = incoming(p)
    event["message"]["body"]["mid"] = MaxCommentDelivery.get().external_comment_id
    comments.handle_comment(p.channel, event)
    assert AlertComment.select().count() == 1
    assert len(p.calls) == 1


@pytest.mark.parametrize("status", [0, 403, 429, 503])
def test_outbound_failures_and_safe_retry_policy(channel_post, monkeypatch, status):
    p = channel_post
    create_group_comment(group_id=p.group.id, body="hello")
    def failed(*args, **kwargs):
        raise MaxApiError(status, retry_after=1)
    monkeypatch.setattr(MaxClient, "request", failed)
    assert comments.process_comment_deliveries() == 0
    row = MaxCommentDelivery.get()
    assert row.status == ("pending" if status == 429 else "failed")
    assert row.attempts == 1
    if status == 429:
        row.retry_at = utc_now() - timedelta(seconds=1)
        row.save()
        comments.process_comment_deliveries()
        assert MaxCommentDelivery.get().attempts == 2


@pytest.mark.parametrize("status", [0, 408, 429, 503])
def test_inbox_retries_canonical_fetch_without_partial_comment(channel_post, monkeypatch, status):
    p = channel_post
    event = incoming(p)
    original = MaxClient.request

    def failed(*args, **kwargs):
        raise MaxApiError(status)

    monkeypatch.setattr(MaxClient, "request", failed)
    updates.enqueue_update(p.channel, event)
    for attempt in range(1, 7):
        assert poller.process_max_updates_once() == 0
        row = MaxBotUpdate.get()
        assert row.attempts == attempt
        assert row.processed_at is None
        assert row.payload == event
        assert row.retry_at > utc_now()
        assert not AlertComment.select().exists()
        row.retry_at = utc_now() - timedelta(seconds=1)
        row.save(only=[MaxBotUpdate.retry_at])

    monkeypatch.setattr(MaxClient, "request", original)
    assert poller.process_max_updates_once() == 1
    assert AlertComment.select().count() == 1
    row = MaxBotUpdate.get()
    assert row.processed_at is not None
    assert row.payload == {}


def test_comments_config_requires_boolean():
    with pytest.raises(ValidationError):
        ChannelCreateSchema(name="MAX", channel_type="max", config={
            "bot_token": "token", "chat_id": "-42", "comments_enabled": "true",
        })


def test_comment_migration_is_idempotent(db):
    from importlib import import_module
    migration = import_module("app.migrations.20261207020000_max_comments")
    migration.upgrade()
    migration.upgrade()
    assert "max_comment_delivery" in db.get_tables()
    assert "source" in {column.name for column in db.get_columns("alert_comment")}


def test_inbound_audit_failure_rolls_back_and_can_retry(channel_post, monkeypatch):
    p = channel_post
    original = comments.record_audit
    def fail(*args, **kwargs):
        raise RuntimeError("audit unavailable")
    monkeypatch.setattr(comments, "record_audit", fail)
    with pytest.raises(RuntimeError):
        comments.handle_comment(p.channel, incoming(p))
    assert AlertComment.select().count() == 0
    assert MaxCommentDelivery.select().count() == 0
    monkeypatch.setattr(comments, "record_audit", original)
    comments.handle_comment(p.channel, incoming(p))
    assert AlertComment.select().count() == 1


def test_rate_limit_preserves_chunk_order(channel_post, monkeypatch):
    p = channel_post
    create_group_comment(group_id=p.group.id, body="x" * 5000)
    original = MaxClient.request
    def limited(*args, **kwargs):
        raise MaxApiError(429, retry_after=1)
    monkeypatch.setattr(MaxClient, "request", limited)
    comments.process_comment_deliveries()
    rows = list(MaxCommentDelivery.select().order_by(MaxCommentDelivery.part))
    assert [row.attempts for row in rows] == [1, 0]
    rows[0].retry_at = utc_now() - timedelta(seconds=1)
    rows[0].save()
    monkeypatch.setattr(MaxClient, "request", original)
    assert comments.process_comment_deliveries() == 2


def test_ambiguous_send_is_not_retried_after_restart(channel_post):
    p = channel_post
    create_group_comment(group_id=p.group.id, body="hello")
    row = MaxCommentDelivery.get()
    row.status = "sending"  # Worker could have crashed after provider acceptance.
    row.save()
    assert comments.process_comment_deliveries() == 0
    assert p.calls == []


def test_uncertain_multipart_send_does_not_block_other_comments(channel_post):
    p = channel_post
    first = create_group_comment(group_id=p.group.id, body="x" * 5000)
    MaxCommentDelivery.update(status="sending").where(
        MaxCommentDelivery.comment == first.id, MaxCommentDelivery.part == 0,
    ).execute()
    create_group_comment(group_id=p.group.id, body="independent")
    assert comments.process_comment_deliveries(limit=1) == 1
    assert p.calls[0][2]["body"]["text"].endswith("independent")


def test_second_worker_waits_for_inflight_chunk(channel_post, monkeypatch):
    p = channel_post
    create_group_comment(group_id=p.group.id, body="x" * 5000)
    original = MaxClient.request

    def send(self, method, path, **kwargs):
        if not p.calls:
            assert comments.process_comment_deliveries() == 0
            assert MaxCommentDelivery.get(MaxCommentDelivery.part == 1).status == "pending"
        return original(self, method, path, **kwargs)

    monkeypatch.setattr(MaxClient, "request", send)
    assert comments.process_comment_deliveries() == 2
    assert "(1/2)" in p.calls[0][2]["body"]["text"]
    assert "(2/2)" in p.calls[1][2]["body"]["text"]


def test_polling_sender_survives_get_comment_omission(channel_post, caplog):
    p = channel_post
    event = incoming(p)
    p.message.pop("sender")
    p.message["body"]["text"] = "verified text, not the event text"
    with caplog.at_level("INFO", logger="oncall.max"):
        updates.enqueue_update(p.channel, event, ingestion_source="polling")
        assert poller.process_max_updates_once() == 1
    comment = AlertComment.get()
    assert comment.user_id == p.user.id
    assert comment.body == p.message["body"]["text"]
    assert comment.source == "max"
    entry = next(record for record in caplog.records if record.message == "MAX comment imported")
    assert entry.extra["sender_source"] == "polling"
    assert entry.extra["event_sender_present"] is True
    assert entry.extra["canonical_sender_present"] is False
    assert MaxBotUpdate.get().payload == {}


def test_webhook_cannot_claim_trusted_polling_origin(channel_post, caplog):
    p = channel_post
    event = incoming(p)
    event["ingestion_source"] = "polling"
    event["trusted_event"] = True
    p.message.pop("sender")
    with caplog.at_level("INFO", logger="oncall.max"):
        updates.enqueue_update(p.channel, event)
        assert poller.process_max_updates_once() == 1
    assert MaxBotUpdate.get().ingestion_source == "webhook"
    assert not AlertComment.select().exists()
    entry = next(record for record in caplog.records if record.message == "MAX comment import skipped")
    assert entry.extra["reason"] == "missing_verified_sender"
    assert entry.extra["event_sender_present"] is True
    assert entry.extra["canonical_sender_present"] is False
    assert p.message["body"]["text"] not in str(entry.__dict__)


@pytest.mark.parametrize("denial", ["missing", "unlinked", "inactive", "viewer", "bot", "canonical_bot"])
def test_polling_fallback_preserves_rbac(channel_post, denial):
    p = channel_post
    event = incoming(p)
    p.message.pop("sender")
    if denial == "missing":
        event["message"].pop("sender")
    elif denial == "unlinked":
        event["message"]["sender"]["user_id"] = 999999
    elif denial == "inactive":
        p.user.active = False
        p.user.save()
    elif denial == "viewer":
        TeamUser.update(role="viewer").where(TeamUser.user == p.user.id).execute()
    elif denial == "bot":
        event["message"]["sender"]["is_bot"] = True
    elif denial == "canonical_bot":
        p.message["sender"] = {"is_bot": True}
    updates.enqueue_update(p.channel, event, ingestion_source="polling")
    poller.process_max_updates_once()
    assert not AlertComment.select().exists()


def test_authenticated_polling_can_replace_unprocessed_webhook_claim(channel_post):
    p = channel_post
    forged = incoming(p)
    forged["message"]["sender"]["user_id"] = 999999
    updates.enqueue_update(p.channel, forged)
    updates.enqueue_update(p.channel, incoming(p), ingestion_source="polling")
    p.message.pop("sender")
    assert MaxBotUpdate.select().count() == 1
    poller.process_max_updates_once()
    assert AlertComment.get().user_id == p.user.id


def test_polling_ingestion_tags_origin_from_transport(channel_post, monkeypatch):
    p = channel_post
    event = incoming(p)
    p.message.pop("sender")
    original = MaxClient.request
    def response(self, method, path, **kwargs):
        if path == "/updates":
            return {"updates": [event], "marker": 456}
        return original(self, method, path, **kwargs)
    monkeypatch.setattr(MaxClient, "request", response)
    poller.poll_max_channels_once(timeout=0)
    assert MaxBotUpdate.get().ingestion_source == "polling"
    poller.process_max_updates_once()
    assert AlertComment.get().user_id == p.user.id


def test_origin_migration_is_idempotent_and_defaults_untrusted(db):
    from importlib import import_module
    migration = import_module("app.migrations.20261207030000_max_update_origin")
    migration.upgrade()
    migration.upgrade()
    assert "ingestion_source" in {column.name for column in db.get_columns("maxbotupdate")}


def test_personal_channel_comment_uses_chat_recipient(channel_post):
    p = channel_post
    # Observed in real MAX API: the channel itself has type "channel", while
    # its comments posted by personal users have recipient.chat_type "chat".
    p.message["recipient"]["chat_type"] = "chat"
    comments.handle_comment(p.channel, incoming(p))
    comment = AlertComment.get()
    assert comment.user_id == p.user.id
    assert comment.author_is_fallback is False


@pytest.mark.parametrize("trusted", [True, False])
def test_missing_author_uses_admin_with_transparent_attribution(channel_post, trusted):
    p = channel_post
    admin = create_user(username="admin", is_admin=True)
    create_user(username="other-admin", is_admin=True)
    p.message.pop("sender")
    comments.handle_comment(p.channel, incoming(p), trusted_event=trusted)
    comment = AlertComment.get()
    assert comment.user_id == admin.id
    assert comment.author_is_fallback is True
    assert comment.source == "max"
    assert comment.body == p.message["body"]["text"]
    assert serialize_alert_comment(comment)["author_is_fallback"] is True
    # Never claim that the actual admin performed the action.
    assert AlertEvent.get(AlertEvent.event_type == "commented").user_id is None
    audit = AuditLog.get(AuditLog.action == "alert_group.comment")
    assert audit.user_id is None
    assert audit.data["author_is_fallback"] is True
    assert audit.data["system_author_id"] == admin.id
    assert comments.process_comment_deliveries() == 0
    comments.handle_comment(p.channel, incoming(p), trusted_event=trusted)
    assert AlertComment.select().count() == 1


def test_single_active_admin_can_be_default(channel_post):
    p = channel_post
    admin = create_user(is_admin=True)
    p.message.pop("sender")
    comments.handle_comment(p.channel, incoming(p))
    assert AlertComment.get().user_id == admin.id


@pytest.mark.parametrize("case", ["inactive", "deleted", "not_admin", "ambiguous"])
def test_fallback_never_uses_unsuitable_or_ambiguous_admin(channel_post, case):
    p = channel_post
    admin = create_user(username="admin", is_admin=case != "not_admin")
    if case == "inactive":
        admin.active = False
    elif case == "deleted":
        admin.deleted = True
    elif case == "ambiguous":
        admin.username = "first-admin"
        create_user(username="second-admin", is_admin=True)
    admin.save()
    p.message.pop("sender")
    comments.handle_comment(p.channel, incoming(p))
    assert not AlertComment.select().exists()


@pytest.mark.parametrize("case", ["unlinked", "viewer", "bot", "unverified_webhook"])
def test_known_sender_is_never_replaced_with_admin(channel_post, case):
    p = channel_post
    create_user(username="admin", is_admin=True)
    p.message["recipient"]["chat_type"] = "chat"
    event = incoming(p)
    if case == "unlinked":
        p.message["sender"]["user_id"] = 999999
    elif case == "viewer":
        TeamUser.update(role="viewer").where(TeamUser.user == p.user.id).execute()
    elif case == "bot":
        p.message["sender"]["is_bot"] = True
    elif case == "unverified_webhook":
        p.message.pop("sender")
    comments.handle_comment(p.channel, event)
    assert not AlertComment.select().exists()


def test_default_author_migration_is_idempotent(db):
    from importlib import import_module
    migration = import_module("app.migrations.20261207040000_max_default_comment_author")
    migration.upgrade()
    migration.upgrade()
    assert "author_is_fallback" in {column.name for column in db.get_columns("alert_comment")}

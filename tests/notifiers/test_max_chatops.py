from datetime import timedelta
from types import SimpleNamespace

import pytest
import yaml
from pydantic import ValidationError

from app.api.schemas.channels import ChannelCreateSchema, ChannelUpdateSchema
from app.modules.common import utc_now
from app.modules.db.models import AlertGroup, AlertNotification, AuditLog, MaxBotCursor, MaxBotUpdate, User
from app.notifiers.max import client as max_client, poller, updates
from app.notifiers.max.actions import build_max_action_data, parse_max_action_data
from app.notifiers.max.notifier import MaxNotifier
from app.notifiers.max.templates import format_max_alert_message
from app.services.channel_config import CHANNEL_SECRET_PLACEHOLDER, mask_channel_config, merge_channel_config_secrets
from tests.factories import add_user_to_team, create_channel, create_group, create_team, create_user


@pytest.fixture
def setup_max(db, monkeypatch):
    group = create_group()
    team = create_team(group)
    user = create_user(group=group)
    user.max_user_verified = True
    user.max_user_id = "12345"
    user.save()
    add_user_to_team(team, user, role="responder")
    channel = create_channel(group, team, channel_type="max", config={
        "bot_token": "max-test-token", "chat_id": "-42", "connection_mode": "polling",
    })
    from app.services.alerts.group_state import create_alert_group
    alert = create_alert_group(team=team.id, title="MAX test", message="Something broke", status="firing", source="test", group_key="max-test")
    calls = []

    def request(self, method, path, **kwargs):
        calls.append((method, path, kwargs))
        return {"message": {"body": {"mid": "mid.123"}, "recipient": {"chat_id": -42}}}

    monkeypatch.setattr(max_client.MaxClient, "request", request)
    poller._backoff.clear()
    return channel, alert, user, calls


def callback(channel, alert, action="ack", user_id=12345, chat_id=-42, callback_id="cb1"):
    return {
        "update_type": "message_callback",
        "callback": {"callback_id": callback_id, "user": {"user_id": user_id, "is_bot": False},
                     "payload": build_max_action_data(action, alert.id, channel.id)},
        "message": {"recipient": {"chat_id": chat_id, "chat_type": "chat"},
                    "body": {"mid": "mid.123"}},
    }


@pytest.mark.parametrize("action", ["ack", "resolve", "s1h", "uns"])
def test_signed_actions(action):
    value = build_max_action_data(action, 11, 22)
    assert parse_max_action_data(value)["channel_id"] == 22
    assert parse_max_action_data(value + "0") is None
    assert parse_max_action_data(value.replace(":11:", ":12:")) is None
    assert parse_max_action_data(value.replace("irmax:", "ir:")) is None


@pytest.mark.parametrize("value", [None, {}, "irmax:ack:x:1:sig", "x" * 1000, "irmax:ack:0:1:sig"])
def test_malformed_actions(value):
    assert parse_max_action_data(value) is None


def test_schema_and_secrets():
    config = {"bot_token": "opaque-token", "chat_id": "-42", "connection_mode": "webhook", "webhook_secret": "x" * 32}
    payload = ChannelCreateSchema(name="MAX", channel_type="max", config=config)
    masked = mask_channel_config("max", payload.config)
    assert masked["bot_token"] == CHANNEL_SECRET_PLACEHOLDER
    assert masked["webhook_secret"] == CHANNEL_SECRET_PLACEHOLDER
    assert merge_channel_config_secrets("max", masked, "max", config) == config
    assert ChannelUpdateSchema(name="MAX", channel_type="max", config=masked)
    with pytest.raises(ValidationError):
        ChannelCreateSchema(name="MAX", channel_type="max", config=masked)


@pytest.mark.parametrize("config", [
    {}, {"bot_token": "token", "chat_id": "chat-name"},
    {"bot_token": "token", "chat_id": "0"},
    {"bot_token": "token", "chat_id": "42", "connection_mode": "http"},
    {"bot_token": "token", "chat_id": "42", "actions_enabled": "false"},
    {"bot_token": "token", "chat_id": "42", "connection_mode": "webhook", "webhook_secret": "short"},
])
def test_invalid_channel_config(config):
    with pytest.raises(ValidationError):
        ChannelCreateSchema(name="MAX", channel_type="max", config=config)


def test_send_edit_and_keyboard(setup_max):
    channel, alert, _, calls = setup_max
    result = MaxNotifier().send(channel, alert, "ignored")
    assert result["external_message_id"] == "mid.123"
    assert result["provider"] == "max"
    assert calls[0][2]["params"]["disable_link_preview"] == "true"
    assert calls[0][2]["body"]["format"] == "html"
    assert "<b>" in calls[0][2]["body"]["text"]
    rows = calls[0][2]["body"]["attachments"][0]["payload"]["buttons"]
    assert parse_max_action_data(rows[0][0]["payload"])["action"] == "acknowledge"
    alert.status = "resolved"
    delivery = SimpleNamespace(**result)
    MaxNotifier().update(channel, alert, "ignored", delivery)
    assert calls[-1][0:2] == ("PUT", "/messages")
    assert calls[-1][2]["params"] == {"message_id": "mid.123"}
    assert calls[-1][2]["body"]["format"] == "html"
    assert "<b>RESOLVED" in calls[-1][2]["body"]["text"]
    for attachment in calls[-1][2]["body"]["attachments"]:
        assert all(button["type"] == "link" for row in attachment["payload"]["buttons"] for button in row)


def test_personal_delivery_id_cannot_perform_chatops(setup_max):
    channel, alert, user, _ = setup_max
    user.max_user_verified = None
    user.max_user_id = "67890"
    user.save()
    answer = updates.handle_max_callback(channel, callback(channel, alert, user_id=67890))
    assert "not linked" in answer[2]
    assert AlertGroup.get_by_id(alert.id).status == "firing"


def test_resolve_explains_required_classification(setup_max):
    from app.services.alerts.review_policy import ClassificationRequired

    channel, alert, _, _ = setup_max
    team = channel.team
    team.classification_policy = "required_before_manual_close"
    team.save()
    answer = updates.handle_max_callback(channel, callback(channel, alert, action="resolve"))
    assert answer[2] == ClassificationRequired.user_message
    assert AlertGroup.get_by_id(alert.id).status == "firing"


def test_message_is_bounded_escaped_html(setup_max):
    _, alert, _, _ = setup_max
    alert.title = "<b>" + "А" * 10000
    alert.message = "<script>" + "Я" * 10000
    text = format_max_alert_message(alert)
    assert len(text) <= 4000
    assert "Alert ID: #" in text
    assert "&lt;script&gt;" in text
    assert "&lt;b&gt;" in text
    assert "<script>" not in text


@pytest.mark.parametrize("action,status", [("ack", "acknowledged"), ("resolve", "resolved")])
def test_callback_lifecycle_and_audit(setup_max, action, status):
    channel, alert, user, _ = setup_max
    result = updates.handle_max_callback(channel, callback(channel, alert, action))
    assert result[2] == f"Alert #{alert.id}: {'acknowledge' if action == 'ack' else action}"
    assert AlertGroup.get_by_id(alert.id).status == status
    audit = AuditLog.select().where(AuditLog.object_id == alert.id, AuditLog.user == user.id).first()
    assert audit.data["source"] == "max"


def test_shelve_unshelve(setup_max):
    channel, alert, _, _ = setup_max
    updates.handle_max_callback(channel, callback(channel, alert, "s1h"))
    assert updates.get_active_shelve(AlertGroup.get_by_id(alert.id))
    updates.handle_max_callback(channel, callback(channel, alert, "uns"))
    assert not updates.get_active_shelve(AlertGroup.get_by_id(alert.id))


def test_worker_restart_cannot_replay_shelve_after_unshelve(setup_max, monkeypatch):
    channel, alert, _, calls = setup_max
    store_max_message(channel, alert)
    shelve = callback(channel, alert, "s1h")
    updates.enqueue_update(channel, shelve)
    handle_callback = poller.handle_max_callback

    def stop_after_action(*args, **kwargs):
        handle_callback(*args, **kwargs)
        assert updates.get_active_shelve(alert)
        raise SystemExit

    with monkeypatch.context() as patch:
        patch.setattr(poller, "handle_max_callback", stop_after_action)
        with pytest.raises(SystemExit):
            poller.process_max_updates_once()

    assert MaxBotUpdate.get().processed_at is None
    assert not updates.get_active_shelve(alert)
    assert calls == []
    assert poller.process_max_updates_once() == 1
    assert updates.get_active_shelve(alert)

    updates.enqueue_update(channel, callback(channel, alert, "uns", callback_id="cb2"))
    assert poller.process_max_updates_once() == 1
    updates.enqueue_update(channel, shelve)
    assert poller.process_max_updates_once() == 0
    assert not updates.get_active_shelve(alert)


def store_max_message(channel, alert):
    """Make the original notification editable by the normal MAX delivery path."""
    AlertNotification.create(
        group=alert, channel=channel, provider="max", external_message_id="mid.123",
        external_channel_id="-42", provider_payload={"bot_key": max_client.bot_key(channel.config["bot_token"])},
    )


@pytest.mark.parametrize("action", ["ack", "resolve", "s1h", "uns"])
def test_worker_contacts_provider_only_after_commit(setup_max, db, monkeypatch, action):
    channel, alert, _, _ = setup_max
    if action == "uns":
        updates.handle_max_callback(channel, callback(channel, alert, "s1h"))
    store_max_message(channel, alert)
    observed = []

    def request(self, method, path, **kwargs):
        observed.append((method, path, db.in_transaction(), MaxBotUpdate.get().processed_at is not None))
        return {}

    monkeypatch.setattr(max_client.MaxClient, "request", request)
    updates.enqueue_update(channel, callback(channel, alert, action))
    assert poller.process_max_updates_once() == 1
    assert sorted(observed) == [("POST", "/answers", False, True), ("PUT", "/messages", False, True)]
    row = MaxBotUpdate.get()
    assert not row.reply_pending and row.payload == {}


def test_interrupted_card_edit_resumes_without_replaying_action(setup_max, monkeypatch):
    channel, alert, user, calls = setup_max
    store_max_message(channel, alert)
    event = callback(channel, alert, "s1h")
    updates.enqueue_update(channel, event)

    def stop_after_commit(*args, **kwargs):
        raise SystemExit

    with monkeypatch.context() as patch:
        patch.setattr(poller, "_finish_card_edit", stop_after_commit)
        with pytest.raises(SystemExit):
            poller.process_max_updates_once()
    row = MaxBotUpdate.get()
    assert row.processed_at and row.reply_pending
    assert updates.get_active_shelve(alert)
    updates.unshelve_alert_group(alert.id, user_id=user.id, source="web")
    calls.clear()
    updates.enqueue_update(channel, event, ingestion_source="polling")
    poller.process_max_updates_once()
    assert not updates.get_active_shelve(alert)
    assert len(calls) == 1 and calls[0][:2] == ("PUT", "/messages")
    assert "<b>SHELVED" not in calls[0][2]["body"]["text"]
    row = MaxBotUpdate.get()
    assert not row.reply_pending and row.payload == {}


def test_failed_card_edit_retries_after_outage(setup_max, monkeypatch):
    channel, alert, _, calls = setup_max
    store_max_message(channel, alert)
    updates.enqueue_update(channel, callback(channel, alert, "ack"))

    def offline(self, method, path, **kwargs):
        if method == "PUT":
            raise max_client.MaxApiError(503)
        return {}

    with monkeypatch.context() as patch:
        patch.setattr(max_client.MaxClient, "request", offline)
        for attempt in range(1, 7):
            poller.process_max_updates_once()
            row = MaxBotUpdate.get()
            assert row.processed_at and row.reply_pending and row.attempts == attempt
            assert row.retry_at > utc_now()
            MaxBotUpdate.update(retry_at=utc_now() - timedelta(seconds=1)).execute()
    poller.process_max_updates_once()
    assert not MaxBotUpdate.get().reply_pending
    assert [call[:2] for call in calls] == [("PUT", "/messages")]
    assert AuditLog.select().where(AuditLog.action == "alert_group.ack").count() == 1


def test_newer_web_action_wins_during_provider_edit(setup_max, monkeypatch):
    channel, alert, user, _ = setup_max
    store_max_message(channel, alert)
    edits = []

    def request(self, method, path, **kwargs):
        if method == "PUT":
            edits.append(kwargs["body"]["text"])
            if len(edits) == 1:
                updates.unshelve_alert_group(alert.id, user_id=user.id, source="web", update_messages=False)
        return {}

    monkeypatch.setattr(max_client.MaxClient, "request", request)
    updates.enqueue_update(channel, callback(channel, alert, "s1h"))
    poller.process_max_updates_once()
    assert MaxBotUpdate.get().reply_pending
    poller.process_max_updates_once()
    assert not MaxBotUpdate.get().reply_pending
    assert len(edits) == 2 and "<b>SHELVED" in edits[0] and "<b>SHELVED" not in edits[1]


@pytest.mark.parametrize("denial", ["unlinked", "inactive", "wrong_chat", "wrong_team", "disabled", "viewer", "wrong_bot", "deleted"])
def test_unauthorized_callback_does_not_mutate(setup_max, denial):
    channel, alert, user, _ = setup_max
    update = callback(channel, alert)
    if denial == "unlinked":
        update["callback"]["user"]["user_id"] = 999
    elif denial in {"inactive", "deleted"}:
        setattr(user, "active" if denial == "inactive" else "deleted", False if denial == "inactive" else True)
        user.save()
    elif denial == "wrong_chat":
        update["message"]["recipient"]["chat_id"] = -999
    elif denial == "wrong_team":
        alert.team = create_team(create_group())
        alert.save()
    elif denial == "disabled":
        channel.config = {**channel.config, "actions_enabled": False}
        channel.save()
    elif denial == "viewer":
        from app.modules.db.models import TeamUser
        TeamUser.update(role="viewer").where(TeamUser.user == user.id).execute()
    elif denial == "wrong_bot":
        channel = SimpleNamespace(id=999, config={"bot_token": "different-token"})
    result = updates.handle_max_callback(channel, update, trusted_poll=True)
    assert result is not None
    assert AlertGroup.get_by_id(alert.id).status == "firing"


def test_webhook_auth_and_durable_deduplication(setup_max, client):
    channel, alert, _, calls = setup_max
    channel.config = {**channel.config, "connection_mode": "webhook", "webhook_secret": "s" * 32}
    channel.save()
    path = f"/api/integrations/max/{channel.id}"
    payload = callback(channel, alert)
    assert client.post(path, json=payload).status_code == 403
    headers = {"X-Max-Bot-Api-Secret": "s" * 32}
    assert client.post(path, headers=headers, json=payload).status_code == 200
    assert client.post(path, headers=headers, json=payload).status_code == 200
    assert MaxBotUpdate.select().count() == 1
    assert AlertGroup.get_by_id(alert.id).status == "firing"
    assert calls == []
    assert poller.process_max_updates_once() == 1
    assert poller.process_max_updates_once() == 0
    assert AlertGroup.get_by_id(alert.id).status == "acknowledged"
    assert calls[-1][1] == "/answers"
    assert MaxBotUpdate.get().payload == {}


def test_polling_shared_bot_and_persistent_marker(setup_max, monkeypatch):
    channel, alert, _, _ = setup_max
    create_channel(channel.group, channel.team, channel_type="max", config=channel.config)
    requests = []

    def request(self, method, path, **kwargs):
        requests.append(kwargs)
        return {"updates": [callback(channel, alert)], "marker": 123}

    monkeypatch.setattr(max_client.MaxClient, "request", request)
    poller.poll_max_channels_once(timeout=0)
    assert len(requests) == 1
    assert MaxBotCursor.get().marker == 123
    poller.poll_max_channels_once(timeout=0)
    assert requests[-1]["params"]["marker"] == 123
    assert MaxBotUpdate.select().count() == 1


def test_webhook_mode_not_polled(setup_max):
    channel, _, _, calls = setup_max
    channel.config = {**channel.config, "connection_mode": "webhook"}
    channel.save()
    assert poller.poll_max_channels_once(timeout=0) == 0
    assert calls == []


def test_link_is_private_expiring_and_single_use(setup_max, client, auth_headers, admin_user):
    channel, _, _, calls = setup_max
    response = client.post("/api/profile/max-link", headers=auth_headers)
    command = response.json["command"]
    update = {"update_type": "message_created", "message": {
        "sender": {"user_id": 54321, "is_bot": False},
        "recipient": {"chat_id": 77, "chat_type": "chat"}, "body": {"text": command},
    }}
    updates.handle_command(channel, update, trusted_event=True)
    assert User.get_by_id(admin_user.id).max_user_id is None
    update["message"]["recipient"]["chat_type"] = "dialog"
    updates.handle_command(channel, update, trusted_event=True)
    assert User.get_by_id(admin_user.id).max_user_id == "54321"
    profile = client.get("/api/profile", headers=auth_headers).json
    assert profile["max_user_id"] == "54321" and profile["max_user_verified"] is True
    assert "max_chatops_user_id" not in profile
    update["message"]["sender"]["user_id"] = 888
    updates.handle_command(channel, update, trusted_event=True)
    assert User.get_by_id(admin_user.id).max_user_id == "54321"
    assert "Invalid" in calls[-1][2]["body"]["text"]
    assert client.delete("/api/profile/max-link", headers=auth_headers).status_code == 200
    assert User.get_by_id(admin_user.id).max_user_id is None
    assert client.get("/api/profile", headers=auth_headers).json["max_user_verified"] is False
    code = updates.create_link_token(admin_user)
    User.update(max_link_expires_at=utc_now() - timedelta(seconds=1)).where(User.id == admin_user.id).execute()
    assert not updates._consume_link_token(code, 888)


@pytest.mark.parametrize("canonical_case", ["private", "different_text", "shared", "different_chat", "bot", "missing"])
@pytest.mark.parametrize("chat_id", [77, None])
def test_webhook_link_requires_provider_confirmed_private_command(setup_max, admin_user, monkeypatch, canonical_case, chat_id):
    channel, _, _, _ = setup_max
    text = "/link " + updates.create_link_token(admin_user)
    message = {"body": {"mid": "mid.verified", "text": text},
               "recipient": {"chat_id": chat_id, "chat_type": "dialog"}, "sender": {"user_id": 999}}
    canonical = {
        "body": {"mid": "mid.verified", "text": "/help" if canonical_case == "different_text" else text},
        "recipient": {"chat_id": 78 if canonical_case == "different_chat" else chat_id,
                      "chat_type": "chat" if canonical_case == "shared" else "dialog"},
        "sender": {"user_id": 54321, "is_bot": canonical_case == "bot"},
    }
    destinations = []

    def request(self, method, path, **kwargs):
        if method == "GET":
            assert path == "/messages/mid.verified"
            if canonical_case == "missing":
                raise max_client.MaxApiError(404)
            return canonical
        destinations.append(kwargs["params"])
        return {}

    monkeypatch.setattr(max_client.MaxClient, "request", request)
    updates.enqueue_update(channel, {"update_type": "message_created", "message": message, "trusted_event": True})
    assert poller.process_max_updates_once() == 1
    user = User.get_by_id(admin_user.id)
    assert user.max_user_id == ("54321" if canonical_case == "private" else None)
    assert bool(user.max_link_token_hash) == (canonical_case != "private")
    expected = {"user_id": 54321} if chat_id is None else {"chat_id": chat_id}
    assert destinations == ([expected] if canonical_case == "private" else [])


def test_webhook_bot_started_does_not_consume_link_code(setup_max, admin_user):
    channel, _, _, _ = setup_max
    updates.enqueue_update(channel, {"update_type": "bot_started", "chat_id": 77, "user": {"user_id": 999},
                                     "payload": updates.create_link_token(admin_user)})
    assert poller.process_max_updates_once() == 1
    user = User.get_by_id(admin_user.id)
    assert user.max_user_id is None and user.max_link_token_hash


def test_identity_cannot_be_spoofed_via_profile(client, auth_headers):
    assert client.put("/api/profile", headers=auth_headers, json={"max_user_id": "54321"}).status_code == 400


@pytest.mark.parametrize("chat_id", [77, None])
def test_link_reply_retry_preserves_committed_result(setup_max, admin_user, monkeypatch, chat_id):
    channel, _, _, _ = setup_max
    command = "/link " + updates.create_link_token(admin_user)
    updates.enqueue_update(channel, {"update_type": "message_created", "message": {
        "sender": {"user_id": 54321}, "recipient": {"chat_id": chat_id, "chat_type": "dialog"},
        "body": {"text": command},
    }}, ingestion_source="polling")
    replies = []

    def send(self, method, path, **kwargs):
        assert kwargs["params"] == ({"user_id": 54321} if chat_id is None else {"chat_id": chat_id})
        replies.append(kwargs["body"]["text"])
        if len(replies) == 1:
            raise max_client.MaxApiError(429, retry_after=1)
        return {}

    monkeypatch.setattr(max_client.MaxClient, "request", send)
    assert poller.process_max_updates_once() == 0
    assert User.get_by_id(admin_user.id).max_user_id == "54321"
    row = MaxBotUpdate.get()
    assert row.reply_pending and command not in str(row.payload)
    MaxBotUpdate.update(retry_at=utc_now()).where(MaxBotUpdate.id == row.id).execute()
    assert poller.process_max_updates_once() == 1
    assert replies == ["MAX account linked to IncidentRelay."] * 2
    assert MaxBotUpdate.get().payload == {}


@pytest.mark.parametrize("source,deleted,expected", [
    ("webhook", False, "firing"), ("webhook", True, "firing"),
    ("polling", False, "acknowledged"), ("polling", True, "acknowledged"),
])
def test_shared_bot_callback_respects_intake_provenance(setup_max, source, deleted, expected):
    from app.modules.db import channels_repo

    target, alert, _, _ = setup_max
    group = create_group()
    intake = create_channel(group, create_team(group), channel_type="max", config=target.config)
    event = callback(target, alert)
    updates.enqueue_update(intake, event, ingestion_source=source)
    if source == "webhook":
        assert not MaxBotUpdate.select().exists()
        # Pre-upgrade inbox rows must obey the same boundary at dispatch.
        MaxBotUpdate.create(event_key="legacy", channel=intake, payload=event,
                            bot_key=max_client.bot_key(intake.config["bot_token"]))
    if deleted:
        channels_repo.soft_delete_channel(intake.id)
    assert poller.process_max_updates_once() == 1
    assert AlertGroup.get_by_id(alert.id).status == expected


def test_large_poll_page_retries_same_marker_with_smaller_limit(setup_max, monkeypatch):
    channel, alert, _, _ = setup_max
    MaxBotCursor.create(bot_key=max_client.bot_key(channel.config["bot_token"]), marker=321)
    params = []

    def request(self, method, path, **kwargs):
        params.append(kwargs["params"])
        if len(params) == 1:
            raise max_client.MaxResponseTooLarge(200)
        return {"updates": [callback(channel, alert)], "marker": 322}

    monkeypatch.setattr(max_client.MaxClient, "request", request)
    assert poller.poll_max_channels_once(timeout=0) == 0
    assert MaxBotCursor.get().marker == 321
    assert poller.poll_max_channels_once(timeout=0) == 1
    assert [p["marker"] for p in params] == [321, 321]
    assert params[1]["limit"] < params[0]["limit"]
    assert MaxBotCursor.get().marker == 322


@pytest.mark.parametrize("latest", [False, True])
def test_single_oversize_pauses_until_operator_resumes(setup_max, monkeypatch, latest, caplog):
    from manage import cmd_resume_max_polling

    channel, alert, _, _ = setup_max
    key = max_client.bot_key(channel.config["bot_token"])
    MaxBotCursor.create(bot_key=key, marker=321)
    monkeypatch.setattr(poller, "_page_limits", {key: 1})
    requests = []

    def request(self, method, path, **kwargs):
        requests.append(kwargs["params"])
        if len(requests) == 1:
            raise max_client.MaxResponseTooLarge(200)
        return {"updates": [callback(channel, alert)], "marker": 333}

    monkeypatch.setattr(max_client.MaxClient, "request", request)
    assert poller.poll_max_channels_once(timeout=0) == 0
    cursor = MaxBotCursor.get_by_id(key)
    assert cursor.marker == 321 and cursor.paused_oversize
    assert f"resume-max-polling {channel.id}" in caplog.text
    poller._page_limits.clear()
    poller._backoff.clear()
    assert poller.poll_max_channels_once(timeout=0) == 0
    assert len(requests) == 1

    cmd_resume_max_polling(SimpleNamespace(channel_id=channel.id, latest=latest))
    assert poller.poll_max_channels_once(timeout=0) == 1
    if latest:
        assert "marker" not in requests[-1]
    else:
        assert requests[-1]["marker"] == 321
    assert MaxBotCursor.get_by_id(key).marker == 333
    with pytest.raises(SystemExit, match="not paused"):
        cmd_resume_max_polling(SimpleNamespace(channel_id=channel.id, latest=True))
    assert MaxBotCursor.get_by_id(key).marker == 333


def test_rotated_bot_drops_old_updates(setup_max):
    channel, alert, _, _ = setup_max
    updates.enqueue_update(channel, callback(channel, alert))
    channel.config = {**channel.config, "bot_token": "rotated"}
    channel.save()
    poller.process_max_updates_once()
    assert AlertGroup.get_by_id(alert.id).status == "firing"


def test_inbox_payload_is_encrypted_at_rest(setup_max, db):
    channel, alert, _, _ = setup_max
    payload = callback(channel, alert)
    updates.enqueue_update(channel, payload)
    raw = db.execute_sql('SELECT payload FROM maxbotupdate').fetchone()[0]
    assert "callback_id" not in raw
    assert "12345" not in raw
    assert MaxBotUpdate.get().payload == payload


def test_callback_answer_failure_does_not_replay_action(setup_max, monkeypatch):
    channel, alert, user, _ = setup_max
    updates.enqueue_update(channel, callback(channel, alert))

    def fail(*args, **kwargs):
        raise max_client.MaxApiError(429)

    monkeypatch.setattr(poller, "answer_max_callback", fail)
    assert poller.process_max_updates_once() == 1
    assert poller.process_max_updates_once() == 0
    assert AlertGroup.get_by_id(alert.id).status == "acknowledged"
    assert AuditLog.select().where(AuditLog.object_id == alert.id, AuditLog.user == user.id).count() == 1


def test_poll_auth_failure_backs_off_without_advancing_cursor(setup_max, monkeypatch):
    _, _, _, _ = setup_max
    count = []

    def fail(*args, **kwargs):
        count.append(1)
        raise max_client.MaxApiError(401)

    monkeypatch.setattr(max_client.MaxClient, "request", fail)
    poller.poll_max_channels_once(timeout=0)
    poller.poll_max_channels_once(timeout=0)
    assert len(count) == 1
    assert MaxBotCursor.get().marker is None


def test_webhook_rejects_invalid_and_oversize_updates(setup_max, client):
    channel, _, _, _ = setup_max
    channel.config = {**channel.config, "connection_mode": "webhook", "webhook_secret": "s" * 32}
    channel.save()
    path = f"/api/integrations/max/{channel.id}"
    headers = {"X-Max-Bot-Api-Secret": "s" * 32}
    assert client.post(path, headers=headers, json={"update_type": "message_callback", "callback": "bad"}).status_code == 400
    assert client.post(path, headers=headers, data="x" * 65537).status_code == 413
    assert MaxBotUpdate.select().count() == 0


def test_http_auth_tls_redirects_and_safe_errors(monkeypatch):
    calls = []
    token = "secret-max-token"

    class Response:
        status_code = 200
        headers = {}

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def iter_content(self, size):
            yield b'{"success": true}'

    def request(method, url, **kwargs):
        calls.append((method, url, kwargs))
        return Response()

    monkeypatch.setattr(max_client.requests, "request", request)
    assert max_client.MaxClient(token).request("GET", "/me") == {"success": True}
    method, url, config = calls[0]
    assert method == "GET"
    assert url == "https://platform-api2.max.ru/me"
    assert token not in url
    assert config["headers"] == {"Authorization": token}
    assert config.get("verify", True) is True
    assert config["allow_redirects"] is False
    Response.status_code = 429
    Response.headers = {"Retry-After": "30"}
    with pytest.raises(max_client.MaxApiError) as caught:
        max_client.MaxClient(token).request("GET", "/me")
    assert caught.value.retry_after == 30
    assert token not in str(caught.value)


@pytest.mark.parametrize("bundle", [None, "/trusted/ca-bundle.pem"])
def test_http_uses_standard_requests_ca_trust(monkeypatch, bundle):
    calls = []
    monkeypatch.delenv("REQUESTS_CA_BUNDLE", raising=False)
    monkeypatch.delenv("CURL_CA_BUNDLE", raising=False)
    if bundle:
        monkeypatch.setenv("REQUESTS_CA_BUNDLE", bundle)

    def send(self, request, **kwargs):
        calls.append(kwargs)
        response = max_client.requests.Response()
        response.status_code = 200
        response._content = b'{"success": true}'
        response._content_consumed = True
        return response

    # Keep the real requests session/environment merge; intercept only the
    # final transport so this verifies CA selection without network access.
    monkeypatch.setattr(max_client.requests.Session, "send", send)
    assert max_client.MaxClient("tls-test-token").request("GET", "/me") == {"success": True}
    assert calls[0]["verify"] == (bundle or True)


@pytest.mark.parametrize("exception_type", [
    max_client.requests.exceptions.SSLError,
    max_client.requests.exceptions.Timeout,
    max_client.requests.exceptions.ConnectionError,
    max_client.requests.exceptions.ProxyError,
    OSError,
])
def test_max_transport_error_preserves_redacted_cause(monkeypatch, exception_type):
    token = "private-max-token-value"
    text = (
        f"Request failed with {token}; Authorization: Bearer {token}; "
        "https://proxy-user:proxy-password@proxy.example; "
        "[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: unable to get local issuer certificate"
    )

    def fail(*args, **kwargs):
        raise exception_type(text)

    monkeypatch.setattr(max_client.requests, "request", fail)
    with pytest.raises(max_client.MaxApiError) as caught:
        max_client.MaxClient(token).request("GET", "/me")
    error = caught.value
    assert error.cause_type == exception_type.__name__
    assert error.diagnostics["underlying_exception"] == exception_type.__name__
    assert error.diagnostics["http_status"] is None
    assert error.diagnostics["certificate_verification_failed"] is True
    assert "unable to get local issuer certificate" in str(error)
    assert "status 0" not in str(error)
    assert error.__suppress_context__
    serialized = str(error) + str(error.diagnostics)
    for secret in (token, "proxy-user", "proxy-password"):
        assert secret not in serialized


def test_max_error_masks_credentials_before_clipping():
    token = "this-is-a-private-bot-credential"
    error = max_client.MaxApiError(
        cause=ValueError("x" * 990 + token), sensitive_value=token,
    )
    assert len(error.detail) <= 1000
    assert "this-is-a-" not in error.detail


def test_invalid_json_preserves_http_status_and_decoder_type(monkeypatch):
    class Response:
        status_code = 200

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def iter_content(self, size):
            yield b"<html>private-response-body</html>"

    monkeypatch.setattr(max_client.requests, "request", lambda *args, **kwargs: Response())
    with pytest.raises(max_client.MaxApiError) as caught:
        max_client.MaxClient("test-token").request("GET", "/me")
    assert caught.value.diagnostics["http_status"] == 200
    assert caught.value.diagnostics["underlying_exception"] == "JSONDecodeError"
    assert caught.value.diagnostics["certificate_verification_failed"] is False
    assert "private-response-body" not in str(caught.value)


def test_channel_test_exposes_safe_provider_diagnostics(setup_max, client, auth_headers, monkeypatch):
    channel, _, _, _ = setup_max

    def fail(*args, **kwargs):
        raise max_client.MaxApiError(
            cause=max_client.requests.exceptions.SSLError(
                f"CERTIFICATE_VERIFY_FAILED: {channel.config['bot_token']}"
            ),
            sensitive_value=channel.config["bot_token"],
        ) from None

    monkeypatch.setattr(max_client.MaxClient, "request", fail)
    response = client.post(f"/api/channels/{channel.id}/test", headers=auth_headers)
    assert response.status_code == 400
    assert response.json["provider_error"]["underlying_exception"] == "SSLError"
    assert response.json["provider_error"]["certificate_verification_failed"] is True
    assert response.json["provider_error"]["http_status"] is None
    assert response.json["details"][0]["type"] == "SSLError"
    assert "SSLError" in response.json["details"][0]["message"]
    assert channel.config["bot_token"] not in response.get_data(as_text=True)
    audit = AuditLog.get(AuditLog.action == "channel.test.failed")
    assert "SSLError" in audit.message
    assert channel.config["bot_token"] not in audit.message


def test_max_openapi_contract():
    from app.api.openapi.endpoints import integrations, profile
    from app.api.openapi.spec import build_openapi_spec
    from openapi_spec_validator import validate
    spec = build_openapi_spec()
    validate(spec)
    assert spec["paths"]["/api/profile/max-link"]["post"]["security"] == [{"bearerAuth": []}]
    assert spec["paths"]["/api/integrations/max/{channel_id}"]["post"]["security"] == [{"maxWebhookSecret": []}]
    assert spec["paths"]["/api/profile/max-link"] == profile.paths()["/api/profile/max-link"]
    assert spec["paths"]["/api/integrations/max/{channel_id}"] == integrations.paths()["/api/integrations/max/{channel_id}"]
    assert spec["paths"]["/api/profile/max-link"]["post"]["tags"] == ["profile"]
    assert spec["paths"]["/api/profile/max-link"]["delete"]["tags"] == ["profile"]
    assert spec["paths"]["/api/integrations/max/{channel_id}"]["post"]["tags"] == ["integrations"]
    assert "MAX ChatOps" not in {tag["name"] for tag in spec["tags"]}


def test_worker_and_deployment_assets():
    from pathlib import Path
    root = Path(__file__).resolve().parents[2]
    deployment = (root / "helm/incidentrelay/templates/deployment-max.yaml").read_text()
    for helper in ("customCAChecksum", "customCAInitContainer", "customCAEnv", "configFromEnv", "dataWorkerAffinity"):
        assert f'incidentrelay.{helper}' in deployment
    assert "app.max_worker" in (root / "docker/entrypoint.sh").read_text()
    assert "app.max_worker" in (root / "etc/systemd/incidentrelay-max-worker.service").read_text()
    assert "incidentrelay-max:" in (root / "docker/docker-compose.dev.yml").read_text()


def test_max_migration_upgrades_old_sqlite_and_is_reversible(monkeypatch):
    import importlib
    from peewee import SqliteDatabase
    from app.modules.db.models import MaxBotCursor as Cursor, MaxBotUpdate as Inbox
    migration = importlib.import_module("app.migrations.20261207010000_max_chatops")
    database = SqliteDatabase(":memory:")
    with database.bind_ctx([User, Cursor, Inbox], bind_refs=False, bind_backrefs=False):
        database.execute_sql('CREATE TABLE "user" ("id" INTEGER PRIMARY KEY, "username" TEXT)')
        database.execute_sql('INSERT INTO "user" ("username") VALUES (?)', ("legacy-user",))
        monkeypatch.setattr(migration, "init_database", lambda: database)
        migration.upgrade()
        migration.upgrade()
        assert {"max_chatops_user_id", "max_link_token_hash", "max_link_expires_at"} <= {
            column.name for column in database.get_columns("user")
        }
        assert database.execute_sql('SELECT username FROM "user"').fetchone()[0] == "legacy-user"
        migration.downgrade()
        assert "max_chatops_user_id" not in {column.name for column in database.get_columns("user")}
        assert database.execute_sql('SELECT username FROM "user"').fetchone()[0] == "legacy-user"
    database.close()


def test_helm_max_worker_renders_with_custom_ca():
    import shutil
    import subprocess
    from pathlib import Path
    if shutil.which("helm") is None:
        pytest.skip("helm is not installed")
    chart = Path(__file__).resolve().parents[2] / "helm/incidentrelay"
    rendered = subprocess.check_output([
        "helm", "template", "incidentrelay", str(chart),
        "--set", "config.main.secret_key=test-secret-key-for-rendering",
        "--set", "max.enabled=true", "--set", "customCA.bundle=TEST-CA",
    ], text=True)
    deployment, = [
        doc for doc in yaml.safe_load_all(rendered)
        if doc and doc["kind"] == "Deployment" and doc["metadata"]["name"] == "incidentrelay-max"
    ]
    pod = deployment["spec"]["template"]["spec"]
    worker, = pod["containers"]
    init = {container["name"]: container for container in pod["initContainers"]}
    assert "build-ca-bundle" in init
    for container, service in ((worker, "max"), (init["wait-for-migrations"], "wait-for-migrations")):
        env = {entry["name"]: entry.get("value") for entry in container["env"]}
        assert env["INCIDENTRELAY_SERVICE"] == service
        assert env["REQUESTS_CA_BUNDLE"] == "/etc/incidentrelay/ca/ca-bundle.crt"
        assert env["SSL_CERT_FILE"] == env["REQUESTS_CA_BUNDLE"]


def test_channel_api_masks_max_secrets_and_test_delivery(setup_max, client, auth_headers):
    channel, _, _, calls = setup_max
    created = client.post("/api/channels", headers=auth_headers, json={
        "name": "MAX API", "team_id": channel.team_id, "channel_type": "max",
        "config": {**channel.config, "connection_mode": "webhook", "webhook_secret": "s" * 32},
    })
    assert created.status_code == 201
    masked = created.json["config"]
    assert masked["bot_token"] == CHANNEL_SECRET_PLACEHOLDER
    assert masked["webhook_secret"] == CHANNEL_SECRET_PLACEHOLDER
    assert client.post(f"/api/channels/{created.json['id']}/test", headers=auth_headers).json == {"status": "sent"}
    assert calls[-1][1] == "/messages"
    assert not calls[-1][2]["body"]["attachments"]


def test_link_requires_profile_write_scope(client, auth_headers):
    token = client.post("/api/profile/tokens", headers=auth_headers, json={
        "name": "max-readonly", "scopes": ["profile:read"],
    }).json["token"]
    response = client.post("/api/profile/max-link", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 403


def test_polling_skips_poison_update_without_losing_valid_events(setup_max, monkeypatch):
    channel, alert, _, _ = setup_max

    def request(*args, **kwargs):
        return {"updates": [
            {"update_type": "message_callback", "callback": "invalid"},
            callback(channel, alert),
        ], "marker": 456}

    monkeypatch.setattr(max_client.MaxClient, "request", request)
    assert poller.poll_max_channels_once(timeout=0) == 1
    assert MaxBotCursor.get().marker == 456
    assert MaxBotUpdate.select().count() == 1


def test_worker_processes_inbox_before_and_after_polling(monkeypatch):
    from contextlib import nullcontext
    from app import max_worker
    order = []
    monkeypatch.setattr(max_worker, "db", SimpleNamespace(connection_context=nullcontext))
    monkeypatch.setattr(max_worker, "process_max_updates_once", lambda: order.append("inbox"))
    monkeypatch.setattr(max_worker, "poll_max_channels_once", lambda **kwargs: order.append("poll"))
    monkeypatch.setattr(max_worker.Config, "METRICS_ENABLED", True)
    monkeypatch.setattr(max_worker, "record_worker_heartbeat", lambda worker: order.append(worker))
    max_worker.run_poll_cycle(SimpleNamespace(wait=lambda seconds: order.append(seconds)))
    assert order == ["inbox", "poll", "inbox", "max", 1]


def test_rate_limits_are_shared_and_reserve_callback_and_bot_together():
    from app.modules.db.models import AppLock
    key = max_client.bot_key("rate-test-token")
    max_client._reserve_slots(key, "chat-a")
    first = {row.name: row.expires_at for row in AppLock.select()}
    max_client._reserve_slots(key, "chat-a")
    second = {row.name: row.expires_at for row in AppLock.select()}
    chat_slot = next(name for name in first if name.startswith(f"max:chat:{key}:"))
    assert (second[chat_slot] - first[chat_slot]).total_seconds() >= 0.5
    assert (second[f"max:api:{key}"] - first[f"max:api:{key}"]).total_seconds() >= 0.5
    assert f"max:rate:{key}" not in second


def test_full_chatops_updates_the_original_delivery_once_per_action(setup_max):
    from app.modules.db.models import AlertNotification
    from app.services.notifications.delivery import notify_alert
    from tests.factories import attach_channel, create_route
    channel, alert, _, calls = setup_max
    route = create_route(channel.team)
    attach_channel(route, channel)
    alert.route = route
    alert.save()
    assert notify_alert(alert, enqueue_rules=False) == 1
    assert AlertNotification.get().external_message_id == "mid.123"
    for action, expected_buttons in [
        ("ack", {"Shelve 1h", "Resolve"}),
        ("s1h", {"Unshelve", "Resolve"}),
        ("uns", {"Shelve 1h", "Resolve"}),
        ("resolve", set()),
    ]:
        calls.clear()
        updates.handle_max_callback(channel, callback(channel, alert, action))
        edits = [call for call in calls if call[0:2] == ("PUT", "/messages")]
        assert len(edits) == 1
        assert edits[0][2]["params"] == {"message_id": "mid.123"}
        attachments = edits[0][2]["body"]["attachments"]
        buttons = {
            button["text"] for attachment in attachments
            for row in attachment["payload"]["buttons"] for button in row
            if button["type"] == "callback"
        }
        assert buttons == expected_buttons
    assert AlertGroup.get_by_id(alert.id).status == "resolved"
    assert AlertNotification.get().last_event_type == "resolved"


def test_custom_template_keeps_callbacks_and_comments_on_original_post(setup_max, monkeypatch):
    from app.modules.db.models import AlertComment, AlertNotification, NotificationTemplate
    from app.services.notifications.delivery import notify_alert
    from tests.factories import attach_channel, create_route

    channel, alert, user, calls = setup_max
    channel.template = NotificationTemplate.create(
        team=channel.team, name="MAX status", kind="message", body="🚨 {{ group.status }}",
    )
    channel.config = {**channel.config, "comments_enabled": True}
    channel.save()
    alert.route = create_route(channel.team)
    attach_channel(alert.route, channel)
    alert.save()
    assert notify_alert(alert, enqueue_rules=False) == 1
    body = calls[0][2]["body"]
    assert body["text"] == "🚨 firing"
    ack = body["attachments"][0]["payload"]["buttons"][0][0]
    event = callback(channel, alert)
    event["callback"]["payload"] = ack["payload"]
    updates.enqueue_update(channel, event)
    assert poller.process_max_updates_once() == 1
    assert AlertGroup.get_by_id(alert.id).status == "acknowledged"
    post_id = AlertNotification.get().external_message_id
    edit, = [options for method, path, options in calls if (method, path) == ("PUT", "/messages")]
    assert edit["params"]["message_id"] == post_id
    assert edit["body"]["text"] == "🚨 acknowledged"

    comment = {
        "recipient": {"chat_type": "channel", "chat_id": -42, "post_id": post_id},
        "sender": {"user_id": 12345},
        "body": {"mid": "mid.reply", "text": "Investigating"},
    }

    def fetch_comment(self, method, path, **kwargs):
        assert (method, path) == ("GET", f"/messages/{post_id}/comments/mid.reply")
        return comment

    monkeypatch.setattr(max_client.MaxClient, "request", fetch_comment)
    updates.enqueue_update(channel, {"update_type": "comment_created", "message": comment})
    assert poller.process_max_updates_once() == 1
    imported = AlertComment.get()
    assert (imported.group_id, imported.user_id, imported.body) == (alert.id, user.id, "Investigating")

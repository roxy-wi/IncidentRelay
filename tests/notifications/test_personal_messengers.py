"""Exercise personal destinations, schedule preferences and retry records."""

from datetime import datetime, timedelta
from importlib import import_module
from unittest.mock import Mock

import pytest

from app.modules.common import utc_now
from app.modules.db import incident_core_repo
from app.modules.db.models import (
    AlertEvent,
    User,
    Incident,
    IncidentNotificationDelivery,
    IncidentResponder,
    SystemSettings,
    UserNotificationDelivery,
)
from app.services.notifications import incidents, personal, rules
from app.services.notifications import shift_notifications as shifts
from tests.factories import (
    add_user_to_team,
    create_channel,
    create_group,
    create_rotation,
    create_team,
    create_user,
)
from tests.notifications.test_notification_rules_delivery import _create_assigned_group


@pytest.fixture
def world():
    group = create_group()
    team = create_team(group)
    user = create_user(group=group)
    add_user_to_team(team, user)
    return group, team, user


def select_channel(method, channel):
    SystemSettings.update(
        personal_channels={method: channel.id},
        personal_channel_keys={method: personal.channel_key(channel)},
    ).execute()


def test_admin_selects_existing_bot(client, admin_headers, world):
    group, team, _ = world
    config = {
        "api_url": "https://chat.example",
        "bot_token": "test-token",
        "channel_id": "shared",
    }
    channel = create_channel(group, team, channel_type="mattermost", config=config)
    url = "/api/admin/system-settings"
    response = client.patch(
        url,
        headers=admin_headers,
        json={"personal_channels": {"mattermost": channel.id}},
    )
    assert response.status_code == 200
    assert response.json["personal_channels"] == {"mattermost": channel.id}
    assert "test-token" not in response.get_data(as_text=True)
    assert personal.selected_channel("mattermost").id == channel.id
    channel.config = {**config, "api_url": "https://another.example"}
    channel.save()
    with pytest.raises(personal.PersonalUnavailable, match="selected_bot_unavailable"):
        personal.selected_channel("mattermost")
    assert (
        client.patch(
            url,
            headers=admin_headers,
            json={"personal_channels": {"slack": channel.id}},
        ).status_code
        == 400
    )


def test_slack_opens_one_private_conversation(world, monkeypatch):
    group, team, user = world
    channel = create_channel(
        group,
        team,
        channel_type="slack",
        config={"bot_token": "test", "channel_id": "C123"},
    )
    select_channel("slack", channel)
    user.slack_user_id = "U123"
    request = Mock(side_effect=[{"channel": {"id": "D123"}}, {"ts": "19.5"}])
    monkeypatch.setattr(personal.SlackNotifier, "_request", request)
    result = personal.send_message("slack", user, "start")
    assert request.call_args_list[0].args[1:] == (
        "conversations.open",
        {"users": "U123"},
    )
    assert (
        request.call_args.args[2]["channel"] == result["external_channel_id"] == "D123"
    )
    for invalid in ("C123", "U123,U456"):
        user.slack_user_id = invalid
        with pytest.raises(personal.PersonalUnavailable):
            personal.send_message("slack", user, "private text")
    assert request.call_count == 2


def test_max_uses_user_destination(world, monkeypatch):
    group, team, user = world
    bot = create_channel(
        group, team, channel_type="max", config={"bot_token": "test", "chat_id": "-13"}
    )
    select_channel("max", bot)
    user.max_user_id = "19"
    request = Mock(return_value={"message": {"body": {"mid": "mid.12"}}})
    monkeypatch.setattr(personal.MaxClient, "request", request)
    assert (
        personal.send_message("max", user, "start")["external_message_id"] == "mid.12"
    )
    assert request.call_args.kwargs["params"] == {"user_id": "19"}


def test_delayed_rule_rechecks_current_assignee(db, monkeypatch):
    user, alert = _create_assigned_group("slack-oncall")
    add_user_to_team(alert.team, user)
    rules.create_user_rule(
        user, method="slack", priorities=[alert.priority_slug], delay_seconds=30
    )
    rules.enqueue_user_notifications(alert)
    row = UserNotificationDelivery.get(UserNotificationDelivery.method == "slack")
    alert.assignee = None
    alert.save()
    row.scheduled_at = utc_now() - timedelta(seconds=1)
    row.save()
    send = Mock()
    monkeypatch.setattr(personal, "send_message", send)
    assert rules.process_due_user_notifications() == 0
    assert UserNotificationDelivery.get_by_id(row.id).last_error == "assignee_changed"
    send.assert_not_called()


def test_shift_reminder_and_start_once_in_profile_timezone(world, monkeypatch, client):
    from app.login import create_access_token

    _, team, user = world
    user.max_user_id = "42"
    user.save()
    start = datetime(2026, 5, 30, 9)
    methods = ["telegram", "mattermost", "slack", "max"]
    token, _ = create_access_token(user)
    response = client.put("/api/profile", headers={"Authorization": f"Bearer {token}"}, json={
        "shift_messengers": methods, "shift_reminder_minutes": 30, "timezone": "Europe/Moscow",
        "telegram_user_id": "123", "mattermost_user_id": "mm-user", "slack_user_id": "U123",
        "notify_oncall_shift_start_email": False, "notify_oncall_shift_end_email": False,
    })
    assert response.status_code == 200
    assert set(response.get_json()["shift_messengers"]) == set(methods)
    monkeypatch.setattr(shifts.Config, "ONCALL_SHIFT_MATTERMOST_ENABLED", True)
    create_rotation(team, users=[user], start_at=start, duration_seconds=86400)
    send = Mock()
    monkeypatch.setattr(personal, "send_message", send)
    for due in [start - timedelta(minutes=30), start]:
        assert (
            shifts.send_due_oncall_shift_notifications(now=due, lookback_seconds=60)
            == len(methods)
        )
        assert (
            shifts.send_due_oncall_shift_notifications(now=due, lookback_seconds=60)
            == 0
        )
    for calls, title in (
        (send.call_args_list[:len(methods)], "starts soon"),
        (send.call_args_list[len(methods):], "has started"),
    ):
        assert sorted(call.args[0] for call in calls) == sorted(methods)
        assert {call.args[1].id for call in calls} == {user.id}
        bodies = {call.args[2] for call in calls}
        assert len(bodies) == 1
        body = bodies.pop()
        assert title in body
        assert "12:00:00 MSK" in body


def test_shift_delivery_requires_contact_and_honors_mattermost_installation_switch(world, monkeypatch):
    _, _, user = world
    user.shift_messengers = ["telegram", "mattermost", "max"]
    user.notify_oncall_shift_start_email = False
    user.mattermost_user_id = "mm-user"
    user.max_user_id = "42"
    user.telegram_user_id = None
    monkeypatch.setattr(shifts.Config, "ONCALL_SHIFT_MATTERMOST_ENABLED", False)
    assert shifts._shift_methods(user, shifts.SHIFT_START) == {"max"}
    monkeypatch.setattr(shifts.Config, "ONCALL_SHIFT_MATTERMOST_ENABLED", True)
    assert shifts._shift_methods(user, shifts.SHIFT_REMINDER) == {"max", "mattermost"}


def test_incident_request_deduplicates_two_rules(world, monkeypatch):
    _, team, user = world
    incident = Incident.create(team=team, title="Network incident")
    responder = IncidentResponder.create(
        incident=incident,
        target_type="user",
        target_user=user,
        requested_by=user,
        message="Please check routing",
    )
    for delay in [60, 0]:
        rules.create_user_rule(
            user,
            method="mattermost",
            event_types=["responder_requested"],
            delay_seconds=delay,
        )
    assert not rules.has_custom_user_rules(user.id)
    event = incident_core_repo.create_event(incident.id, "responder_requested")
    incidents.enqueue_responder(responder, event)
    incidents.enqueue_responder(responder, event)
    rows = IncidentNotificationDelivery.select().where(
        IncidentNotificationDelivery.method == "mattermost"
    )
    assert rows.count() == 1
    send = Mock(side_effect=personal.PersonalUnavailable("missing_mattermost_user_id"))
    monkeypatch.setattr(personal, "send_message", send)
    incidents.dispatch_event(event.id)
    assert rows.get().status == "skipped"
    assert rows.get().last_error == "missing_mattermost_user_id"
    skipped = [
        item
        for item in incident_core_repo.list_events(incident.id)
        if item.event_type == "incident_notification_skipped"
        and item.data["method"] == "mattermost"
    ]
    assert skipped[0].data["reason"] == "missing_mattermost_user_id"
    assert "Please check routing" in send.call_args.args[2]


def test_legacy_mattermost_only_used_without_selected_channel(world, monkeypatch):
    group, team, user = world
    monkeypatch.setattr(personal.Config, "MATTERMOST_API_URL", "https://legacy.example")
    monkeypatch.setattr(personal.Config, "MATTERMOST_BOT_TOKEN", "old-token")
    monkeypatch.setattr(personal.Config, "MATTERMOST_BOT_USER_ID", "bot-id")
    user.mattermost_user_id = "user-id"
    request = Mock(side_effect=[{"id": "private-chat"}, {"id": "sent"}])
    monkeypatch.setattr(personal.MattermostNotifier, "_request", request)
    result = personal.send_message("mattermost", user, "reminder")
    assert result["external_channel_id"] == "private-chat"
    assert request.call_args_list[0].args[2:] == (
        "/api/v4/channels/direct",
        ["bot-id", "user-id"],
    )
    assert request.call_args.args[3]["channel_id"] == "private-chat"

    channel = create_channel(
        group,
        team,
        channel_type="mattermost",
        config={"bot_token": "preferred", "api_url": "https://chat.example"},
    )
    select_channel("mattermost", channel)
    channel.enabled = False
    channel.save()
    with pytest.raises(personal.PersonalUnavailable, match="selected_bot_unavailable"):
        personal.send_message("mattermost", user, "reminder")
    assert request.call_count == 2


def test_missing_contact_records_skip_in_alert_history(db):
    user, alert = _create_assigned_group("missing-contact")
    add_user_to_team(alert.team, user)
    rules.create_user_rule(user, method="mattermost")
    assert rules.enqueue_user_notifications(alert) == 0
    row = UserNotificationDelivery.get(UserNotificationDelivery.method == "mattermost")
    assert row.status == "skipped"
    event = AlertEvent.get(
        AlertEvent.group == alert.id,
        AlertEvent.event_type == "personal_notification_skipped",
    )
    assert "missing_mattermost_user_id" in event.message


def test_upgrade_preserves_old_preferences_and_new_selections(db, world):
    migration = import_module("app.migrations.20261203020000_personal_messengers")
    _, _, user = world
    table = User._meta.table_name
    with db.atomic() as tx:
        User.update(notify_oncall_shift_start_email=False).where(
            User.id == user.id
        ).execute()
        db.execute_sql(f'ALTER TABLE "{table}" DROP COLUMN "shift_reminder_minutes"')
        migration.upgrade()
        user = User.get_by_id(user.id)
        assert user.notify_oncall_shift_start_email is False
        assert user.shift_reminder_minutes == 0
        user.shift_reminder_minutes = 60
        user.save(only=[User.shift_reminder_minutes])
        migration.upgrade()
        assert User.get_by_id(user.id).shift_reminder_minutes == 60
        tx.rollback()

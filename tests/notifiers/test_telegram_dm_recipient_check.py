"""Regression tests for DM recipient authorization checks.

The direct message recipient must be re-verified before sending or refreshing
alert details. The check covers current assignee, active account, team read
access, and unchanged Telegram binding.
"""

from types import SimpleNamespace

import pytest

from app.modules.db import notifications_repo, teams_repo
from app.modules.db.models import AlertGroup, User, UserGroup
from app.notifiers.telegram import bot as bot_module
from app.notifiers.telegram import direct
from app.notifiers.telegram import poller as poller_module
from app.notifiers.telegram.actions import build_telegram_action_data
from app.notifiers.telegram.bot import send_telegram_alert, update_telegram_alert
from app.services.alerts.assignment import get_alert_for_assignee_notification
from tests.factories import (
    create_channel,
    create_group,
    create_route,
    create_team,
    create_user,
)


CHANNEL_CHAT_ID = "-100600"


class FakeTelegramBot:
    def __init__(self):
        self.sent = []
        self.edited_text = []

    def send_message(self, **kwargs):
        self.sent.append(kwargs)
        return SimpleNamespace(
            message_id=1000 + len(self.sent),
            chat=SimpleNamespace(id=kwargs["chat_id"], username=None),
        )

    def edit_message_text(self, **kwargs):
        self.edited_text.append(kwargs)

    def answer_callback_query(self, callback_query_id, text=None, show_alert=False):
        pass

    def direct_messages(self):
        return [item for item in self.sent if str(item["chat_id"]) != CHANNEL_CHAT_ID]

    def direct_edits(self):
        return [item for item in self.edited_text if str(item["chat_id"]) != CHANNEL_CHAT_ID]

    def channel_edits(self):
        return [item for item in self.edited_text if str(item["chat_id"]) == CHANNEL_CHAT_ID]


def _world(telegram_user_id="5050"):
    group = create_group()
    team = create_team(group)
    assignee = create_user(group=group, is_admin=True)
    assignee.telegram_user_id = telegram_user_id
    assignee.save()
    route = create_route(team)
    channel = create_channel(
        group,
        team,
        channel_type="telegram",
        config={"bot_token": "123456:XYZ", "chat_id": CHANNEL_CHAT_ID},
    )
    alert = AlertGroup.create(
        team=team,
        route=route,
        assignee=assignee,
        source="pytest",
        group_key_hash=f"hash-recipient-{telegram_user_id}",
        group_key=f"key-recipient-{telegram_user_id}",
        title="RecipientCheckAlert",
        message="test",
        severity="critical",
        status="firing",
        priority_slug="p1",
    )
    return SimpleNamespace(
        group=group,
        team=team,
        assignee=assignee,
        route=route,
        channel=channel,
        alert=alert,
    )


def _team_member_world():
    """An ordinary responder who reads the alert through team membership only."""

    group = create_group()
    team = create_team(group)
    member = create_user(group=group, group_role="viewer")
    member.telegram_user_id = "5151"
    member.save()
    teams_repo.add_user_to_team(team.id, member.id, role="responder")
    responder = create_user(group=group, is_admin=True)
    responder.telegram_user_id = "5252"
    responder.save()
    route = create_route(team)
    channel = create_channel(
        group,
        team,
        channel_type="telegram",
        config={"bot_token": "123456:XYZ", "chat_id": CHANNEL_CHAT_ID},
    )
    alert = AlertGroup.create(
        team=team,
        route=route,
        assignee=member,
        source="pytest",
        group_key_hash="hash-team-member",
        group_key="key-team-member",
        title="TeamMemberAlert",
        message="test",
        severity="critical",
        status="firing",
        priority_slug="p1",
    )
    return SimpleNamespace(
        group=group,
        team=team,
        member=member,
        responder=responder,
        channel=channel,
        alert=alert,
    )


def _post_with_existing_private_card(channel, alert, text):
    """Simulate a pre-upgrade delivery that recorded its DM inside the shared post."""
    result = send_telegram_alert(channel, alert, text)
    current = get_alert_for_assignee_notification(alert.id, alert.team_id)
    if current:
        stored = direct.send_direct(bot_module.get_telegram_bot(channel.config["bot_token"]),
                                    current.assignee.telegram_user_id, current, "notification", None)
        if stored:
            result["provider_payload"]["direct"] = {**stored, "user_id": current.assignee_id}
    return result


def test_removed_team_membership_stops_dm_refresh_on_ack(db, monkeypatch):
    """Group membership stays active; only the team membership is removed."""

    world = _team_member_world()
    bot = FakeTelegramBot()
    monkeypatch.setattr(bot_module, "get_telegram_bot", lambda token: bot)
    monkeypatch.setattr(poller_module, "get_telegram_bot", lambda token: bot)

    result = _post_with_existing_private_card(world.channel, world.alert, "firing text")

    assert [item["chat_id"] for item in bot.direct_messages()] == ["5151"]
    post_id = result["external_message_id"]
    notifications_repo.save_notification(
        group_id=world.alert.id,
        channel_id=world.channel.id,
        provider="telegram",
        external_message_id=post_id,
        external_channel_id=CHANNEL_CHAT_ID,
        event_type="notification",
        provider_payload=result["provider_payload"],
    )

    teams_repo.add_user_to_team(world.team.id, world.member.id, active=False)
    assert UserGroup.get(
        UserGroup.user == world.member, UserGroup.group == world.group
    ).active

    callback = SimpleNamespace(
        id="cb-revoked",
        data=build_telegram_action_data("ack", world.alert.id, world.channel.id),
        from_user=SimpleNamespace(id=5252),
        message=SimpleNamespace(
            chat=SimpleNamespace(id=int(CHANNEL_CHAT_ID), type="channel"),
            message_id=int(post_id),
            reply_markup=None,
        ),
    )
    poller_module.handle_telegram_callback(world.channel, callback)

    assert AlertGroup.get_by_id(world.alert.id).status == "acknowledged"
    assert [str(item["message_id"]) for item in bot.channel_edits()] == [post_id]
    assert bot.direct_edits() == []


def test_reassignment_during_channel_post_pages_the_current_assignee(db, monkeypatch):
    world = _team_member_world()
    bot = FakeTelegramBot()
    monkeypatch.setattr(bot_module, "get_telegram_bot", lambda token: bot)
    send = bot.send_message

    def send_with_handoff(**kwargs):
        if str(kwargs["chat_id"]) == CHANNEL_CHAT_ID:
            AlertGroup.update(assignee=world.responder).where(AlertGroup.id == world.alert.id).execute()
        return send(**kwargs)

    monkeypatch.setattr(bot, "send_message", send_with_handoff)
    result = _post_with_existing_private_card(world.channel, world.alert, "firing")

    assert [item["chat_id"] for item in bot.direct_messages()] == [world.responder.telegram_user_id]
    assert result["provider_payload"]["direct"]["user_id"] == world.responder.id


@pytest.mark.parametrize("account_change", [{"active": False}, {"deleted": True}, {"telegram_user_id": "6060"}])
def test_account_change_during_channel_edit_leaves_private_message_untouched(db, monkeypatch, account_change):
    world = _world()
    bot = FakeTelegramBot()
    monkeypatch.setattr(bot_module, "get_telegram_bot", lambda token: bot)
    first = _post_with_existing_private_card(world.channel, world.alert, "firing")
    delivery = SimpleNamespace(**first)
    edit = bot.edit_message_text

    def edit_after_account_change(**kwargs):
        if str(kwargs["chat_id"]) == CHANNEL_CHAT_ID:
            User.update(**account_change).where(User.id == world.assignee.id).execute()
        edit(**kwargs)

    monkeypatch.setattr(bot, "edit_message_text", edit_after_account_change)
    update_telegram_alert(world.channel, world.alert, "updated", delivery, event_type="update")

    assert len(bot.channel_edits()) == 1
    assert bot.direct_edits() == []


@pytest.mark.parametrize("event", ["notification", "resolved"])
def test_recipient_revoked_while_building_journal_receives_no_private_content(db, monkeypatch, event):
    world = _team_member_world()
    bot = FakeTelegramBot()
    monkeypatch.setattr(bot_module, "get_telegram_bot", lambda token: bot)
    if event == "resolved":
        first = _post_with_existing_private_card(world.channel, world.alert, "firing")
        delivery = SimpleNamespace(**first)
        world.alert.status = "resolved"
        world.alert.save(only=[AlertGroup.status])

    def journal_after_revocation(alert, event_type):
        teams_repo.add_user_to_team(world.team.id, world.member.id, active=False)
        return ["journal entry"]

    monkeypatch.setattr(direct, "journal_lines", journal_after_revocation)
    if event == "notification":
        result = _post_with_existing_private_card(world.channel, world.alert, "firing")
        assert result["external_channel_id"] == CHANNEL_CHAT_ID
        assert bot.direct_messages() == []
    else:
        update_telegram_alert(world.channel, world.alert, "resolved", delivery)
        assert len(bot.channel_edits()) == 1
        assert bot.direct_edits() == []


def test_team_member_with_access_receives_dm_refresh_on_ack(db, monkeypatch):
    world = _team_member_world()
    bot = FakeTelegramBot()
    monkeypatch.setattr(bot_module, "get_telegram_bot", lambda token: bot)
    monkeypatch.setattr(poller_module, "get_telegram_bot", lambda token: bot)

    result = _post_with_existing_private_card(world.channel, world.alert, "firing text")
    post_id = result["external_message_id"]
    notifications_repo.save_notification(
        group_id=world.alert.id,
        channel_id=world.channel.id,
        provider="telegram",
        external_message_id=post_id,
        external_channel_id=CHANNEL_CHAT_ID,
        event_type="notification",
        provider_payload=result["provider_payload"],
    )

    callback = SimpleNamespace(
        id="cb-member",
        data=build_telegram_action_data("ack", world.alert.id, world.channel.id),
        from_user=SimpleNamespace(id=5252),
        message=SimpleNamespace(
            chat=SimpleNamespace(id=int(CHANNEL_CHAT_ID), type="channel"),
            message_id=int(post_id),
            reply_markup=None,
        ),
    )
    poller_module.handle_telegram_callback(world.channel, callback)

    assert len(bot.channel_edits()) == 1
    assert [item["chat_id"] for item in bot.direct_edits()] == ["5151"]
    assert "<b>Journal:</b>" in bot.direct_edits()[0]["text"]


def test_deactivated_account_does_not_receive_dm_refresh(db, monkeypatch):
    """Deactivate the assignee account after the first DM. No refresh."""

    world = _world()
    bot = FakeTelegramBot()
    monkeypatch.setattr(bot_module, "get_telegram_bot", lambda token: bot)

    result = _post_with_existing_private_card(world.channel, world.alert, "firing text")

    direct_messages = bot.direct_messages()
    assert len(direct_messages) == 1
    assert "direct" in result["provider_payload"]

    notifications_repo.save_notification(
        group_id=world.alert.id,
        channel_id=world.channel.id,
        provider="telegram",
        external_message_id="21",
        external_channel_id=CHANNEL_CHAT_ID,
        event_type="notification",
        provider_payload=result["provider_payload"],
    )

    world.assignee.active = False
    world.assignee.save()

    world.alert.status = "acknowledged"
    world.alert.save()

    delivery = type("Delivery", (), {
        "external_channel_id": CHANNEL_CHAT_ID,
        "external_message_id": "21",
        "provider_payload": result["provider_payload"],
    })()

    update_telegram_alert(
        world.channel,
        world.alert,
        "acknowledged text",
        delivery,
        event_type="acknowledged",
    )

    channel_edits = bot.channel_edits()
    direct_edits = bot.direct_edits()

    assert len(channel_edits) == 1
    assert len(direct_edits) == 0


def test_changed_telegram_id_does_not_receive_dm_refresh(db, monkeypatch):
    """Change the assignee's Telegram id after the first DM. No refresh."""

    world = _world()
    bot = FakeTelegramBot()
    monkeypatch.setattr(bot_module, "get_telegram_bot", lambda token: bot)

    result = _post_with_existing_private_card(world.channel, world.alert, "firing text")

    direct_messages = bot.direct_messages()
    assert len(direct_messages) == 1
    assert direct_messages[0]["chat_id"] == "5050"
    assert "direct" in result["provider_payload"]

    notifications_repo.save_notification(
        group_id=world.alert.id,
        channel_id=world.channel.id,
        provider="telegram",
        external_message_id="22",
        external_channel_id=CHANNEL_CHAT_ID,
        event_type="notification",
        provider_payload=result["provider_payload"],
    )

    world.assignee.telegram_user_id = "9999"
    world.assignee.save()

    world.alert.status = "acknowledged"
    world.alert.save()

    delivery = type("Delivery", (), {
        "external_channel_id": CHANNEL_CHAT_ID,
        "external_message_id": "22",
        "provider_payload": result["provider_payload"],
    })()

    update_telegram_alert(
        world.channel,
        world.alert,
        "acknowledged text",
        delivery,
        event_type="acknowledged",
    )

    channel_edits = bot.channel_edits()
    direct_edits = bot.direct_edits()

    assert len(channel_edits) == 1
    assert len(direct_edits) == 0


def test_reassignment_does_not_refresh_former_assignee(db, monkeypatch):
    """Reassign the alert after the first DM. The old assignee receives no refresh."""

    world = _world()
    bot = FakeTelegramBot()
    monkeypatch.setattr(bot_module, "get_telegram_bot", lambda token: bot)

    result = _post_with_existing_private_card(world.channel, world.alert, "firing text")

    direct_messages = bot.direct_messages()
    assert len(direct_messages) == 1
    assert "direct" in result["provider_payload"]

    notifications_repo.save_notification(
        group_id=world.alert.id,
        channel_id=world.channel.id,
        provider="telegram",
        external_message_id="23",
        external_channel_id=CHANNEL_CHAT_ID,
        event_type="notification",
        provider_payload=result["provider_payload"],
    )

    new_assignee = create_user(group=world.group, is_admin=True)
    new_assignee.telegram_user_id = "6060"
    new_assignee.save()

    world.alert.assignee = new_assignee
    world.alert.status = "acknowledged"
    world.alert.save()

    delivery = type("Delivery", (), {
        "external_channel_id": CHANNEL_CHAT_ID,
        "external_message_id": "23",
        "provider_payload": result["provider_payload"],
    })()

    update_telegram_alert(
        world.channel,
        world.alert,
        "acknowledged text",
        delivery,
        event_type="acknowledged",
    )

    channel_edits = bot.channel_edits()
    direct_edits = bot.direct_edits()

    assert len(channel_edits) == 1
    assert len(direct_edits) == 0


def test_unchanged_authorized_assignee_receives_refresh(db, monkeypatch):
    """The same active assignee receives the refresh. This is the happy path."""

    world = _world()
    bot = FakeTelegramBot()
    monkeypatch.setattr(bot_module, "get_telegram_bot", lambda token: bot)

    result = _post_with_existing_private_card(world.channel, world.alert, "firing text")

    direct_messages = bot.direct_messages()
    assert len(direct_messages) == 1
    assert "direct" in result["provider_payload"]

    notifications_repo.save_notification(
        group_id=world.alert.id,
        channel_id=world.channel.id,
        provider="telegram",
        external_message_id="24",
        external_channel_id=CHANNEL_CHAT_ID,
        event_type="notification",
        provider_payload=result["provider_payload"],
    )

    world.alert.status = "acknowledged"
    world.alert.save()

    delivery = type("Delivery", (), {
        "external_channel_id": CHANNEL_CHAT_ID,
        "external_message_id": "24",
        "provider_payload": result["provider_payload"],
    })()

    update_telegram_alert(
        world.channel,
        world.alert,
        "acknowledged text",
        delivery,
        event_type="acknowledged",
    )

    channel_edits = bot.channel_edits()
    direct_edits = bot.direct_edits()

    assert len(channel_edits) == 1
    assert len(direct_edits) == 1
    assert "acknowledged" in direct_edits[0]["text"]

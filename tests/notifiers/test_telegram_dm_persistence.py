"""The direct message reference survives an ordinary alert update.

A firing alert can go through notification → update → resolved. The update
sends a new channel post and no direct message, and its payload replaces the
stored one. Resolve must still edit the latest post and the original DM.
"""

from types import SimpleNamespace

from app.modules.db import notifications_repo
from app.modules.db.models import AlertGroup
from app.notifiers.telegram import bot as bot_module
from app.notifiers.telegram.direct import DIRECT_PAYLOAD_KEY
from app.services.notifications.delivery import notify_alert
from tests.factories import (
    attach_channel,
    create_channel,
    create_group,
    create_route,
    create_team,
    create_user,
)


CHANNEL_CHAT_ID = "-100700"


class FakeTelegramBot:
    def __init__(self):
        self.sent = []
        self.edited_text = []
        self._next_message_id = 2000

    def send_message(self, **kwargs):
        self._next_message_id += 1
        self.sent.append({**kwargs, "message_id": self._next_message_id})
        return SimpleNamespace(
            message_id=self._next_message_id,
            chat=SimpleNamespace(id=kwargs["chat_id"], username=None),
        )

    def edit_message_text(self, **kwargs):
        self.edited_text.append(kwargs)

    def direct_messages(self):
        return [item for item in self.sent if str(item["chat_id"]) != CHANNEL_CHAT_ID]

    def channel_posts(self):
        return [item for item in self.sent if str(item["chat_id"]) == CHANNEL_CHAT_ID]


def _world():
    group = create_group()
    team = create_team(group)
    assignee = create_user(group=group, is_admin=True)
    assignee.telegram_user_id = "7070"
    assignee.save()
    route = create_route(team)
    channel = create_channel(
        group,
        team,
        channel_type="telegram",
        config={"bot_token": "123456:PERSIST", "chat_id": CHANNEL_CHAT_ID},
    )
    attach_channel(route, channel)
    alert = AlertGroup.create(
        team=team,
        route=route,
        assignee=assignee,
        source="pytest",
        group_key_hash="hash-persist",
        group_key="key-persist",
        title="PersistenceAlert",
        message="test",
        severity="critical",
        status="firing",
        priority_slug="p1",
    )
    return SimpleNamespace(assignee=assignee, channel=channel, alert=alert)


def _delivery(world):
    return notifications_repo.get_notification(
        group_id=world.alert.id,
        channel_id=world.channel.id,
    )


def _legacy_delivery(world, bot):
    assert notify_alert(world.alert, "notification", enqueue_rules=False) == 1
    post = _delivery(world)
    stored = {"chat_id": "7070", "message_id": 1899, "user_id": world.assignee.id,
              "post_url": "https://t.me/c/700/1898"}
    post.provider_payload = {**post.provider_payload, DIRECT_PAYLOAD_KEY: stored}
    post.save()
    return stored


def test_update_keeps_the_original_dm_and_resolve_edits_both(db, monkeypatch):
    world = _world()
    bot = FakeTelegramBot()
    monkeypatch.setattr(bot_module, "get_telegram_bot", lambda token: bot)

    original_dm = _legacy_delivery(world, bot)

    world.alert.message = "updated message"
    world.alert.save()

    assert notify_alert(world.alert, "update", enqueue_rules=False) == 1

    assert not bot.direct_messages()
    assert len(bot.channel_posts()) == 2
    latest_post = bot.channel_posts()[-1]

    row = _delivery(world)
    assert str(row.external_message_id) == str(latest_post["message_id"])
    stored = row.provider_payload[DIRECT_PAYLOAD_KEY]
    assert str(stored["chat_id"]) == "7070"
    assert stored["message_id"] == original_dm["message_id"]
    assert stored["user_id"] == world.assignee.id

    world.alert = AlertGroup.get_by_id(world.alert.id)
    world.alert.status = "resolved"
    world.alert.save()

    assert notify_alert(world.alert, "resolved", enqueue_rules=False) == 1

    edited = {(str(item["chat_id"]), str(item["message_id"])) for item in bot.edited_text}
    assert edited == {
        (CHANNEL_CHAT_ID, str(latest_post["message_id"])),
        ("7070", str(original_dm["message_id"])),
    }
    assert len(bot.edited_text) == 2
    dm_edit = next(item for item in bot.edited_text if str(item["chat_id"]) == "7070")
    assert "resolved" in dm_edit["text"].lower()


def test_carried_reference_is_not_refreshed_for_a_new_assignee(db, monkeypatch):
    world = _world()
    bot = FakeTelegramBot()
    monkeypatch.setattr(bot_module, "get_telegram_bot", lambda token: bot)

    _legacy_delivery(world, bot)
    notify_alert(world.alert, "update", enqueue_rules=False)

    successor = create_user(group=world.alert.team.group, is_admin=True)
    successor.telegram_user_id = "7171"
    successor.save()
    world.alert = AlertGroup.get_by_id(world.alert.id)
    world.alert.assignee = successor
    world.alert.status = "resolved"
    world.alert.save()

    notify_alert(world.alert, "resolved", enqueue_rules=False)

    assert [str(item["chat_id"]) for item in bot.edited_text] == [CHANNEL_CHAT_ID]

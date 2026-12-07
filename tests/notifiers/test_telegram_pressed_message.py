"""Which message a button press refreshes, and with which template.

The action services refresh the post and the direct message stored in the
delivery row. The callback handler refreshes only a message they do not know:
an older channel post, with the public template, or a direct message that
belongs to the currently authorized assignee. Any other chat is left alone.
"""

from types import SimpleNamespace

from app.modules.db import notifications_repo
from app.modules.db.models import AlertGroup, NotificationChannel, NotificationTemplate
from app.notifiers.telegram import bot as bot_module
from app.notifiers.telegram import poller as poller_module
from app.notifiers.telegram.actions import build_telegram_action_data
from tests.factories import (
    create_channel,
    create_group,
    create_route,
    create_team,
    create_user,
)


CHANNEL_CHAT_ID = -100900
OLDER_POST_ID = 41
LATEST_POST_ID = 42


class FakeTelegramBot:
    def __init__(self):
        self.edited_text = []
        self.answers = []

    def edit_message_text(self, **kwargs):
        self.edited_text.append(kwargs)

    def answer_callback_query(self, callback_query_id, text=None, show_alert=False):
        self.answers.append(text)

    def edits_of(self, chat_id):
        return [item for item in self.edited_text if str(item["chat_id"]) == str(chat_id)]


def _world(monkeypatch):
    group = create_group()
    team = create_team(group)
    assignee = create_user(group=group, is_admin=True)
    assignee.telegram_user_id = "9191"
    assignee.save()
    route = create_route(team)
    channel = create_channel(
        group,
        team,
        channel_type="telegram",
        config={"bot_token": "123456:PRESS", "chat_id": str(CHANNEL_CHAT_ID)},
    )
    alert = AlertGroup.create(
        team=team,
        route=route,
        assignee=assignee,
        source="pytest",
        group_key_hash="hash-press",
        group_key="key-press",
        title="PressedAlert",
        message="test",
        severity="critical",
        status="firing",
        priority_slug="p1",
    )
    notifications_repo.save_notification(
        group_id=alert.id,
        channel_id=channel.id,
        provider="telegram",
        external_message_id=str(LATEST_POST_ID),
        external_channel_id=str(CHANNEL_CHAT_ID),
        event_type="reminder",
        provider_payload={"chat_id": CHANNEL_CHAT_ID, "message_id": LATEST_POST_ID},
    )
    bot = FakeTelegramBot()
    monkeypatch.setattr(bot_module, "get_telegram_bot", lambda token: bot)
    monkeypatch.setattr(poller_module, "get_telegram_bot", lambda token: bot)
    return SimpleNamespace(group=group, assignee=assignee, channel=channel, alert=alert, bot=bot)


def _press(world, chat, message_id, telegram_user_id=9191, *, action="ack"):
    callback = SimpleNamespace(
        id=f"cb-{message_id}",
        data=build_telegram_action_data(action, world.alert.id, world.channel.id),
        from_user=SimpleNamespace(id=telegram_user_id),
        message=SimpleNamespace(chat=chat, message_id=message_id, reply_markup=None),
    )
    poller_module.handle_telegram_callback(world.channel, callback)


def _channel_chat():
    return SimpleNamespace(id=CHANNEL_CHAT_ID, type="channel", username=None)


def test_resolve_button_returns_classification_prompt(db, monkeypatch, classification_prompt):
    world = _world(monkeypatch)
    team = world.alert.team
    team.classification_policy = "required_before_manual_close"
    team.save()

    _press(world, _channel_chat(), LATEST_POST_ID, action="resolve")

    assert world.bot.answers == [classification_prompt]
    assert not world.bot.edited_text


def test_ack_on_the_latest_post_edits_it_once(db, monkeypatch):
    world = _world(monkeypatch)

    _press(world, _channel_chat(), LATEST_POST_ID)

    edits = world.bot.edits_of(CHANNEL_CHAT_ID)
    assert [int(item["message_id"]) for item in edits] == [LATEST_POST_ID]
    assert "<b>Journal:</b>" not in edits[0]["text"]


def test_ack_on_an_older_post_updates_both_posts_once(db, monkeypatch):
    world = _world(monkeypatch)

    _press(world, _channel_chat(), OLDER_POST_ID)

    edits = world.bot.edits_of(CHANNEL_CHAT_ID)
    assert sorted(int(item["message_id"]) for item in edits) == [OLDER_POST_ID, LATEST_POST_ID]
    for item in edits:
        assert "<b>Journal:</b>" not in item["text"]
        assert "ACKNOWLEDGED" in item["text"]
        assert item["reply_markup"] is not None


def test_ack_on_older_post_uses_the_channel_template_for_both_posts(db, monkeypatch):
    world = _world(monkeypatch)
    template = NotificationTemplate.create(
        team=world.channel.team_id, name="Brief", kind="message", body="On-call: {{ event.type }}",
    )
    # Polling started before the channel switched templates.
    NotificationChannel.update(template=template).where(NotificationChannel.id == world.channel.id).execute()

    _press(world, _channel_chat(), OLDER_POST_ID)

    edits = world.bot.edits_of(CHANNEL_CHAT_ID)
    assert sorted(int(item["message_id"]) for item in edits) == [OLDER_POST_ID, LATEST_POST_ID]
    assert all(item["text"] == "On-call: acknowledged" for item in edits)
    assert all(item["reply_markup"] is not None for item in edits)


def test_older_post_is_left_alone_if_the_channel_destination_changed(db, monkeypatch):
    world = _world(monkeypatch)
    config = {**world.channel.config, "chat_id": "-100901"}
    NotificationChannel.update(config=config).where(NotificationChannel.id == world.channel.id).execute()

    _press(world, _channel_chat(), OLDER_POST_ID)

    assert AlertGroup.get_by_id(world.alert.id).status == "acknowledged"
    assert all(int(item["message_id"]) != OLDER_POST_ID for item in world.bot.edited_text)


def test_unrecognized_group_chat_gets_no_private_journal(db, monkeypatch):
    world = _world(monkeypatch)

    _press(world, SimpleNamespace(id=-555, type="supergroup", username=None), 7)

    assert AlertGroup.get_by_id(world.alert.id).status == "acknowledged"
    assert world.bot.edits_of(-555) == []


def test_authorized_assignee_private_message_is_refreshed(db, monkeypatch):
    world = _world(monkeypatch)

    _press(world, SimpleNamespace(id=9191, type="private"), 77)

    private = world.bot.edits_of(9191)
    assert len(private) == 1
    assert int(private[0]["message_id"]) == 77
    assert "<b>Journal:</b>" in private[0]["text"]


def test_former_assignee_private_message_is_left_untouched(db, monkeypatch):
    world = _world(monkeypatch)
    former = world.assignee
    successor = create_user(group=world.group, is_admin=True)
    successor.telegram_user_id = "9292"
    successor.save()
    world.alert.assignee = successor
    world.alert.save()

    _press(
        world,
        SimpleNamespace(id=int(former.telegram_user_id), type="private"),
        78,
        telegram_user_id=int(former.telegram_user_id),
    )

    assert AlertGroup.get_by_id(world.alert.id).status == "acknowledged"
    assert world.bot.edits_of(former.telegram_user_id) == []

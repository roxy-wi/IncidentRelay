import pytest

from app.modules.db import channels_repo
from app.notifiers.mattermost.notifier import MattermostNotifier
from app.services.channel_config import CHANNEL_SECRET_PLACEHOLDER
from app.settings import Config
from tests.factories import (
    create_channel, create_group, create_impact_alert_group, create_service, create_team,
)


BOT_CONFIG = {"api_url": "https://mattermost.example", "bot_token": "test-token", "channel_id": "ops"}


def test_new_channel_keys_survive_edits_and_change_on_recreation(client, auth_headers):
    team = create_team(create_group())
    payload = {"team_id": team.id, "channel_type": "mattermost", "name": "Ops", "config": BOT_CONFIG}

    def create(name):
        response = client.post("/api/channels", headers=auth_headers, json={**payload, "name": name})
        assert response.status_code == 201
        body = response.get_json()
        assert body["config"]["callback_secret"] == CHANNEL_SECRET_PLACEHOLDER
        key = channels_repo.get_channel(body["id"]).config["callback_secret"]
        assert key and key != Config.MATTERMOST_ACTION_SECRET
        return body, key

    _, ops_key = create("Ops")
    body, support_key = create("Support")
    assert ops_key != support_key

    path = f"/api/channels/{body['id']}"
    for config in (body["config"], BOT_CONFIG, {**BOT_CONFIG, "callback_secret": ""}):
        result = client.put(path, headers=auth_headers, json={**payload, "name": "Support", "config": config})
        assert result.status_code == 200
        assert channels_repo.get_channel(body["id"]).config["callback_secret"] == support_key

    assert client.delete(path, headers=auth_headers).status_code == 200
    restored, restored_key = create("Support")
    assert restored["id"] == body["id"]
    assert restored_key not in (ops_key, support_key)


def test_webhook_gets_a_callback_key_only_when_switched_to_bot(client, auth_headers):
    team = create_team(create_group())
    payload = {"team_id": team.id, "name": "Ops", "channel_type": "mattermost"}
    response = client.post("/api/channels", headers=auth_headers, json={
        **payload, "config": {"webhook_url": "https://mattermost.example/hooks/test"},
    })
    assert response.status_code == 201
    channel_id = response.get_json()["id"]
    assert "callback_secret" not in channels_repo.get_channel(channel_id).config
    response = client.put(f"/api/channels/{channel_id}", headers=auth_headers, json={
        **payload, "config": {**BOT_CONFIG, "callback_secret": "   "},
    })
    assert response.status_code == 200
    assert channels_repo.get_channel(channel_id).config["callback_secret"].strip()


@pytest.mark.parametrize("legacy", [True, False], ids=["legacy-global-key", "new-channel-key"])
def test_buttons_use_the_channel_key_and_survive_ordinary_edits(
    client, auth_headers, admin_user, monkeypatch, legacy,
):
    group = create_group()
    team = create_team(group)
    alert = create_impact_alert_group(team=team, service=create_service(team))
    admin_user.mattermost_user_id = "test-responder"
    admin_user.save()
    config = BOT_CONFIG if legacy else {**BOT_CONFIG, "callback_secret": "explicit-channel-key"}
    payload = {"team_id": team.id, "name": "Operations", "channel_type": "mattermost", "config": config}
    if legacy:
        channel = create_channel(group, team, channel_type="mattermost", config=config)
    else:
        response = client.post("/api/channels", headers=auth_headers, json=payload)
        assert response.status_code == 201
        channel = channels_repo.get_channel(response.get_json()["id"])
        assert channel.config["callback_secret"] == config["callback_secret"]

    button = MattermostNotifier()._actions(channel, alert)[0]["integration"]["context"]
    path = f"/api/channels/{channel.id}"
    result = client.put(path, headers=auth_headers, json={**payload, "config": BOT_CONFIG})
    assert result.status_code == 200
    if legacy:
        assert not channels_repo.get_channel(channel.id).config.get("callback_secret")
    else:
        monkeypatch.setattr(Config, "MATTERMOST_ACTION_SECRET", "changed-global-key")
    callback = {"context": button, "user_id": admin_user.mattermost_user_id}
    assert client.post("/api/integrations/mattermost/actions", json=callback).status_code == 200

    rotated = {**payload, "config": {**BOT_CONFIG, "callback_secret": "rotated-channel-key"}}
    assert client.put(path, headers=auth_headers, json=rotated).status_code == 200
    assert client.post("/api/integrations/mattermost/actions", json=callback).status_code == 403


def test_resolve_button_returns_classification_prompt(client, admin_user, classification_prompt):
    team = create_team(create_group())
    team.classification_policy = "required_before_manual_close"
    team.save()
    alert = create_impact_alert_group(team=team, service=create_service(team))
    channel = create_channel(team.group, team, channel_type="mattermost", config=BOT_CONFIG)
    admin_user.mattermost_user_id = "test-responder"
    admin_user.save()

    button = next(b for b in MattermostNotifier()._actions(channel, alert) if b["name"] == "Resolve")
    response = client.post("/api/integrations/mattermost/actions", json={
        "context": button["integration"]["context"], "user_id": admin_user.mattermost_user_id,
    })

    assert response.status_code == 200
    assert response.get_json() == {"ephemeral_text": classification_prompt}

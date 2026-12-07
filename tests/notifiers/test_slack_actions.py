import hashlib
import hmac
import json
import time
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.parse import urlencode

from app.notifiers.slack import actions as slack_actions
from app.services.alerts.review_policy import ClassificationRequired


SIGNING_SECRET = "test-signing-secret"
SLACK_CHANNEL_ID = "C0123456789"


def make_action_body(
    *,
    action="acknowledge",
    alert_id=345,
    local_channel_id=12,
    slack_channel_id=SLACK_CHANNEL_ID,
    slack_user_id="U0123456789",
):
    payload = {
        "type": "block_actions",
        "user": {
            "id": slack_user_id,
        },
        "channel": {
            "id": slack_channel_id,
        },
        "actions": [
            {
                "action_id": (
                    f"incidentrelay_{action}"
                ),
                "value": json.dumps(
                    {
                        "action": action,
                        "alert_id": alert_id,
                        "channel_id": local_channel_id,
                    },
                    separators=(",", ":"),
                ),
            }
        ],
    }

    return urlencode(
        {
            "payload": json.dumps(
                payload,
                separators=(",", ":"),
            )
        }
    ).encode("utf-8")


def sign_body(
    body,
    timestamp,
    secret=SIGNING_SECRET,
):
    base_string = (
        f"v0:{timestamp}:"
    ).encode("utf-8") + body

    digest = hmac.new(
        secret.encode("utf-8"),
        base_string,
        hashlib.sha256,
    ).hexdigest()

    return f"v0={digest}"


def install_action_mocks(
    monkeypatch,
    *,
    channel_team_id=22,
    alert_team_id=22,
):
    channel = SimpleNamespace(
        id=12,
        team_id=channel_team_id,
        enabled=True,
        channel_type="slack",
        config={
            "mode": "bot_api",
            "bot_token": "xoxb-test-token",
            "channel_id": SLACK_CHANNEL_ID,
            "signing_secret": SIGNING_SECRET,
        },
    )

    alert = SimpleNamespace(
        id=345,
        team_id=alert_team_id,
        status="firing",
    )

    user = SimpleNamespace(
        id=7,
    )

    monkeypatch.setattr(
        slack_actions.channels_repo,
        "get_channel",
        lambda channel_id: channel,
    )
    monkeypatch.setattr(
        slack_actions.alerts_repo,
        "get_alert_group",
        lambda alert_id: alert,
    )
    monkeypatch.setattr(
        slack_actions.users_repo,
        "get_user_by_slack_id",
        lambda slack_user_id: user,
    )
    monkeypatch.setattr(
        slack_actions,
        "can_respond_team",
        lambda candidate, team_id: candidate.id == user.id and team_id == alert_team_id,
    )

    return channel, alert, user


def test_slack_action_acknowledges_alert(
    client,
    monkeypatch,
):
    _, alert, user = install_action_mocks(
        monkeypatch
    )
    calls = []

    def fake_acknowledge(
        alert_id,
        user_id=None,
        source=None,
    ):
        calls.append(
            {
                "alert_id": alert_id,
                "user_id": user_id,
            }
        )
        alert.status = "acknowledged"
        return alert

    monkeypatch.setattr(
        slack_actions,
        "acknowledge_alert",
        fake_acknowledge,
    )

    timestamp = str(int(time.time()))
    body = make_action_body()

    response = client.post(
        "/api/integrations/slack/actions",
        data=body,
        content_type=(
            "application/x-www-form-urlencoded"
        ),
        headers={
            "X-Slack-Request-Timestamp": timestamp,
            "X-Slack-Signature": sign_body(
                body,
                timestamp,
            ),
        },
    )

    assert response.status_code == 200
    assert response.get_json() == {
        "ok": True,
        "action": "acknowledge",
        "alert_id": alert.id,
        "user_id": user.id,
    }
    assert calls == [
        {
            "alert_id": alert.id,
            "user_id": user.id,
        }
    ]


def test_slack_action_resolves_alert(
    client,
    monkeypatch,
):
    _, alert, user = install_action_mocks(
        monkeypatch
    )
    calls = []

    def fake_resolve(
        alert_id,
        user_id=None,
        source=None,
    ):
        calls.append(
            {
                "alert_id": alert_id,
                "user_id": user_id,
            }
        )
        alert.status = "resolved"
        return alert

    monkeypatch.setattr(
        slack_actions,
        "resolve_alert",
        fake_resolve,
    )

    timestamp = str(int(time.time()))
    body = make_action_body(
        action="resolve"
    )

    response = client.post(
        "/api/integrations/slack/actions",
        data=body,
        content_type=(
            "application/x-www-form-urlencoded"
        ),
        headers={
            "X-Slack-Request-Timestamp": timestamp,
            "X-Slack-Signature": sign_body(
                body,
                timestamp,
            ),
        },
    )

    assert response.status_code == 200
    assert response.get_json()["action"] == "resolve"
    assert calls == [
        {
            "alert_id": alert.id,
            "user_id": user.id,
        }
    ]


def test_resolve_action_returns_classification_prompt(client, monkeypatch, classification_prompt):
    install_action_mocks(monkeypatch)
    monkeypatch.setattr(slack_actions, "resolve_alert", Mock(side_effect=ClassificationRequired()))
    timestamp = str(int(time.time()))
    body = make_action_body(action="resolve")
    response = client.post(
        "/api/integrations/slack/actions",
        data=body,
        content_type="application/x-www-form-urlencoded",
        headers={"X-Slack-Request-Timestamp": timestamp, "X-Slack-Signature": sign_body(body, timestamp)},
    )
    assert response.status_code == 409
    assert response.get_json() == {"error": "classification_required", "message": classification_prompt}


def test_slack_action_rejects_invalid_signature(
    client,
    monkeypatch,
):
    install_action_mocks(monkeypatch)

    called = False

    def fake_acknowledge(*args, **kwargs):
        nonlocal called
        called = True

    monkeypatch.setattr(
        slack_actions,
        "acknowledge_alert",
        fake_acknowledge,
    )

    timestamp = str(int(time.time()))
    body = make_action_body()

    response = client.post(
        "/api/integrations/slack/actions",
        data=body,
        content_type=(
            "application/x-www-form-urlencoded"
        ),
        headers={
            "X-Slack-Request-Timestamp": timestamp,
            "X-Slack-Signature": "v0=invalid",
        },
    )

    assert response.status_code == 403
    assert (
        response.get_json()["error"]
        == "invalid_signature"
    )
    assert called is False


def test_slack_action_rejects_expired_request(
    client,
    monkeypatch,
):
    install_action_mocks(monkeypatch)

    timestamp = str(
        int(time.time()) - 301
    )
    body = make_action_body()

    response = client.post(
        "/api/integrations/slack/actions",
        data=body,
        content_type=(
            "application/x-www-form-urlencoded"
        ),
        headers={
            "X-Slack-Request-Timestamp": timestamp,
            "X-Slack-Signature": sign_body(
                body,
                timestamp,
            ),
        },
    )

    assert response.status_code == 403
    assert (
        response.get_json()["error"]
        == "stale_request"
    )


def test_slack_action_rejects_other_team_alert(
    client,
    monkeypatch,
):
    install_action_mocks(
        monkeypatch,
        channel_team_id=22,
        alert_team_id=23,
    )

    timestamp = str(int(time.time()))
    body = make_action_body()

    response = client.post(
        "/api/integrations/slack/actions",
        data=body,
        content_type=(
            "application/x-www-form-urlencoded"
        ),
        headers={
            "X-Slack-Request-Timestamp": timestamp,
            "X-Slack-Signature": sign_body(
                body,
                timestamp,
            ),
        },
    )

    assert response.status_code == 403
    assert (
        response.get_json()["error"]
        == "action_rejected"
    )


def test_slack_action_rejects_wrong_slack_channel(
    client,
    monkeypatch,
):
    install_action_mocks(monkeypatch)

    timestamp = str(int(time.time()))
    body = make_action_body(
        slack_channel_id="C9999999999"
    )

    response = client.post(
        "/api/integrations/slack/actions",
        data=body,
        content_type=(
            "application/x-www-form-urlencoded"
        ),
        headers={
            "X-Slack-Request-Timestamp": timestamp,
            "X-Slack-Signature": sign_body(
                body,
                timestamp,
            ),
        },
    )

    assert response.status_code == 403
    assert (
        response.get_json()["error"]
        == "action_rejected"
    )


def make_action_payload(**kwargs):
    body = make_action_body(**kwargs)
    from urllib.parse import parse_qs
    return json.loads(parse_qs(body.decode("utf-8"))["payload"][0])


def test_slack_socket_action_acknowledges_alert(monkeypatch):
    channel, alert, user = install_action_mocks(monkeypatch)
    channel.config["connection_mode"] = "socket_mode"
    channel.config["app_token"] = "xapp-test-token"
    channel.config.pop("signing_secret", None)
    calls = []

    def fake_acknowledge(alert_id, user_id=None, source=None):
        calls.append((alert_id, user_id))
        return alert

    monkeypatch.setattr(slack_actions, "acknowledge_alert", fake_acknowledge)

    result = slack_actions.handle_slack_socket_action(
        payload=make_action_payload(),
        app_token="xapp-test-token",
    )

    assert result["ok"] is True
    assert calls == [(alert.id, user.id)]


def test_slack_socket_action_rejects_other_app(monkeypatch):
    channel, _, _ = install_action_mocks(monkeypatch)
    channel.config["connection_mode"] = "socket_mode"
    channel.config["app_token"] = "xapp-test-token"
    channel.config.pop("signing_secret", None)

    try:
        slack_actions.handle_slack_socket_action(
            payload=make_action_payload(),
            app_token="xapp-other-token",
        )
    except slack_actions.SlackActionError as exc:
        assert exc.error == "action_rejected"
    else:
        raise AssertionError("expected SlackActionError")


def test_slack_action_shelves_alert(client, monkeypatch):
    _, alert, user = install_action_mocks(monkeypatch)
    calls = []

    def fake_shelve(alert_id, *, user_id=None, duration_seconds=None, source=None):
        calls.append((alert_id, user_id, duration_seconds, source))
        return alert, SimpleNamespace(id=1)

    monkeypatch.setattr(slack_actions, "shelve_alert_group", fake_shelve)

    timestamp = str(int(time.time()))
    body = make_action_body(action="shelve")
    response = client.post(
        "/api/integrations/slack/actions",
        data=body,
        content_type="application/x-www-form-urlencoded",
        headers={
            "X-Slack-Request-Timestamp": timestamp,
            "X-Slack-Signature": sign_body(body, timestamp),
        },
    )

    assert response.status_code == 200
    assert response.get_json()["action"] == "shelve"
    assert calls == [(alert.id, user.id, 3600, "slack")]


def test_slack_action_unshelves_alert(client, monkeypatch):
    _, alert, user = install_action_mocks(monkeypatch)
    calls = []

    def fake_unshelve(alert_id, *, user_id=None, source=None):
        calls.append((alert_id, user_id, source))
        return alert, SimpleNamespace(id=1)

    monkeypatch.setattr(slack_actions, "unshelve_alert_group", fake_unshelve)

    timestamp = str(int(time.time()))
    body = make_action_body(action="unshelve")
    response = client.post(
        "/api/integrations/slack/actions",
        data=body,
        content_type="application/x-www-form-urlencoded",
        headers={
            "X-Slack-Request-Timestamp": timestamp,
            "X-Slack-Signature": sign_body(body, timestamp),
        },
    )

    assert response.status_code == 200
    assert response.get_json()["action"] == "unshelve"
    assert calls == [(alert.id, user.id, "slack")]

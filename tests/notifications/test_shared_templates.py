"""Reusable templates through the Channels API and real notifier entry points."""

from types import SimpleNamespace
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import MagicMock, Mock

import pytest

from app.api.openapi.spec import build_openapi_spec
from app.login import create_access_token
from app.modules.db.models import AuditLog, Incident, IncidentAlertGroupLink, NotificationChannel, UserGroup
from app.modules.db import notifications_repo, routes_repo, tokens_repo
from app.modules.token_hashing import hash_token
from app.notifiers.email.notifier import EmailNotifier
from app.notifiers.slack.notifier import SlackNotifier
from app.notifiers.telegram.notifier import TelegramNotifier
from app.services.notifications.templates import channel_content
from app.services.notifications.delivery import notify_alert
from tests.factories import (
    create_alert,
    create_group,
    create_impact_alert_group,
    create_route,
    create_service,
    create_team,
    create_user,
)


URL = "/api/channels/templates"


@pytest.fixture
def signals():
    team = create_team(create_group())
    route = create_route(team)
    group = create_impact_alert_group(team=team, service=create_service(team), route=route)
    for instance in ("first", "second"):
        alert = create_alert(route)
        alert.group = group
        alert.labels = {"instance": instance, "flag": False, "replicas": 3, "token": "private-metadata"}
        alert.payload = {
            "annotations": {
                "description": '<node> "db"\n' + instance,
                "runbook_url": "https://example.org/ops?a=1&b=2",
            }
        }
        alert.save()
    group.common_labels = {"replicas": 3}
    group.save()
    return group


def create_definition(client, headers, team_id, **extra):
    response = client.post(
        URL,
        headers=headers,
        json={
            "team_id": team_id,
            "name": "On-call",
            "subject": "[{{ priority }}] {{ title }}",
            "body": "{{ event.type }} {{ labels.instance }} {{ annotations.description }} {{ annotations.runbook_url }}",
            **extra,
        },
    )
    assert response.status_code == 201, response.json
    return response.json


def channel_payload(team_id, template_id, name, kind="webhook"):
    config = {"webhook_url": "https://example.org/hook"} if kind == "webhook" else {}
    return {
        "team_id": team_id,
        "template_id": template_id,
        "name": name,
        "channel_type": kind,
        "config": config,
    }


def test_library_lists_only_accessible_teams(client, admin_headers):
    group = create_group()
    second_group = create_group()
    teams = [create_team(group), create_team(second_group), create_team(create_group())]
    for team in teams:
        create_definition(client, admin_headers, team.id, enabled=team != teams[0])
    editor = create_user(group=group)
    UserGroup.create(user=editor, group=second_group, role="editor", active=True)
    headers = {"Authorization": "Bearer " + create_access_token(editor)[0]}
    rows = client.get(URL, headers=headers)
    assert rows.status_code == 200
    assert {row["team_id"] for row in rows.json} == {team.id for team in teams[:2]}
    assert {row["team_name"] for row in rows.json if row["can_edit"]} == {team.name for team in teams[:2]}
    assert len(client.get(URL, query_string={"team_id": teams[0].id}, headers=headers).json) == 1
    assert client.get(URL + "?team_id=invalid", headers=headers).status_code == 400

    key = "template-library-test-token"
    tokens_repo.create_api_token(
        "Library", key[:8], hash_token(key), ["channels:read"], team_id=teams[1].id, user_id=editor.id,
    )
    bounded = client.get(URL, headers={"Authorization": "Bearer " + key})
    assert bounded.status_code == 200
    assert [row["team_id"] for row in bounded.json] == [teams[1].id]
    assert bounded.json[0]["can_edit"] is False


def test_shared_assignment_revision_access_and_deletion(client, admin_headers, signals):
    team = signals.team
    template = create_definition(client, admin_headers, team.id)
    detail = URL + "/" + str(template["id"])
    one, two = [channel_payload(team.id, template["id"], name) for name in ("primary", "backup")]
    first = client.post("/api/channels", headers=admin_headers, json=one)
    assert first.status_code == 201, first.json
    assert client.post("/api/channels", headers=admin_headers, json=two).status_code == 201
    stranger = create_team(create_group())
    outsider = create_user(group=stranger.group)
    headers = {"Authorization": "Bearer " + create_access_token(outsider)[0]}
    assert client.get(URL + f"?team_id={team.id}", headers=headers).status_code == 403
    assert (
        client.post("/api/channels", headers=admin_headers, json={**one, "team_id": stranger.id}).status_code
        == 400
    )
    updated = {key: value for key, value in template.items() if key not in {"id", "channel_types"}}
    updated.update(enabled=False, subject="New title")
    assert client.put(detail, headers=admin_headers, json=updated).status_code == 200
    assert client.put(detail, headers=admin_headers, json=updated).status_code == 409
    assert (
        client.post("/api/channels", headers=admin_headers, json={**one, "name": "third"}).status_code == 400
    )
    for row in NotificationChannel.select():
        assert channel_content(row, signals, "resolved").subject == "New title"
    assert client.delete(detail + f"?team_id={team.id}&version=2", headers=admin_headers).status_code == 409
    # Older clients omit the new field when editing.
    one.pop("template_id")
    endpoint = "/api/channels/" + str(first.json["id"])
    assert client.put(endpoint, headers=admin_headers, json=one).json["template_id"] == template["id"]
    assert (
        client.put(endpoint, headers=admin_headers, json={**one, "template_id": None}).json["template_id"]
        is None
    )
    other = NotificationChannel.get(name="backup")
    assert client.delete(f"/api/channels/{other.id}", headers=admin_headers).status_code == 200
    assert client.delete(detail + f"?team_id={team.id}&version=2", headers=admin_headers).status_code == 200
    assert all(
        "body" not in audit.data
        for audit in AuditLog.select().where(AuditLog.object_type == "notification_template")
    )


@pytest.mark.parametrize("event", ["notification", "resolved", "acknowledged", "reminder", "escalation"])
def test_preview_matches_delivery_and_keeps_actions(client, admin_headers, signals, monkeypatch, event):
    template = create_definition(client, admin_headers, signals.team_id)
    channel = NotificationChannel.create(
        team=signals.team, name="Telegram", channel_type="telegram", template=template["id"], config={}
    )
    draft = {key: template[key] for key in ("team_id", "kind", "subject", "body")}
    response = client.post(
        URL + "/preview",
        headers=admin_headers,
        json={
            **draft,
            "event_type": event,
            "alert_group_id": signals.id,
            "channel_id": channel.id,
        },
    )
    assert response.status_code == 200, response.json
    rendered = response.json["result"]
    assert rendered["body"].startswith(event + ' second <node> "db"\nsecond')
    sent = Mock()
    monkeypatch.setattr("app.notifiers.telegram.notifier.send_telegram_alert", sent)
    monkeypatch.setattr("app.notifiers.telegram.notifier.update_telegram_alert", sent)
    TelegramNotifier().send(channel, signals, "original", event)
    html = sent.call_args.args[2]
    assert "&lt;node&gt;" in html and '<a href="https://example.org/ops?a=1&amp;b=2">' in html
    assert rendered["subject"] in html
    TelegramNotifier().update(channel, signals, "original", SimpleNamespace(), event)
    assert sent.call_args.args[2] == html
    channel.channel_type = "slack"
    slack = SlackNotifier()
    monkeypatch.setattr(slack, "_actions", lambda *_: {"type": "actions"})
    payload = slack._build_message_payload(channel, signals, "original", event)
    assert payload["blocks"][-1]["type"] == "actions"
    assert "&lt;node&gt;" in payload["blocks"][0]["text"]["text"]


def test_structured_payload_types_failure_and_team_visibility(client, admin_headers, signals, monkeypatch):
    body = {
        "fields": {
            "summary": "{{ title }}",
            "description": "{{ annotations.description }}",
            "options": [
                "{{ labels.replicas }}",
                "{{ labels.flag }}",
                "{{ group.common_labels }}",
                "{{ incident.id }}",
                "{{ labels.absent | default('missing') }}",
            ],
        }
    }
    template = create_definition(client, admin_headers, signals.team_id, kind="json", subject="", body=body)
    channel = NotificationChannel.create(
        team=signals.team,
        name="Hook",
        channel_type="webhook",
        config={"webhook_url": "https://example.org/hook"},
        template=template["id"],
    )
    other = create_team(create_group())
    IncidentAlertGroupLink.create(
        incident=Incident.create(team=other, title="Other team"), alert_group=signals
    )
    draft = {"team_id": signals.team_id, "kind": "json", "body": body, "alert_group_id": signals.id}
    preview = client.post(URL + "/preview", headers=admin_headers, json=draft)
    assert preview.status_code == 200, preview.json
    expected = preview.json["result"]
    assert expected["fields"]["options"] == [3, False, {"replicas": 3}, None, "missing"]
    post = Mock()
    monkeypatch.setattr("app.notifiers.plugins.safe_request", post)
    routes_repo.link_route_channel(signals.route_id, channel.id)
    assert notify_alert(signals, enqueue_rules=False) == 1
    assert post.call_args.kwargs["json"] == expected
    channel.template.body = {"required": "{{ labels.absent }}"}
    channel.template.save()
    report = notify_alert(signals, "resolved", enqueue_rules=False, report_channels=True)
    assert report["channels"][channel.id]["status"] == "failed"
    assert "body.required" in notifications_repo.get_notification(signals.id, channel.id).last_error
    assert post.call_count == 1
    incompatible = channel_payload(signals.team_id, template["id"], "mail", "email")
    assert client.post("/api/channels", headers=admin_headers, json=incompatible).status_code == 400
    assert (
        client.post(URL + "/preview", headers=admin_headers, json={**draft, "team_id": other.id}).status_code
        == 404
    )


def test_validation_preview_masking_and_fallback(client, admin_headers, signals):
    draft = {"team_id": signals.team_id, "body": "{{ labels.token }}"}
    live = client.post(URL + "/preview", headers=admin_headers, json={**draft, "alert_group_id": signals.id})
    assert live.status_code == 200 and "private-metadata" not in live.json["result"]["body"]
    sample = client.post(
        URL + "/preview", headers=admin_headers, json={**draft, "body": "{{ labels.instance }}"}
    )
    assert sample.status_code == 200 and sample.json["result"]["body"] == "db-01"
    for invalid in ("{{ channel.config.bot_token }}", "{{ labels.instance | unsupported }}", "{{ missing"):
        assert (
            client.post(
                URL, headers=admin_headers, json={**draft, "name": "Bad", "body": invalid}
            ).status_code
            == 400
        )
    template = create_definition(client, admin_headers, signals.team_id, body="{{ labels.absent }}")
    channel = NotificationChannel.create(
        team=signals.team, name="Channel", channel_type="telegram", template=template["id"]
    )
    assert channel_content(channel, signals, "resolved") is None
    assert (
        client.post(
            URL + "/preview", headers=admin_headers, json={**draft, "body": "{{ labels.absent }}"}
        ).status_code
        == 400
    )
    paths = build_openapi_spec()["paths"]
    assert paths[URL + "/preview"]["post"]["requestBody"]


def test_preview_checks_alert_and_incident_token_scopes(client, admin_user, signals):
    incident = Incident.create(team=signals.team, title="Linked incident")
    IncidentAlertGroupLink.create(incident=incident, alert_group=signals)
    draft = {
        "team_id": signals.team_id,
        "alert_group_id": signals.id,
        "body": "{{ incident.id | default('hidden') }}",
    }
    for index, scopes in enumerate([[], ["alerts:read"], ["alerts:read", "incidents:read"]]):
        key = f"test-preview-credential-{index}"
        tokens_repo.create_api_token(
            "Preview",
            key[:8],
            hash_token(key),
            ["channels:write", *scopes],
            team_id=signals.team_id,
            user_id=admin_user.id,
        )
        response = client.post(URL + "/preview", headers={"Authorization": "Bearer " + key}, json=draft)
        assert response.status_code == (200 if scopes else 403)
        if scopes:
            assert response.json["result"]["body"] == (str(incident.id) if index == 2 else "hidden")


@pytest.mark.parametrize(
    "mode,source", [("fixed", "channel.fixed_recipient"), ("assignee", "assignee.email")]
)
def test_email_subject_recipient_and_preview(client, admin_headers, signals, monkeypatch, mode, source):
    actor = create_user(group=signals.team.group)
    signals.assignee = actor
    signals.save()
    template = create_definition(
        client,
        admin_headers,
        signals.team_id,
        subject="[{{ priority }}] {{ service.name }}",
        body="{{ recipient.kind }} {{ assignee.username }} <tag>",
    )
    config = {"recipient_mode": mode, "recipient_email": "ops@example.org"} if mode == "fixed" else {}
    channel = NotificationChannel.create(
        team=signals.team, name="mail", channel_type="email", template=template["id"], config=config
    )
    smtp = Mock()
    monkeypatch.setattr("app.notifiers.email.notifier.Config.SMTP_HOST", "mail.example.org")
    monkeypatch.setattr("app.notifiers.email.notifier.Config.SMTP_USER", "")
    monkeypatch.setattr("app.notifiers.email.notifier.Config.SMTP_PASSWORD", "")
    connection = MagicMock()
    connection.return_value.__enter__.return_value = smtp
    monkeypatch.setattr("app.notifiers.email.notifier.smtplib.SMTP", connection)
    draft = {k: template[k] for k in ("subject", "body", "team_id")}
    result = client.post(
        URL + "/preview",
        headers=admin_headers,
        json={
            **draft,
            "channel_id": channel.id,
            "alert_group_id": signals.id,
        },
    ).json["result"]
    EmailNotifier().send(channel, signals, "default")
    mail = smtp.send_message.call_args.args[0]
    assert mail["Subject"] == result["subject"]
    assert mail.get_body(preferencelist=("plain",)).get_content().rstrip() == result["body"]
    assert source in result["body"]
    assert "&lt;tag&gt;" in mail.get_body(preferencelist=("html",)).get_content()


def test_two_editors_cannot_overwrite_the_same_revision(client, app, admin_headers, signals):
    template = create_definition(client, admin_headers, signals.team_id)
    before = {key: value for key, value in template.items() if key not in {"id", "channel_types"}}
    barrier = Barrier(2)

    def save(text):
        with app.test_client() as editor:
            barrier.wait(timeout=10)
            return editor.put(
                f"{URL}/{template['id']}", headers=admin_headers, json={**before, "body": text}
            ).status_code

    with ThreadPoolExecutor(max_workers=2) as workers:
        assert sorted(workers.map(save, ["first edit", "second edit"])) == [200, 409]
    rows = client.get(URL + f"?team_id={signals.team_id}", headers=admin_headers).json
    assert rows[0]["version"] == 2 and rows[0]["body"] in {"first edit", "second edit"}
    assert AuditLog.select().where(AuditLog.action == "notification_template.update").count() == 1

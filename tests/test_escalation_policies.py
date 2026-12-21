from datetime import timedelta
from importlib import import_module
from unittest.mock import Mock

import pytest

from app.modules.db import escalation_policies_repo
from app.modules.db.models import (
    AlertEvent,
    AlertGroup,
    EscalationPolicyRule,
    IncidentResponder,
    OnCallRole,
    TeamUser,
    UserNotificationDelivery,
)
from app.services.alerts.assignment import set_alert_group_assignee
from app.services.notifications import rules
from app.services.user_oncall_status import get_user_oncall_status
from app.services.alerts.escalation import maybe_escalate_alert
from app.services.alerts.lifecycle import upsert_alert
from app.services.incidents.manual import create_manual_alert_group
from app.services.incidents.responder_notifications import resolve_responder_recipients
from app.services.alerts.reminders import send_unacked_reminders
import app.services.alerts.escalation as alert_escalation
import app.services.alerts.notification_queue as notification_queue
from app.settings import Config
from tests.factories import (
    add_user_to_team,
    attach_channel,
    create_channel,
    create_escalation_policy,
    create_escalation_policy_rule,
    create_group,
    create_route,
    create_rotation,
    create_rotation_override,
    create_service,
    create_team,
    create_user,
    unique,
)
from app.modules.common import utc_now


def normalized_alert(**overrides):
    data = {
        "source": "alertmanager",
        "team_slug": "sre",
        "external_id": unique("external"),
        "dedup_key": unique("dedup"),
        "title": "DiskFull",
        "message": "/var is 95% full",
        "severity": "critical",
        "labels": {
            "alertname": "DiskFull",
            "severity": "critical",
            "instance": "host1",
            "team": "sre",
        },
        "payload": {"source": "test"},
        "status": "firing",
    }
    data.update(overrides)
    return data


def test_admin_can_create_policy_and_rotation_rule(client, admin_headers, db):
    group = create_group(slug=unique("group"))
    team = create_team(group, slug=unique("team"))
    user = create_user("alice", group)
    add_user_to_team(team, user)
    rotation = create_rotation(team, users=[user])

    response = client.post(
        "/api/escalation-policies",
        json={
            "team_id": team.id,
            "name": "Critical policy",
            "description": "Critical alert chain",
            "enabled": True,
            "repeat_count": 1,
        },
        headers=admin_headers,
    )

    assert response.status_code == 201

    policy = response.get_json()

    assert policy["name"] == "Critical policy"
    assert policy["team_id"] == team.id
    assert policy["repeat_count"] == 1
    assert policy["rules"] == []

    response = client.post(
        f"/api/escalation-policies/{policy['id']}/rules",
        json={
            "position": 1,
            "delay_seconds": 60,
            "target_type": "rotation",
            "target_id": rotation.id,
            "enabled": True,
        },
        headers=admin_headers,
    )

    assert response.status_code == 201

    rule = response.get_json()

    assert rule["policy_id"] == policy["id"]
    assert rule["position"] == 1
    assert rule["delay_seconds"] == 60
    assert rule["target_type"] == "rotation"
    assert rule["target_id"] == rotation.id


def test_policy_rule_rejects_rotation_from_another_team(client, admin_headers, db):
    group = create_group(slug=unique("group"))
    team = create_team(group, slug=unique("team"))
    other_team = create_team(group, slug=unique("other-team"))
    user = create_user("alice", group)
    add_user_to_team(other_team, user)
    rotation = create_rotation(other_team, users=[user])
    policy = create_escalation_policy(team)

    response = client.post(
        f"/api/escalation-policies/{policy.id}/rules",
        json={
            "position": 1,
            "delay_seconds": 60,
            "target_type": "rotation",
            "target_id": rotation.id,
            "enabled": True,
        },
        headers=admin_headers,
    )

    assert response.status_code == 400
    assert response.get_json()["error"] == "rotation_team_mismatch"


def test_policy_rule_rejects_user_outside_team(client, admin_headers, db):
    group = create_group(slug=unique("group"))
    team = create_team(group, slug=unique("team"))
    other_group = create_group(slug=unique("other-group"))
    other_team = create_team(other_group, slug=unique("other-team"))
    outsider = create_user("outsider", other_group)
    add_user_to_team(other_team, outsider)
    policy = create_escalation_policy(team)

    response = client.post(
        f"/api/escalation-policies/{policy.id}/rules",
        json={
            "position": 1,
            "delay_seconds": 60,
            "target_type": "user",
            "target_id": outsider.id,
            "enabled": True,
        },
        headers=admin_headers,
    )

    assert response.status_code == 400
    assert response.get_json()["error"] == "user_team_mismatch"


def test_upsert_alert_with_policy_uses_first_rule_target(monkeypatch, db):
    group = create_group(slug="infra")
    team = create_team(group, slug="sre")
    user = create_user("alice", group)
    add_user_to_team(team, user)
    rotation = create_rotation(team, users=[user])
    policy = create_escalation_policy(team)
    rule = create_escalation_policy_rule(
        policy,
        position=1,
        delay_seconds=60,
        target_type="rotation",
        rotation=rotation,
    )
    route = create_route(team, escalation_policy=policy)
    calls = []

    monkeypatch.setattr(Config, "ALERT_GROUP_WAIT_SECONDS", 0, raising=False)
    monkeypatch.setattr(
        notification_queue,
        "notify_alert",
        lambda alert_group, event_type="notification", **kwargs: calls.append(
            (alert_group.id, event_type)
        )
        or 1,
    )

    result = upsert_alert(normalized_alert())
    alert_group = result.group
    created = result.created_group


    assert created is True
    assert alert_group.route.id == route.id
    assert alert_group.escalation_policy.id == policy.id
    assert alert_group.escalation_rule.id == rule.id
    assert alert_group.rotation.id == rotation.id
    assert alert_group.assignee.id == user.id
    assert alert_group.next_escalation_at is not None

    result = notification_queue.process_due_alert_group_notifications()

    assert result["sent"] == 1
    assert calls == [(alert_group.id, "notification")]


def test_initial_policy_assignment_schedules_zero_and_positive_delays(db):
    group = create_group(slug=unique("zero-delay-group"))
    team = create_team(group, slug=unique("zero-delay-team"))
    user = create_user(group=group)
    add_user_to_team(team, user)
    now = utc_now().replace(microsecond=0)

    for delay_seconds in (0, 120):
        policy = create_escalation_policy(team)
        rule = create_escalation_policy_rule(
            policy,
            position=1,
            delay_seconds=delay_seconds,
            target_type="user",
            user=user,
        )

        selected, rotation, assignee, next_at, recipients = (
            alert_escalation.apply_initial_escalation_policy_assignment(
                policy, None, now=now,
            )
        )

        assert recipients is None
        assert selected.id == rule.id
        assert rotation is None
        assert assignee.id == user.id
        assert next_at == now + timedelta(seconds=delay_seconds)


def test_zero_delay_first_rule_escalates_on_scheduler_tick(monkeypatch, db):
    group = create_group(slug=unique("zero-delay-group"))
    team = create_team(group, slug=unique("zero-delay-team"))
    first_user = create_user(group=group)
    second_user = create_user(group=group)
    add_user_to_team(team, first_user)
    add_user_to_team(team, second_user)
    first_rotation = create_rotation(team, users=[first_user])
    second_rotation = create_rotation(team, users=[second_user])
    policy = create_escalation_policy(team)
    first_rule = create_escalation_policy_rule(
        policy,
        position=1,
        delay_seconds=0,
        target_type="rotation",
        rotation=first_rotation,
    )
    second_rule = create_escalation_policy_rule(
        policy,
        position=2,
        delay_seconds=120,
        target_type="rotation",
        rotation=second_rotation,
    )
    create_route(team, escalation_policy=policy)

    # Process the initial notification, then run the normal reminder scheduler.
    monkeypatch.setattr(Config, "ALERT_GROUP_WAIT_SECONDS", 0, raising=False)
    monkeypatch.setattr(notification_queue, "notify_alert", lambda *args, **kwargs: 1)
    escalation_deliveries = []
    monkeypatch.setattr(
        alert_escalation,
        "notify_alert",
        lambda group, event_type="escalation": (
            escalation_deliveries.append(event_type) or 1
        ),
    )

    result = upsert_alert(normalized_alert(team_slug=team.slug))
    assert result.created_group is True
    alert_group = result.group
    assert alert_group.escalation_rule_id == first_rule.id
    assert alert_group.assignee_id == first_user.id
    assert alert_group.next_escalation_at is not None
    assert alert_group.next_escalation_at <= utc_now()
    assert notification_queue.process_due_alert_group_notifications()["sent"] == 1

    assert send_unacked_reminders() == 1
    stored = AlertGroup.get_by_id(alert_group.id)
    assert stored.escalation_rule_id == second_rule.id
    assert stored.assignee_id == second_user.id
    assert stored.rotation_id == second_rotation.id
    assert stored.escalation_level == 1
    assert stored.next_escalation_at is not None
    assert stored.next_escalation_at > utc_now()
    assert escalation_deliveries == ["escalation"]
    assert AlertEvent.select().where(
        (AlertEvent.group == stored.id)
        & (AlertEvent.event_type == "escalated")
    ).count() == 1
    assert send_unacked_reminders() == 0
    assert escalation_deliveries == ["escalation"]


def test_zero_delay_single_rule_marks_policy_exhausted_once(db):
    group = create_group(slug=unique("single-rule-group"))
    team = create_team(group, slug=unique("single-rule-team"))
    user = create_user(group=group)
    add_user_to_team(team, user)
    policy = create_escalation_policy(team, repeat_count=0)
    rule = create_escalation_policy_rule(
        policy,
        position=1,
        delay_seconds=0,
        target_type="user",
        user=user,
    )
    create_route(team, escalation_policy=policy)

    result = upsert_alert(normalized_alert(team_slug=team.slug))
    assert result.created_group is True
    assert result.group.escalation_rule_id == rule.id
    assert result.group.next_escalation_at is not None

    assert send_unacked_reminders() == 0
    stored = AlertGroup.get_by_id(result.group.id)
    assert stored.next_escalation_at is None
    assert AlertEvent.select().where(
        (AlertEvent.group == stored.id)
        & (AlertEvent.event_type == "escalation_stopped")
    ).count() == 1

    assert send_unacked_reminders() == 0
    assert AlertEvent.select().where(
        (AlertEvent.group == stored.id)
        & (AlertEvent.event_type == "escalation_stopped")
    ).count() == 1


def test_manual_alert_group_schedules_zero_delay_service_policy(monkeypatch, db):
    group = create_group(slug=unique("manual-zero-delay-group"))
    team = create_team(group, slug=unique("manual-zero-delay-team"))
    service = create_service(team)
    first_user = create_user(group=group)
    second_user = create_user(group=group)
    add_user_to_team(team, first_user)
    add_user_to_team(team, second_user)
    policy = create_escalation_policy(team)
    first_rule = create_escalation_policy_rule(
        policy, position=1, delay_seconds=0, target_type="user", user=first_user,
    )
    second_rule = create_escalation_policy_rule(
        policy, position=2, delay_seconds=120, target_type="user", user=second_user,
    )
    service.default_escalation_policy = policy
    service.save()
    monkeypatch.setattr(alert_escalation, "notify_alert", lambda *args, **kwargs: 1)

    alert_group = create_manual_alert_group({
        "team_id": team.id,
        "service_id": service.id,
        "title": "Manually declared alert group",
        "notify": False,
    })
    assert alert_group.escalation_rule_id == first_rule.id
    assert alert_group.assignee_id == first_user.id
    assert alert_group.next_escalation_at is not None
    assert alert_group.next_escalation_at <= utc_now()

    assert send_unacked_reminders() == 1
    stored = AlertGroup.get_by_id(alert_group.id)
    assert stored.escalation_rule_id == second_rule.id
    assert stored.assignee_id == second_user.id


def test_policy_escalation_moves_alert_to_next_rule(monkeypatch, db):
    group = create_group(slug="infra")
    team = create_team(group, slug="sre")
    first_user = create_user("alice", group)
    second_user = create_user("bob", group)
    add_user_to_team(team, first_user)
    add_user_to_team(team, second_user)
    first_rotation = create_rotation(team, name="Primary", users=[first_user])
    second_rotation = create_rotation(team, name="Backup", users=[second_user])
    policy = create_escalation_policy(team)
    first_rule = create_escalation_policy_rule(
        policy,
        position=1,
        delay_seconds=60,
        target_type="rotation",
        rotation=first_rotation,
    )
    second_rule = create_escalation_policy_rule(
        policy,
        position=2,
        delay_seconds=120,
        target_type="rotation",
        rotation=second_rotation,
    )
    create_route(team, escalation_policy=policy)

    monkeypatch.setattr(
        "app.services.notifications.rules.has_deliverable_user_notification",
        lambda alert_group, event_type="notification": True,
    )
    monkeypatch.setattr(
        notification_queue,
        "notify_alert",
        lambda alert_group, event_type="notification", **kwargs: 1,
    )

    result = upsert_alert(normalized_alert())
    alert_group = result.group
    created = result.created_group


    assert created is True
    assert alert_group.escalation_rule.id == first_rule.id
    assert alert_group.assignee.id == first_user.id

    alert_group.next_escalation_at = utc_now() - timedelta(seconds=1)
    alert_group.save()

    calls = []
    monkeypatch.setattr(
        alert_escalation,
        "notify_alert",
        lambda alert_group, event_type="escalation": calls.append(event_type) or 1,
    )

    assert maybe_escalate_alert(alert_group) is True

    alert_group = AlertGroup.get_by_id(alert_group.id)

    assert alert_group.escalation_rule.id == second_rule.id
    assert alert_group.rotation.id == second_rotation.id
    assert alert_group.assignee.id == second_user.id
    assert alert_group.escalation_level == 1
    assert alert_group.reminder_count == 0
    assert alert_group.last_escalated_at is not None
    assert calls == ["escalation"]
    assert AlertEvent.select().where(
        (AlertEvent.group == alert_group.id) & (AlertEvent.event_type == "escalated")
    ).exists()


def test_policy_alert_ignores_team_escalation_after_reminders(monkeypatch, db):
    group = create_group(slug="infra")
    team = create_team(group, slug="sre")
    team.escalation_enabled = True
    team.escalation_after_reminders = 1
    team.save()
    first_user = create_user("alice", group)
    second_user = create_user("bob", group)
    add_user_to_team(team, first_user)
    add_user_to_team(team, second_user)
    first_rotation = create_rotation(team, name="Primary", users=[first_user])
    second_rotation = create_rotation(team, name="Backup", users=[second_user])
    policy = create_escalation_policy(team)
    first_rule = create_escalation_policy_rule(
        policy,
        position=1,
        delay_seconds=3600,
        target_type="rotation",
        rotation=first_rotation,
    )
    create_escalation_policy_rule(
        policy,
        position=2,
        delay_seconds=3600,
        target_type="rotation",
        rotation=second_rotation,
    )
    create_route(team, escalation_policy=policy)

    monkeypatch.setattr(notification_queue, "notify_alert", lambda *args, **kwargs: 1)
    monkeypatch.setattr(
        "app.services.notifications.rules.has_deliverable_user_notification",
        lambda alert_group, event_type="notification": True,
    )

    result = upsert_alert(normalized_alert())
    alert_group = result.group
    created = result.created_group


    assert created is True

    alert_group.reminder_count = 10
    alert_group.next_escalation_at = utc_now() + timedelta(minutes=30)
    alert_group.save()

    assert maybe_escalate_alert(alert_group) is False

    alert_group = AlertGroup.get_by_id(alert_group.id)

    assert alert_group.escalation_rule.id == first_rule.id
    assert alert_group.assignee.id == first_user.id


def test_policy_escalation_runs_when_reminder_interval_is_disabled(monkeypatch, db):
    group = create_group(slug="infra")
    team = create_team(group, slug="sre")
    first_user = create_user("alice", group)
    second_user = create_user("bob", group)
    add_user_to_team(team, first_user)
    add_user_to_team(team, second_user)
    first_rotation = create_rotation(team, name="Primary", users=[first_user])
    second_rotation = create_rotation(team, name="Backup", users=[second_user])
    first_rotation.reminder_interval_seconds = 0
    first_rotation.save()
    policy = create_escalation_policy(team)
    create_escalation_policy_rule(
        policy,
        position=1,
        delay_seconds=60,
        target_type="rotation",
        rotation=first_rotation,
    )
    second_rule = create_escalation_policy_rule(
        policy,
        position=2,
        delay_seconds=120,
        target_type="rotation",
        rotation=second_rotation,
    )
    create_route(team, escalation_policy=policy)

    monkeypatch.setattr(alert_escalation, "notify_alert", lambda *args, **kwargs: 1)
    monkeypatch.setattr(
        "app.services.notifications.rules.has_deliverable_user_notification",
        lambda alert_group, event_type="notification": True,
    )

    result = upsert_alert(normalized_alert())
    alert_group = result.group
    created = result.created_group


    assert created is True

    alert_group.next_escalation_at = utc_now() - timedelta(seconds=1)
    alert_group.save()

    assert send_unacked_reminders() == 1

    alert_group = AlertGroup.get_by_id(alert_group.id)

    assert alert_group.escalation_rule.id == second_rule.id
    assert alert_group.assignee.id == second_user.id


def test_alert_details_include_policy_state(client, admin_headers, monkeypatch, db):
    group = create_group(slug="infra")
    team = create_team(group, slug="sre")
    user = create_user("alice", group)
    add_user_to_team(team, user)
    rotation = create_rotation(team, users=[user])
    policy = create_escalation_policy(team, name="Critical escalation")
    rule = create_escalation_policy_rule(
        policy,
        position=1,
        delay_seconds=300,
        target_type="rotation",
        rotation=rotation,
    )
    create_route(team, escalation_policy=policy)

    monkeypatch.setattr(notification_queue, "notify_alert", lambda *args, **kwargs: 1)
    monkeypatch.setattr(
        "app.services.notifications.rules.has_deliverable_user_notification",
        lambda alert_group, event_type="notification": True,
    )

    result = upsert_alert(normalized_alert())
    alert_group = result.group
    created = result.created_group


    assert created is True

    response = client.get(
        f"/api/alert-groups/{alert_group.id}",
        headers=admin_headers,
    )

    assert response.status_code == 200

    data = response.get_json()

    assert data["escalation_mode"] == "policy"
    assert data["escalation_policy_id"] == policy.id
    assert data["escalation_policy_name"] == "Critical escalation"
    assert data["escalation_rule_id"] == rule.id
    assert data["escalation_rule_position"] == 1
    assert data["escalation_rule_target_type"] == "rotation"
    assert data["next_escalation_at"] is not None
    assert data["team_escalation_enabled"] is not None


def test_policy_exhausted_alert_does_not_send_more_reminders(monkeypatch, db):
    group = create_group(slug="infra")
    team = create_team(group, slug="sre")
    user = create_user("alice", group)
    add_user_to_team(team, user)
    rotation = create_rotation(team, users=[user])
    policy = create_escalation_policy(
        team,
        repeat_count=0,
    )
    rule = create_escalation_policy_rule(
        policy,
        position=1,
        delay_seconds=60,
        target_type="rotation",
        rotation=rotation,
    )
    create_route(team, escalation_policy=policy)
    calls = []

    monkeypatch.setattr(
        notification_queue,
        "notify_alert",
        lambda alert_group, event_type="notification", **kwargs: calls.append(event_type) or 1,
    )
    monkeypatch.setattr(
        "app.services.notifications.rules.has_deliverable_user_notification",
        lambda alert_group, event_type="notification": True,
    )

    result = upsert_alert(normalized_alert())
    alert_group = result.group
    created = result.created_group


    assert created is True
    assert alert_group.escalation_rule.id == rule.id

    alert_group.next_escalation_at = None
    alert_group.save()
    calls.clear()

    assert send_unacked_reminders() == 0
    assert calls == []


def test_policy_escalation_moves_to_next_rule_without_notification_target(
    monkeypatch,
    db,
):
    group = create_group(slug="infra-policy-no-target")
    team = create_team(group, slug="sre-policy-no-target")
    first_user = create_user("alice-policy-no-target", group)
    second_user = create_user("bob-policy-no-target", group)
    add_user_to_team(team, first_user)
    add_user_to_team(team, second_user)
    first_rotation = create_rotation(team, name="Primary no target", users=[first_user])
    second_rotation = create_rotation(team, name="Backup no target", users=[second_user])
    policy = create_escalation_policy(team)
    first_rule = create_escalation_policy_rule(
        policy,
        position=1,
        delay_seconds=60,
        target_type="rotation",
        rotation=first_rotation,
    )
    second_rule = create_escalation_policy_rule(
        policy,
        position=2,
        delay_seconds=120,
        target_type="rotation",
        rotation=second_rotation,
    )
    create_route(team, escalation_policy=policy)

    monkeypatch.setattr(notification_queue, "notify_alert", lambda *args, **kwargs: 1)

    result = upsert_alert(
        normalized_alert(team_slug=team.slug)
    )

    assert result.group is not None
    assert result.created_group is True

    alert_group = result.group

    assert alert_group.escalation_rule.id == first_rule.id

    alert_group.next_escalation_at = utc_now() - timedelta(seconds=1)
    alert_group.save()

    monkeypatch.setattr(
        alert_escalation,
        "has_matching_notification_channel",
        lambda *args, **kwargs: False,
    )
    monkeypatch.setattr(
        alert_escalation,
        "notify_alert",
        lambda *args, **kwargs: 0,
    )

    assert maybe_escalate_alert(alert_group) is True

    stored = AlertGroup.get_by_id(alert_group.id)

    assert stored.escalation_rule.id == second_rule.id
    assert stored.rotation.id == second_rotation.id
    assert stored.assignee.id == second_user.id
    assert stored.escalation_level == 1
    assert AlertEvent.select().where(
        (AlertEvent.group == stored.id)
        & (AlertEvent.event_type == "escalation_notification_skipped")
    ).exists()


def _role(team, slug="primary"):
    return OnCallRole.get(OnCallRole.team == team, OnCallRole.slug == slug)


def _role_rule(policy, role, position=1, delay_seconds=60):
    return escalation_policies_repo.create_rule(
        policy.id, position, delay_seconds, "on_call_role", role.id,
    )


def test_role_target_crud_and_team_isolation(client, admin_headers, db):
    group = create_group()
    team = create_team(group)
    policy = create_escalation_policy(team)
    other = _role(create_team(group))
    custom = OnCallRole.create(team=team, slug="storage", name="Storage")
    roles = client.get(f"/api/on-call-roles?team_id={team.id}", headers=admin_headers).json
    assert next(role["id"] for role in roles if role["slug"] == "storage") == custom.id
    url = f"/api/escalation-policies/{policy.id}/rules"
    data = dict(position=1, delay_seconds=10, target_type="on_call_role", target_id=other.id)
    assert client.post(url, headers=admin_headers, json=data).status_code == 400
    data["target_id"] = custom.id
    response = client.post(url, headers=admin_headers, json=data)
    assert response.status_code == 201
    assert response.json["target_role_slug"] == "storage"
    assert response.json["target_name"] == "Storage"
    rule_id = response.json["id"]
    url = f"/api/escalation-policies/rules/{rule_id}"
    assert client.put(url, headers=admin_headers, json={"target_id": other.id}).status_code == 400
    primary = _role(team)
    updated = client.put(url, headers=admin_headers, json={"target_id": primary.id})
    assert updated.json["target_role_slug"] == "primary"
    user = create_user(group=group)
    add_user_to_team(team, user)
    assert client.put(url, headers=admin_headers, json={
        "target_type": "user", "target_id": user.id,
    }).status_code == 200
    assert EscalationPolicyRule.get_by_id(rule_id).target_on_call_role is None
    assert client.put(url, headers=admin_headers, json=data).status_code == 200
    assert EscalationPolicyRule.get_by_id(rule_id).target_user_id is None
    assert client.delete(url, headers=admin_headers).status_code == 200


def test_role_step_pages_each_current_member_once_and_honors_overrides(db, monkeypatch):
    group = create_group()
    team = create_team(group)
    first, second, relieved, outsider = [create_user(group=group) for _ in range(4)]
    for user in (first, second, relieved):
        add_user_to_team(team, user)
        rules.create_user_rule(user, method="email")
    create_rotation(team, users=[first])
    create_rotation(team, users=[first])
    create_rotation_override(create_rotation(team, users=[relieved]), second)
    create_rotation(team, users=[outsider])
    other = create_rotation(team, users=[relieved])
    other.on_call_role = "secondary"
    other.save()
    policy = create_escalation_policy(team)
    _role_rule(policy, _role(team))
    route = create_route(team, escalation_policy=policy)
    channel = create_channel(group, team)
    attach_channel(route, channel)
    shared = Mock()
    shared.send.return_value = {}
    monkeypatch.setattr("app.services.notifications.delivery.get_notifier", lambda kind: shared)
    sent = []
    monkeypatch.setattr(
        rules.DIRECT_NOTIFIERS["email"], "send",
        lambda channel, alert, *args, **kwargs: sent.append(alert.assignee.email),
    )
    alert = upsert_alert(normalized_alert(team_slug=team.slug)).group
    assert alert.escalation_recipient_ids == [first.id, second.id]
    assert alert.assignee_id is None
    assert rules.has_deliverable_user_notification(alert)
    AlertGroup.update(notification_due_at=utc_now()).where(AlertGroup.id == alert.id).execute()
    assert notification_queue.process_due_alert_group_notifications()["sent"] == 1
    assert sent == [first.email, second.email]
    shared.send.assert_called_once()
    assert shared.send.call_args.args[0].id == channel.id
    assert AlertGroup.get_by_id(alert.id).assignee_id is None
    assert alert.assignee_id is None
    responder = IncidentResponder(target_type="escalation_policy", target_escalation_policy=policy)
    assert [user.id for user in resolve_responder_recipients(responder)] == [first.id, second.id]


def test_uncovered_duty_keeps_delay_and_advances_to_a_single_duty(db, monkeypatch):
    group = create_group()
    team = create_team(group)
    user = create_user(group=group)
    add_user_to_team(team, user)
    rotation = create_rotation(team, users=[user])
    policy = create_escalation_policy(team)
    _role_rule(policy, _role(team, "secondary"), delay_seconds=0)
    second = _role_rule(policy, _role(team), position=2, delay_seconds=0)
    create_escalation_policy_rule(policy, position=3, target_type="user", user=user)
    create_route(team, escalation_policy=policy, rotation=rotation)
    alert = upsert_alert(normalized_alert(team_slug=team.slug)).group
    assert alert.assignee_id is None and alert.rotation_id is None
    assert alert.escalation_recipient_ids == []
    assert rules.enqueue_user_notifications(alert) == 0
    assert AlertEvent.select().where(
        AlertEvent.group == alert, AlertEvent.event_type == "escalation_role_resolved",
        AlertEvent.message.contains("no eligible"),
    ).exists()
    deliveries = []
    monkeypatch.setattr(
        alert_escalation, "_deliver_escalation_notification",
        lambda row: deliveries.append(row.assignee_id),
    )
    stale = AlertGroup.get_by_id(alert.id)
    assert maybe_escalate_alert(alert)
    assert not maybe_escalate_alert(stale)
    alert = AlertGroup.get_by_id(alert.id)
    assert alert.escalation_rule_id == second.id
    status = get_user_oncall_status(user)
    assert any(item["target_type"] == "on_call_role" for item in status["escalation_current"])
    assert alert.assignee_id == user.id
    assert alert.escalation_recipient_ids == [user.id]
    assert maybe_escalate_alert(alert)
    assert AlertGroup.get_by_id(alert.id).escalation_recipient_ids is None
    assert deliveries == [user.id, user.id]


def test_delayed_duty_delivery_rechecks_membership_and_manual_assignment(db, monkeypatch):
    group = create_group()
    team = create_team(group)
    first, second, replacement = [create_user(group=group) for _ in range(3)]
    for user in (first, second, replacement):
        add_user_to_team(team, user)
    for user in (first, second):
        create_rotation(team, users=[user])
        rules.create_user_rule(user, method="email", delay_seconds=60)
    policy = create_escalation_policy(team)
    _role_rule(policy, _role(team))
    create_route(team, escalation_policy=policy)
    alert = upsert_alert(normalized_alert(team_slug=team.slug)).group
    assert rules.enqueue_user_notifications(alert) == 0
    rows = list(UserNotificationDelivery.select().where(
        UserNotificationDelivery.group == alert,
    ).order_by(UserNotificationDelivery.id))
    assert [row.user_id for row in rows] == [first.id, second.id]
    sent = []
    monkeypatch.setattr(
        rules.DIRECT_NOTIFIERS["email"], "send", lambda *a, **kw: sent.append(True),
    )
    TeamUser.update(active=False).where(TeamUser.team == team, TeamUser.user == first).execute()
    assert rules.send_delivery(rows[0]) == 0
    assigned = set_alert_group_assignee(alert.id, replacement.id)
    assert assigned.escalation_recipient_ids is None
    assert rules.send_delivery(rows[1]) == 0
    assert sent == []
    assert [row.status for row in UserNotificationDelivery.select().where(
        UserNotificationDelivery.group == alert,
    )] == ["skipped", "skipped"]


def test_upgrade_keeps_existing_policy_targets_and_protects_role_rules(db):
    migration = import_module("app.migrations.20261213010000_escalation_on_call_role")
    team = create_team(create_group())
    policy = create_escalation_policy(team)
    rotation = create_rotation(team)
    first = create_escalation_policy_rule(policy, rotation=rotation)
    migration.downgrade()
    migration.upgrade()
    migration.upgrade()
    existing = EscalationPolicyRule.get_by_id(first.id)
    assert existing.target_rotation_id == rotation.id
    assert existing.target_on_call_role is None
    _role_rule(policy, _role(team), position=2)
    with pytest.raises(RuntimeError, match="discard"):
        migration.downgrade()

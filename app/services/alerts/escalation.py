import logging
from datetime import datetime

from app.modules.db import alerts_repo, incident_core_repo
from app.modules.db.transactions import write_transaction
from app.modules.db.models import AlertGroup
from app.services import escalation_policies as escalation_policy_service
from app.services.notifications.delivery import has_matching_notification_channel, notify_alert
from app.services.alerts.maintenance_state import (
    is_escalation_lifecycle_paused,
    is_notification_lifecycle_suppressed,
    pause_notification_lifecycle,
    resume_notification_lifecycle,
)
from app.services.oncall import get_current_oncall_user, get_next_rotation_user
from app.modules.common import utc_now

logger = logging.getLogger("oncall.alerts")


def _deliver_escalation_notification(group):
    """Attempt escalation delivery without affecting the state transition."""
    has_target = False
    resolution_error = None

    try:
        has_target = has_matching_notification_channel(
            group,
            event_type="escalation",
        )
    except Exception as exc:
        resolution_error = exc
        logger.exception(
            "escalation notification target resolution failed",
            extra={
                "extra": {
                    "alert_group_id": group.id,
                    "route_id": group.route.id if group.route else None,
                }
            },
        )

    try:
        sent_count = notify_alert(group, event_type="escalation")
    except Exception as exc:
        sent_count = 0
        resolution_error = resolution_error or exc
        logger.exception(
            "escalation notification delivery failed",
            extra={
                "extra": {
                    "alert_group_id": group.id,
                    "route_id": group.route.id if group.route else None,
                }
            },
        )

    if sent_count:
        return sent_count

    if has_target or resolution_error is not None:
        event_type = "escalation_notification_failed"
        message = "Escalation completed, but notification delivery did not succeed."
    else:
        event_type = "escalation_notification_skipped"
        message = (
            "Escalation completed, but no matching notification target was found."
        )

    alerts_repo.create_alert_event(
        group_id=group.id,
        event_type=event_type,
        message=message,
    )

    return 0


def apply_initial_escalation_policy_assignment(
    policy,
    fallback_rotation,
    *,
    now: datetime | None = None,
):
    """Resolve the first step, including the duty snapshot for personal notifications."""
    rule = escalation_policy_service.get_first_enabled_rule(policy)
    if not rule:
        user = get_current_oncall_user(fallback_rotation) if fallback_rotation else None
        return None, fallback_rotation, user, None, None

    now = now or utc_now()
    assignee, recipients = escalation_policy_service.resolve_step_assignment(rule, now)
    rotation = rule.target_rotation if rule.target_type == "rotation" else None
    # A zero-second first rule is immediately due, not an exhausted policy.
    next_at = escalation_policy_service.get_next_escalation_at(rule, now)
    return rule, rotation, assignee, next_at, recipients


def maybe_escalate_alert(group):
    """Escalate an alert group according to route escalation mode."""

    if is_notification_lifecycle_suppressed(group):
        pause_notification_lifecycle(group)
        return False

    if is_escalation_lifecycle_paused(group):
        group.next_escalation_at = None
        group.save(only=[group.__class__.next_escalation_at])
        return False

    if resume_notification_lifecycle(group):
        return False

    if group.escalation_policy_id:
        return maybe_escalate_alert_by_policy(group)

    if not group.team or not group.team.escalation_enabled:
        return False

    if group.reminder_count < group.team.escalation_after_reminders:
        return False

    next_user = get_next_rotation_user(group.rotation, group.assignee)

    if not next_user or (group.assignee and next_user.id == group.assignee.id):
        return False

    now = utc_now()

    group.assignee = next_user.id
    group.escalation_level = (group.escalation_level or 0) + 1
    group.reminder_count = 0
    group.last_escalated_at = now
    group.updated_at = now
    group.save(
        only=[
            AlertGroup.assignee,
            AlertGroup.escalation_level,
            AlertGroup.reminder_count,
            AlertGroup.last_escalated_at,
            AlertGroup.updated_at,
        ]
    )

    alerts_repo.create_alert_event(
        group_id=group.id,
        event_type="escalated",
        message=f"Escalated to {next_user.username}",
    )

    _deliver_escalation_notification(group)

    return True


def maybe_escalate_alert_by_policy(group):
    """Escalate an alert group according to its escalation policy."""

    if is_notification_lifecycle_suppressed(group):
        pause_notification_lifecycle(group)
        return False

    if is_escalation_lifecycle_paused(group):
        group.next_escalation_at = None
        group.save(only=[group.__class__.next_escalation_at])
        return False

    if resume_notification_lifecycle(group):
        return False

    if not group.escalation_policy_id:
        return False

    now = utc_now()

    if not group.next_escalation_at:
        return False

    if group.next_escalation_at > now:
        return False

    # A second scheduler can have selected the same due step. Commit its
    # recipient snapshot and timeline together before contacting providers.
    with write_transaction():
        current = incident_core_repo.lock_alert_group(group.id)
        if (
            not current or current.status != "firing" or current.merged_into_id
            or current.escalation_policy_id != group.escalation_policy_id
            or current.escalation_rule_id != group.escalation_rule_id
            or current.escalation_level != group.escalation_level
            or current.next_escalation_at != group.next_escalation_at
            or is_escalation_lifecycle_paused(current, now=now)
        ):
            return False
        if not _advance_policy_step(group, now):
            return False

    _deliver_escalation_notification(group)
    return True


def _advance_policy_step(group, now):
    next_rule, repeat_count = escalation_policy_service.get_next_rule_for_alert(group)

    if not next_rule:
        group.next_escalation_at = None
        group.updated_at = now
        group.save(only=[AlertGroup.next_escalation_at, AlertGroup.updated_at])

        alerts_repo.create_alert_event(
            group_id=group.id,
            event_type="escalation_stopped",
            message="Escalation policy has no next rule",
        )

        return False

    next_user, recipients = escalation_policy_service.resolve_step_assignment(next_rule, now)

    if next_rule.target_type == "rotation" and next_rule.target_rotation:
        group.rotation = next_rule.target_rotation
    else:
        group.rotation = None

    group.assignee = next_user
    group.escalation_recipient_ids = recipients
    group.escalation_rule = next_rule
    group.escalation_level = (group.escalation_level or 0) + 1
    group.escalation_repeat_count = repeat_count
    group.reminder_count = 0
    group.last_escalated_at = now
    group.next_escalation_at = escalation_policy_service.get_next_escalation_at(
        next_rule,
        now,
    )
    group.updated_at = now
    group.save(
        only=[
            AlertGroup.rotation,
            AlertGroup.assignee,
            AlertGroup.escalation_rule,
            AlertGroup.escalation_recipient_ids,
            AlertGroup.escalation_level,
            AlertGroup.escalation_repeat_count,
            AlertGroup.reminder_count,
            AlertGroup.last_escalated_at,
            AlertGroup.next_escalation_at,
            AlertGroup.updated_at,
        ]
    )

    if recipients is not None:
        escalation_policy_service.record_role_resolution(group)
        target = f"on-call role ({len(recipients)} recipients)"
    else:
        target = next_user.username if next_user else "no assignee"

    alerts_repo.create_alert_event(
        group_id=group.id,
        event_type="escalated",
        message=f"Escalated by policy rule #{next_rule.position} to {target}",
    )
    return True

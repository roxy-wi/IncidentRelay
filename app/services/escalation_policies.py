import logging

from datetime import timedelta

from app.services.rbac import current_user
from app.services.serializers.common import attach_team_permissions
from app.services.serializers.users import serialize_user_identity
from app.modules.db import alerts_repo, escalation_policies_repo
from app.modules.db.models import EscalationPolicyRule, TeamUser, User
from app.services.oncall import current_users_by_role, get_current_oncall_user

logger = logging.getLogger("oncall.escalation_policies")


def list_enabled_rules(policy):
    """Return enabled policy rules ordered by position."""
    if not policy:
        return []

    return list(
        EscalationPolicyRule.select()
        .where(
            (EscalationPolicyRule.policy == policy)
            & (EscalationPolicyRule.enabled == True)  # noqa: E712
        )
        .order_by(EscalationPolicyRule.position.asc(), EscalationPolicyRule.id.asc())
    )


def get_first_enabled_rule(policy):
    """Return the first enabled rule for an enabled policy."""
    if not policy or not policy.enabled:
        return None

    return escalation_policies_repo.get_first_rule(policy.id)


def get_rule_delay_seconds(rule):
    """Return a safe non-negative delay for a rule."""
    if not rule:
        return 0

    return max(int(rule.delay_seconds or 0), 0)


def get_next_escalation_at(rule, now):
    """Return next escalation timestamp for a rule."""
    if not rule:
        return None

    return now + timedelta(seconds=get_rule_delay_seconds(rule))


def resolve_rule_users(rule, *, at=None):
    """Resolve a step once, deduplicating overlapping shifts within its team."""
    if not rule or not rule.enabled:
        return []
    if rule.target_type != "on_call_role":
        user = resolve_rule_user(rule, at=at)
        return [user] if user else []

    role = escalation_policies_repo.get_rule_role(rule)
    if not role:
        return []
    ids = current_users_by_role(role.team_id, [role.slug], at=at)[role.slug]
    if not ids:
        return []
    return list(
        User.select().join(TeamUser)
        .where(
            TeamUser.team == role.team_id, TeamUser.active,
            User.id.in_(ids), User.active, ~User.deleted,
        )
        .distinct().order_by(User.id)
    )


def resolve_rule_user(rule, *, at=None):
    """Resolve a single-user or rotation step."""
    if not rule or not rule.enabled:
        return None

    if rule.target_type == "user":
        return rule.target_user if rule.target_user and rule.target_user.active else None

    if rule.target_type == "rotation":
        return get_current_oncall_user(rule.target_rotation, at) if rule.target_rotation else None

    return None


def resolve_step_assignment(rule, now):
    """Assign a sole recipient and snapshot all role recipients for later delivery."""
    users = resolve_rule_users(rule, at=now)
    assignee = users[0] if len(users) == 1 else None
    recipients = [user.id for user in users] if rule.target_type == "on_call_role" else None
    return assignee, recipients


def record_role_resolution(group):
    """Explain why a step has no single assignee, including uncovered shifts."""
    ids = group.escalation_recipient_ids
    if ids is None:
        return
    label = getattr(group.escalation_rule, "target_on_call_role", None) or "unknown"
    target = f"recipients {', '.join(map(str, ids))}" if ids else "no eligible on-call users"
    alerts_repo.create_alert_event(
        group_id=group.id, event_type="escalation_role_resolved",
        message=f"On-call role {label}: {target}",
    )


def get_next_rule_for_alert(alert):
    """
    Return next policy rule and repeat counter for the alert.

    repeat_count means how many full extra cycles are allowed after the
    first pass through the rules.
    """
    policy = alert.escalation_policy

    if not policy or not policy.enabled:
        return None, alert.escalation_repeat_count or 0

    rules = list_enabled_rules(policy)

    if not rules:
        return None, alert.escalation_repeat_count or 0

    current_repeat = alert.escalation_repeat_count or 0
    current_rule_id = alert.escalation_rule_id

    if not current_rule_id:
        return rules[0], current_repeat

    for index, rule in enumerate(rules):
        if rule.id != current_rule_id:
            continue

        if index + 1 < len(rules):
            return rules[index + 1], current_repeat

        if current_repeat < (policy.repeat_count or 0):
            return rules[0], current_repeat + 1

        return None, current_repeat

    return rules[0], current_repeat


def serialize_policy(policy, include_rules=False, request_user=None):
    """Serialize escalation policy."""
    data = {
        "id": policy.id,
        "team_id": policy.team.id,
        "team_slug": policy.team.slug,
        "team_name": policy.team.name,
        "name": policy.name,
        "description": policy.description,
        "enabled": policy.enabled,
        "repeat_count": policy.repeat_count,
        "created_at": policy.created_at.isoformat() if policy.created_at else None,
        "updated_at": policy.updated_at.isoformat() if policy.updated_at else None,
        "group_id": policy.team.group.id if policy.team and policy.team.group else None,
        "group_slug": policy.team.group.slug if policy.team and policy.team.group else None,
    }

    if include_rules:
        data["rules"] = [serialize_rule(rule) for rule in escalation_policies_repo.list_rules(policy.id)]

    return attach_team_permissions(
        data,
        policy.team.id if policy.team else None,
        request_user or current_user(),
    )


def serialize_rule(rule):
    """Serialize escalation policy rule."""
    target_id = None
    target_name = None

    if rule.target_type == "rotation" and rule.target_rotation:
        target_id = rule.target_rotation.id
        target_name = rule.target_rotation.name
    elif rule.target_type == "on_call_role":
        role = escalation_policies_repo.get_rule_role(rule)
        if role:
            target_id = role.id
            target_name = role.name
    elif rule.target_type == "user" and rule.target_user:
        target_id = rule.target_user.id
        target_name = rule.target_user.username

    return {
        "id": rule.id,
        "policy_id": rule.policy.id,
        "position": rule.position,
        "delay_seconds": rule.delay_seconds,
        "target_type": rule.target_type,
        "target_id": target_id,
        "target_name": target_name,
        "target_role_slug": rule.target_on_call_role,
        "target_user": serialize_user_identity(rule.target_user) if rule.target_type == "user" else None,
        "enabled": rule.enabled,
        "created_at": rule.created_at.isoformat() if rule.created_at else None,
        "updated_at": rule.updated_at.isoformat() if rule.updated_at else None,
    }


def get_policy_reminder_interval(alert):
    """Return reminder interval for a policy-driven alert."""
    if not alert.escalation_policy:
        return 0

    if alert.escalation_rule:
        return max(get_rule_delay_seconds(alert.escalation_rule), 60)

    first_rule = get_first_enabled_rule(alert.escalation_policy)
    return max(get_rule_delay_seconds(first_rule), 60) if first_rule else 0

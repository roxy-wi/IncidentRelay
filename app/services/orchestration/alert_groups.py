"""Commit planned actions after intake has locked and populated the AlertGroup."""

from datetime import timedelta

from app.modules.db.models import Group, OrchestrationExecution, OrchestrationHook, Service, Team
from app.services.alerts.classification import apply_automated_review
from app.services.alerts.review_policy import LINKED_CLASSIFICATIONS
from app.services.incidents.automation import apply_incident_actions, apply_participant_actions, group_action_skip_reason
from app.services.orchestration.actions import TRIGGER_FIELDS
from app.services.orchestration.publication import is_current_action


def _target_team(group, alert, runtime):
    """Recheck ownership and policy after routing, under the intake locks."""
    if (not runtime.group_id or not group.team_id or alert.team_id != group.team_id
            or alert.group_id != group.id or alert.service_id != group.service_id):
        return None
    if group.service_id and not Service.select().where(
        Service.id == group.service_id, Service.team == group.team_id,
        Service.group.is_null() | (Service.group == runtime.group_id),
        Service.enabled == True, Service.deleted == False,
    ).exists():
        return None
    return Team.select().join(Group, on=(Team.group == Group.id)).where(
        Team.id == group.team_id, Team.group == runtime.group_id, Team.active == True, Team.deleted == False,
        Group.active == True, Group.deleted == False,
    ).first()


def preview_classification(context, team, incident_decision):
    """Describe a new group's assessment without saving or inferring an existing link."""
    result, event = context["result"], context["event"]
    classification = result["alert_group_classification"]
    if event.get("event_action") == "resolve" or (
        event.get("event_action") != "trigger" and event.get("status", "firing") not in {"firing", "silenced"}
    ):
        outcome = "inactive"
    elif result.get("disposition") in {"pause", "drop"}:
        outcome = result["disposition"]
    elif not team:
        outcome = "unavailable"
    elif team.classification_policy == "off":
        outcome = "disabled"
    elif classification in LINKED_CLASSIFICATIONS and incident_decision not in {"would_create", "would_link"}:
        outcome = "link_required"
    else:
        outcome = "would_classify"
    return {"classification": classification, "outcome": outcome}


def _classify(group, alert, team, runtime):
    origin = runtime.classification_action
    if (alert.status not in {"firing", "silenced"} or group.merged_into_id
            or group.status not in {"firing", "acknowledged", "silenced"}):
        return "inactive"
    if runtime.disposition in {"pause", "drop"}:
        return runtime.disposition
    if not team or not is_current_action(origin, runtime.group_id):
        return "unavailable"
    return apply_automated_review(group, team, origin)


def _enqueue_hook(group, alert, runtime, key, items):
    version_id, path, kind, threshold = key
    episode = group.current_episode
    origin = items[0]["origin"]
    if not episode or episode.state != "open" or episode.alert_group_id != group.id:
        return "inactive"
    if kind == "duration" and not episode.started_at:
        return "unknown_start"
    if not is_current_action(origin, runtime.group_id):
        return "unavailable"

    due = episode.started_at + timedelta(seconds=threshold) if kind == "duration" else None
    plan = {
        "group_id": runtime.group_id, "team_id": group.team_id, "route_id": group.route_id,
        "service_id": group.service_id, "source": alert.source, "trace_level": runtime.trace_level,
        "origin": origin, "rule_name": items[0]["rule_name"], "actions": [item["action"] for item in items],
    }
    _, created = OrchestrationHook.get_or_create(
        episode=episode.id, version=version_id, rule_path=path,
        kind=kind, threshold=threshold, defaults={"due_at": due, "plan": plan},
    )
    return "scheduled" if created else "duplicate"


def _schedule_hooks(group, alert, runtime, team, results, trace):
    """Combine actions from one rule and threshold under the existing group lock."""
    batches = {}
    for item in runtime.hooks:
        origin, action = item["origin"], item["action"]
        trigger = action["trigger"]
        kind = trigger["type"]
        key = (origin["version_id"], origin["rule_path"], kind, trigger[TRIGGER_FIELDS[kind]])
        batches.setdefault(key, []).append(item)

    reason = group_action_skip_reason(group, alert, runtime) if team else "unavailable"
    for key, items in batches.items():
        outcome = reason or _enqueue_hook(group, alert, runtime, key, items)
        execution_id = items[0]["origin"]["execution_id"]
        for item in items:
            details = {**item["action"], "outcome": outcome}
            if execution_id:
                results.setdefault(execution_id, {}).setdefault("hooks", []).append(details)
            trace.group_action({execution_id}, "hooks", details, group.id)


def apply_group_actions(group, alert, runtime, trace):
    """Apply links before assignments and assessments regardless of rule order."""
    if not runtime or not runtime.has_group_actions:
        return
    team = _target_team(group, alert, runtime)
    results = {}
    incident_outcome = None
    if runtime.incident_actions:
        result = apply_incident_actions(group, alert, runtime) if team else {
            "outcome": "unavailable", "incident_id": None,
        }
        incident_outcome = result["outcome"]
        ids = {origin["execution_id"] for origin in runtime.incident_actions.values() if origin["execution_id"]}
        for execution_id in ids:
            results[execution_id] = {"incident_automation": result}
        trace.group_action(ids, "incident_automation", result, group.id)
    if runtime.participant_actions:
        assignments = apply_participant_actions(group, alert, runtime, team, incident_outcome)
        for role, details in assignments.items():
            execution_id = runtime.participant_actions[role]["execution_id"]
            if execution_id:
                fields = results.setdefault(execution_id, {})
                fields.setdefault("participant_automation", {})[role] = details
            trace.group_action({execution_id}, "participant_automation", details, group.id, role=role)
    if runtime.classification_action:
        origin = runtime.classification_action
        result = {"classification": origin["classification"], "outcome": _classify(group, alert, team, runtime)}
        execution_id = origin["execution_id"]
        if execution_id:
            results.setdefault(execution_id, {})["classification_automation"] = result
        trace.group_action({execution_id}, "classification_automation", result, group.id)

    if runtime.hooks:
        _schedule_hooks(group, alert, runtime, team, results, trace)
    if results:
        for execution in OrchestrationExecution.select().where(
            OrchestrationExecution.id.in_(list(results)), OrchestrationExecution.group == runtime.group_id,
        ):
            execution.trace_json = {**(execution.trace_json or {}), **results[execution.id]}
            execution.save(only=[OrchestrationExecution.trace_json])
    return results

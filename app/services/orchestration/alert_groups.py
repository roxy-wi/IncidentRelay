"""Commit planned actions after intake has locked and populated the AlertGroup."""

from app.modules.db.models import Group, OrchestrationExecution, Service, Team
from app.services.alerts.classification import apply_automated_review
from app.services.alerts.review_policy import LINKED_CLASSIFICATIONS
from app.services.incidents.automation import apply_incident_actions, apply_participant_actions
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

    if results:
        for execution in OrchestrationExecution.select().where(
            OrchestrationExecution.id.in_(list(results)), OrchestrationExecution.group == runtime.group_id,
        ):
            execution.trace_json = {**(execution.trace_json or {}), **results[execution.id]}
            execution.save(only=[OrchestrationExecution.trace_json])

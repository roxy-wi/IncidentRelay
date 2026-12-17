"""Apply published Incident actions to a persisted, locked AlertGroup."""

import logging

from app.db import database_proxy as db
from app.modules.db import incident_core_repo
from app.modules.db.models import (
    EventOrchestration, Group, Incident, IncidentAlertGroupLink, OrchestrationExecution, Service, Team,
)
from app.services.alerts.maintenance_state import is_notification_lifecycle_suppressed
from app.services.alerts.shelving import is_alert_group_shelved
from app.services.incidents import core


logger = logging.getLogger("oncall.alerts")


def _decision(actions, team_id, service_id, title):
    """Only a unique exact match can be linked. Never guess between candidates."""
    if not team_id or not title or len(title) > 255:
        return "missing_context", None
    matches = list(Incident.select(Incident.id).where(
        Incident.team == team_id, Incident.service == service_id, Incident.title == title,
        Incident.workflow_status.in_(("declared", "investigating", "identified", "monitoring")),
    ).limit(2))
    if len(matches) > 1:
        return "ambiguous", None
    if matches:
        if "attach_to_open_incident" in actions:
            return "link", matches[0].id
        return "similar_open", None
    return ("create" if "declare_incident" in actions else "no_match"), None


def preview_incident_actions(context, team, service):
    """Describe the candidate for a new group without taking locks or writing."""
    result = context["result"]
    actions = result.get("incident_actions")
    if not actions:
        return None
    event = context["event"]
    if event.get("event_action") == "resolve" or (
        event.get("event_action") != "trigger" and event.get("status", "firing") != "firing"
    ):
        return "inactive"
    if result.get("disposition", "process") != "process":
        return result["disposition"]
    decision, _ = _decision(
        actions, getattr(team, "id", None), getattr(service, "id", None),
        str(event.get("title") or "").strip(),
    )
    return {"create": "would_create", "link": "would_link"}.get(decision, decision)


def _apply(group, alert, runtime):
    if (alert.status != "firing" or group.status not in {"firing", "acknowledged"}
            or group.merged_into_id):
        return "inactive", None
    if (runtime.disposition != "process" or group.silenced or alert.silenced
            or is_alert_group_shelved(group) or is_notification_lifecycle_suppressed(group)):
        return "suppress", None
    if (not runtime.group_id or not group.team_id or alert.team_id != group.team_id
            or alert.group_id != group.id or alert.service_id != group.service_id):
        return "unavailable", None
    # The objects used during routing may predate the intake locks.
    if not Team.select().join(Group, on=(Team.group == Group.id)).where(
        Team.id == group.team_id, Team.group == runtime.group_id, Team.active == True, Team.deleted == False,
        Group.active == True, Group.deleted == False,
    ).exists():
        return "unavailable", None
    if group.service_id and not Service.select().where(
        Service.id == group.service_id, Service.team == group.team_id,
        Service.group.is_null() | (Service.group == runtime.group_id),
        Service.enabled == True, Service.deleted == False,
    ).exists():
        return "unavailable", None

    # Intake holds the Team and AlertGroup locks. Serialize matching declarations
    # across routes and respect both current links and explicit manual unlinks.
    if IncidentAlertGroupLink.select().where(IncidentAlertGroupLink.alert_group == group.id).exists():
        return "previous_link", None
    actions = runtime.incident_actions
    title = (group.title or "").strip()
    decision, target_id = _decision(actions, group.team_id, group.service_id, title)
    if decision not in {"create", "link"}:
        return decision, None
    action = "declare_incident" if decision == "create" else "attach_to_open_incident"
    origin = actions[action]
    # Paused events may outlive their published version or its permissions.
    if not EventOrchestration.select().where(
        EventOrchestration.id == origin["orchestration_id"],
        EventOrchestration.active_version_id == origin["version_id"],
        EventOrchestration.group == runtime.group_id, EventOrchestration.enabled == True,
        EventOrchestration.deleted == False, EventOrchestration.mode == "active",
        EventOrchestration.compatibility_mode != "legacy",
    ).exists():
        return "unavailable", None
    metadata = {"source": "orchestration", "action": action, **origin}
    if decision == "create":
        # Core enqueues stakeholder deliveries in this transaction. Never call
        # providers before the enclosing alert write commits.
        incident = core.create_incident_from_alert_group(
            group.id, title=title, source="orchestration", notify=False, automation=metadata,
        )
        return "created", incident.id

    # Manual operations lock Incident before AlertGroup. With the opposite
    # order here, never wait on a busy Incident or fall back to creating one.
    if incident_core_repo.lock_incident(target_id, skip_locked=True) is None:
        return "busy", None
    if _decision(actions, group.team_id, group.service_id, title) != ("link", target_id):
        return "unavailable", None
    core.link_alert_group(target_id, group.id, source="orchestration", automation=metadata)
    return "linked", target_id


def apply_incident_actions(group, alert, runtime, trace):
    """Apply one decision inside the intake transaction, including paused activation."""
    if not runtime or not runtime.incident_actions:
        return
    try:
        with db.atomic():
            outcome, incident_id = _apply(group, alert, runtime)
    except (core.IncidentValidationError, incident_core_repo.IncidentConflictError):
        logger.warning("Incident automation rejected for AlertGroup %s", group.id, exc_info=True)
        outcome, incident_id = "rejected", None

    result = {"outcome": outcome, "incident_id": incident_id}
    execution_ids = {origin["execution_id"] for origin in runtime.incident_actions.values() if origin["execution_id"]}
    for execution in OrchestrationExecution.select().where(
        OrchestrationExecution.id.in_(execution_ids), OrchestrationExecution.group == runtime.group_id,
    ):
        execution.trace_json = {**(execution.trace_json or {}), "incident_automation": result}
        execution.save(only=[OrchestrationExecution.trace_json])
    trace.incident_automation(execution_ids, result, group.id)

"""Apply published Incident actions to a persisted, locked AlertGroup."""

import logging

from app.db import database_proxy as db
from app.modules.db import incident_core_repo
from app.modules.db.models import IncidentAlertGroupLink
from app.services.alerts.maintenance_state import is_notification_lifecycle_suppressed
from app.services.alerts.shelving import is_alert_group_shelved
from app.services.incidents import core, drafts, participants
from app.services.orchestration.publication import is_current_action


logger = logging.getLogger("oncall.alerts")


def _decision(actions, team_id, service_id, title):
    """Only a unique exact match can be linked. Never guess between candidates."""
    if not team_id or not title or len(title) > 255:
        return "missing_context", None
    matches = list(core.matching_open_incidents(team_id, service_id, title).limit(2))
    if len(matches) > 1:
        return "ambiguous", None
    if matches:
        if "attach_to_open_incident" in actions:
            return "link", matches[0]
        return "similar_open", None
    if "create_incident_draft" in actions:
        return "draft", None
    return ("create" if "declare_incident" in actions else "no_match"), None


def _preview_decision(context, team, service):
    result = context["result"]
    event = context["event"]
    if event.get("event_action") == "resolve" or (
        event.get("event_action") != "trigger" and event.get("status", "firing") != "firing"
    ):
        return "inactive", None
    if result.get("disposition", "process") != "process":
        return result["disposition"], None
    if not result.get("incident_actions"):
        return "link_required", None
    return _decision(
        result["incident_actions"], getattr(team, "id", None), getattr(service, "id", None),
        str(event.get("title") or "").strip(),
    )


def preview_incident_actions(context, group_id, team, service, coordinator):
    """Preview a new AlertGroup and any assignments against the same candidate."""
    result = context["result"]
    plan = result.get("participant_actions")
    if not result.get("incident_actions") and not plan:
        return {}
    decision, target = _preview_decision(context, team, service)
    preview = {}
    if result.get("incident_actions"):
        outcomes = {"create": "would_create", "link": "would_link", "draft": "would_draft"}
        preview["incident_automation"] = outcomes.get(decision, decision)
    if plan:
        if decision in {"create", "link"}:
            preview["participant_automation"] = participants.preview_assignments(
                plan, group_id, team.id, target.coordinator if target else coordinator, target,
            )
        else:
            outcome = decision if decision in {"inactive", "suppress", "pause", "drop"} else "link_required"
            if decision == "draft":
                outcome = "deferred"
            preview["participant_automation"] = {role: {"outcome": outcome} for role in plan}
    return preview


def group_action_skip_reason(group, alert, runtime):
    """Check technical eligibility at intake and again at scheduled execution."""
    if (alert.status != "firing" or group.status not in {"firing", "acknowledged"}
            or group.merged_into_id):
        return "inactive"
    if (runtime.disposition != "process" or group.silenced or alert.silenced
            or is_alert_group_shelved(group) or is_notification_lifecycle_suppressed(group)):
        return "suppress"
    return None


def _apply(group, alert, runtime):
    reason = group_action_skip_reason(group, alert, runtime)
    if reason:
        return reason, None
    # Intake holds the Team and AlertGroup locks. Serialize matching declarations
    # across routes and respect both current links and explicit manual unlinks.
    if IncidentAlertGroupLink.select().where(IncidentAlertGroupLink.alert_group == group.id).exists():
        return "previous_link", None
    previous = drafts.for_episode(group)
    if previous and previous.state == "confirmed":
        return "previous_link", None
    if previous:
        return ("draft_pending" if previous.state == "pending" else "draft_dismissed"), None
    actions = runtime.incident_actions
    title = (group.title or "").strip()
    decision, target = _decision(actions, group.team_id, group.service_id, title)
    action = {
        "create": "declare_incident",
        "link": "attach_to_open_incident",
        "draft": "create_incident_draft",
    }.get(decision)
    if not action:
        return decision, None
    origin = actions[action]
    if not is_current_action(origin, runtime.group_id):
        return "unavailable", None
    metadata = {"source": "orchestration", "action": action, **origin}
    if decision == "draft":
        if runtime.participant_actions:
            metadata["participant_actions"] = runtime.participant_actions
        drafts.propose(group, runtime.group_id, title, metadata)
        return "drafted", None
    if decision == "create":
        # Core enqueues stakeholder deliveries in this transaction. Never call
        # providers before the enclosing alert write commits.
        incident = core.create_incident_from_alert_group(
            group.id, title=title, source="orchestration", notify=False, automation=metadata,
        )
        return "created", incident.id

    # Manual operations lock Incident before AlertGroup. With the opposite
    # order here, never wait on a busy Incident or fall back to creating one.
    if incident_core_repo.lock_incident(target.id, skip_locked=True) is None:
        return "busy", None
    decision, match = _decision(actions, group.team_id, group.service_id, title)
    if decision != "link" or match.id != target.id:
        return "unavailable", None
    core.link_alert_group(target.id, group.id, source="orchestration", automation=metadata)
    return "linked", target.id


def apply_incident_actions(group, alert, runtime):
    """Apply one decision inside the intake transaction, including paused activation."""
    try:
        with db.atomic():
            outcome, incident_id = _apply(group, alert, runtime)
    except (core.IncidentValidationError, incident_core_repo.IncidentConflictError):
        logger.warning("Incident automation rejected for AlertGroup %s", group.id, exc_info=True)
        outcome, incident_id = "rejected", None

    return {"outcome": outcome, "incident_id": incident_id}


def apply_participant_actions(group, alert, runtime, team, incident_outcome):
    """Assign only through the locked group's actual, current Incident link."""
    actions = runtime.participant_actions
    reason = group_action_skip_reason(group, alert, runtime) if team else "unavailable"
    if not reason and incident_outcome == "drafted":
        reason = "deferred"
    if not reason:
        link = incident_core_repo.active_link_for_group(group.id)
        if not link or link.incident.team_id != team.id:
            reason = "link_required"
        else:
            # Intake owns the group first. Never wait for an operator holding the Incident.
            incident = incident_core_repo.lock_incident(link.incident_id, skip_locked=True)
            if not incident:
                reason = "busy"
            elif incident.team_id != team.id or incident.workflow_status in core.TERMINAL_STATUSES | {"resolved"}:
                reason = "inactive"
            else:
                return participants.assign_on_call(incident, actions, runtime.group_id)
    return {role: {"outcome": reason} for role in actions}

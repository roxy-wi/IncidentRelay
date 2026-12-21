"""Operator decisions on Incident proposals created by published rules."""

from app.modules.common import utc_now
from app.modules.db import alerts_repo, incident_core_repo
from app.modules.db.models import Group, IncidentDraft, Service, Team
from app.modules.db.transactions import lock_row, write_transaction
from app.services.audit import record_audit
from app.services.authorization import current_authorization, refresh_authority, token_allows_operation
from app.services.incidents import core, participants
from app.services.incidents.stakeholders import notify_stakeholders
from app.services.serializers.common import serialize_utc_datetime


def for_episode(group):
    """Return a prior decision or proposal while intake holds the AlertGroup lock."""
    return IncidentDraft.get_or_none(
        IncidentDraft.alert_group == group.id, IncidentDraft.episode_id == (group.current_episode_id or 0),
    )


def _record(draft, *, actor_id=None, token_id=None, assignments=None):
    action = "created" if draft.state == "pending" else draft.state
    alerts_repo.create_alert_event(
        group_id=draft.alert_group_id, user_id=actor_id, event_type=f"incident_draft_{action}",
    )
    record_audit(
        f"incident.draft.{action}", "alert_group", draft.alert_group_id,
        group_id=draft.owner_group_id, team_id=draft.team_id, user_id=actor_id, api_token_id=token_id,
        transport="api" if actor_id else "system",
        data={**draft.origin, "draft_id": str(draft.id), "incident_id": draft.incident_id,
              **({"participant_automation": assignments} if assignments else {}),
              "source": "api" if actor_id else "orchestration"},
    )


def propose(group, owner_group_id, title, origin):
    """Persist only the proposal and its history under the existing intake locks."""
    draft = IncidentDraft.create(
        alert_group=group, episode_id=group.current_episode_id or 0, owner_group=owner_group_id,
        team=group.team_id, service=group.service_id, title=title,
        priority_slug=group.priority_slug, origin=origin,
    )
    _record(draft)


def can_read_drafts():
    """Personal tokens must be allowed to read both resources."""
    token = current_authorization().token
    return token is None or token_allows_operation(token, ["alerts:read", "incidents:read"])


def pending_group_ids(groups):
    """Read the badge for the visible page in a single query."""
    if not groups or not can_read_drafts():
        return set()
    rows = alerts_repo.pending_incident_drafts().select(IncidentDraft.alert_group).where(
        IncidentDraft.alert_group.in_([group.id for group in groups]),
    )
    return {row.alert_group_id for row in rows}


def pending_details(group):
    """Expose the proposed fields without internal rule or execution identifiers."""
    if not can_read_drafts():
        return None
    draft = alerts_repo.pending_incident_drafts().where(IncidentDraft.alert_group == group.id).first()
    if not draft:
        return None
    details = {
        "id": str(draft.id), "title": draft.title, "priority": draft.priority_slug,
        "created_at": serialize_utc_datetime(draft.created_at),
    }
    if draft.origin.get("participant_actions"):
        details["participant_roles"] = list(draft.origin["participant_actions"])
    return details


def decide(group_id, draft_id, *, confirmation=None):
    """Confirm with optional edits, or dismiss. A retry of the same decision is read-only."""
    state = "confirmed" if confirmation is not None else "dismissed"
    incident = None
    assignments = None
    with write_transaction():
        authority = refresh_authority(lock=True)
        draft = IncidentDraft.get_or_none(IncidentDraft.id == draft_id, IncidentDraft.alert_group == group_id)
        if not draft:
            raise LookupError("Incident draft not found")
        # Match intake lock order. Serialize confirmations across routes of the same team.
        team = lock_row(Team.select().where(Team.id == draft.team_id))
        if draft.service_id:
            service = lock_row(Service.select().where(Service.id == draft.service_id))
            if not service or service.team_id != draft.team_id or service.group_id not in (None, draft.owner_group_id):
                raise core.IncidentConflictError("Incident draft is no longer current")
        group = incident_core_repo.lock_alert_group(group_id)
        if (not team or team.deleted or not team.active or team.group_id != draft.owner_group_id
                or not Group.select().where(Group.id == team.group_id, Group.active, ~Group.deleted).exists()
                or not group or group.team_id != team.id or group.service_id != draft.service_id):
            raise core.IncidentConflictError("Incident draft is no longer current")
        actor = core._require_link_responder(authority.user, team.id)
        token_id = getattr(authority.token, "id", None)
        draft = IncidentDraft.get_by_id(draft_id)
        if draft.state == state:
            return draft
        if not alerts_repo.pending_incident_drafts().where(IncidentDraft.id == draft_id).exists():
            raise core.IncidentConflictError("Incident draft is no longer current")
        if confirmation is not None:
            title = confirmation.title or draft.title
            if core.matching_open_incidents(team.id, group.service_id, title).exists():
                raise core.IncidentConflictError("A matching Incident is already open")
            incident = core.create_incident_from_alert_group(
                group.id, user=actor, user_id=actor.id, api_token_id=token_id, source="api",
                title=title, description=confirmation.description, priority_slug=confirmation.priority or draft.priority_slug,
                assignee_id=confirmation.assignee_id, notify=False, automation={"draft_id": str(draft.id)},
            )
            draft.incident = incident
            actions = draft.origin.get("participant_actions")
            if actions:
                assignments = participants.assign_on_call(incident, actions, draft.owner_group_id)
        draft.state = state
        draft.decided_by = actor
        draft.decided_at = utc_now()
        draft.save(only=[IncidentDraft.state, IncidentDraft.decided_by, IncidentDraft.decided_at, IncidentDraft.incident])
        _record(draft, actor_id=actor.id, token_id=token_id, assignments=assignments)
    if incident is not None:
        notify_stakeholders(incident, "created", skip_user_id=actor.id)
    return draft

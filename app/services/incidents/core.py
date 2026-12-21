"""Core business rules for first-class operational Incidents."""

from __future__ import annotations

from contextlib import contextmanager
from typing import get_args

from app.api.schemas.incidents import IncidentRelationType
from app.db import database_proxy as db
from app.modules.common import utc_now
from app.modules.db import audit_repo, incident_core_repo, incidents_repo
from app.modules.db.models import (
    AlertGroup, Incident, IncidentAlertGroupLink, IncidentMerge, IncidentStakeholder,
    Service, ServiceOwner, Team, User, UserGroup,
)
from app.modules.redaction import redact_secrets
from app.services.authorization import AccessDenied, refresh_authority, token_allows_operation
from app.services.incidents.coordinator import alert_group_role_id, resolve_coordinator
from app.services.notifications.incidents import enqueue_stakeholders
from app.services.rbac import can_respond_team, is_admin_user


VALID_STATUSES = {
    "declared",
    "investigating",
    "identified",
    "monitoring",
    "resolved",
    "closed",
    "cancelled",
}
TERMINAL_STATUSES = {"closed", "cancelled"}
STATUS_TRANSITIONS = {
    "declared": {"investigating", "cancelled"},
    "investigating": {"identified", "monitoring", "resolved", "cancelled"},
    "identified": {"investigating", "monitoring", "resolved", "cancelled"},
    "monitoring": {"investigating", "resolved", "cancelled"},
    "resolved": {"investigating", "closed"},
    "closed": {"investigating"},
    "cancelled": set(),
}
CORE_RELATION_TYPES = get_args(IncidentRelationType)


class IncidentValidationError(ValueError):
    pass


class IncidentConflictError(incident_core_repo.IncidentConflictError):
    pass


def require_unmerged(incident):
    """Check under the Incident write lock before modifying its historical record."""
    if incident.workflow_status == "closed" and IncidentMerge.select().where(IncidentMerge.source == incident.id).exists():
        raise IncidentConflictError("This incident has been merged. Open the canonical incident.")


@contextmanager
def mutable_incident(incident_id):
    with incident_core_repo.incident_transaction(incident_id) as incident:
        require_unmerged(incident)
        yield incident


def _require_team(team_id) -> Team:
    team = Team.get_or_none(Team.id == int(team_id), Team.active == True, Team.deleted == False)  # noqa: E712
    if not team:
        raise IncidentValidationError("team_id points to missing or inactive team")
    return team


def _require_service(service_id, team: Team) -> Service | None:
    if service_id in (None, ""):
        return None
    service = Service.get_or_none(Service.id == int(service_id), Service.enabled == True, Service.deleted == False)  # noqa: E712
    if not service:
        raise IncidentValidationError("service_id points to missing or disabled service")
    if service.team_id != team.id:
        raise IncidentValidationError("service belongs to another team")
    return service


def _require_user_in_team_group(user_id, team: Team) -> User | None:
    if user_id in (None, ""):
        return None
    user = User.get_or_none(User.id == int(user_id), User.active == True, User.deleted == False)  # noqa: E712
    if not user:
        raise IncidentValidationError("assignee_id points to missing or inactive user")
    if team.group_id and not UserGroup.select().where(
        UserGroup.user == user.id,
        UserGroup.group == team.group_id,
        UserGroup.active == True,  # noqa: E712
    ).exists():
        raise IncidentValidationError("assignee is not a member of the incident group")
    return user


def _audit(
    action, incident: Incident, *, user_id=None, api_token_id=None,
    source="system", data=None,
):
    group_id = incident.team.group_id if incident.team_id and incident.team else None
    safe_data = {**(data or {}), "source": source}
    return audit_repo.create_audit_log(
        action=action,
        object_type="incident",
        object_id=incident.id,
        group_id=group_id,
        team_id=incident.team_id,
        user_id=user_id,
        api_token_id=api_token_id,
        data=redact_secrets(safe_data),
    )


def create_incident(
    *, team_id, title, user_id=None, service_id=None, priority_slug=None,
    assignee_id=None, description=None, api_token_id=None, source="system",
    notify=True, orchestration_role_id=None, automation=None,
):
    """Create an Incident and its owner snapshot in one transaction.

    Callers composing creation with another operation can defer notification
    until their enclosing transaction commits by passing ``notify=False``.
    """
    team = _require_team(team_id)
    service = _require_service(service_id, team)
    assignee = _require_user_in_team_group(assignee_id, team)
    title = str(title or "").strip()
    if not title:
        raise IncidentValidationError("title is required")
    if len(title) > 255:
        raise IncidentValidationError("title must not exceed 255 characters")
    priority = incidents_repo.get_priority_by_slug(priority_slug) if priority_slug else incidents_repo.get_default_priority()
    if not priority:
        raise IncidentValidationError("priority is not available")
    now = utc_now()
    with db.atomic():
        incident = incident_core_repo.create_incident(
            team=team,
            service=service,
            priority=priority,
            assignee=assignee,
            coordinator=resolve_coordinator(team.group_id, service, orchestration_role_id),
            workflow_status="declared",
            title=title,
            description=(str(description).strip() if description not in (None, "") else None),
            declared_by=user_id,
            declared_at=now,
            created_at=now,
            updated_at=now,
        )
        data = {"status": "declared", **(automation or {})}
        event = incident_core_repo.create_event(incident.id, "incident_declared", user_id=user_id, data=data)
        _audit(
            "incident.declare", incident, user_id=user_id,
            api_token_id=api_token_id, source=source, data=data,
        )

        # Snapshot and declaration must roll back together.
        if incident.service_id:
            for owner in ServiceOwner.select().where(
                ServiceOwner.service == incident.service_id,
                ServiceOwner.active == True,  # noqa: E712
            ):
                if not owner.user_id:
                    continue
                if IncidentStakeholder.select().where(
                    IncidentStakeholder.incident == incident.id,
                    IncidentStakeholder.user == owner.user_id,
                    IncidentStakeholder.active == True,  # noqa: E712
                ).exists():
                    continue
                IncidentStakeholder.create(
                    incident=incident, user=owner.user_id,
                    role=owner.role, source="service_owner",
                    notify_on_created=owner.notify_on_created,
                    notify_on_priority_change=owner.notify_on_priority_change,
                    notify_on_status_change=owner.notify_on_status_change,
                    notify_on_resolved=owner.notify_on_resolved,
                    notify_on_comment=owner.notify_on_comment,
                    created_by=user_id,
                )
        enqueue_stakeholders(incident, event, "created", skip_user_id=user_id)
    if notify:
        from app.services.incidents.stakeholders import notify_stakeholders
        notify_stakeholders(incident, "created", skip_user_id=user_id, event_id=event.id)
    return incident


def update_incident(
    incident_id, *, expected_version, user_id=None, title=None,
    description=None, service_id=None, priority_slug=None, api_token_id=None,
    source="system", root_cause=None, resolution_summary=None,
):
    incident = incident_core_repo.get_incident(incident_id)
    if not incident:
        raise IncidentValidationError("incident not found")
    team = _require_team(incident.team_id)
    changes = {}
    if title is not None:
        value = str(title).strip()
        if not value:
            raise IncidentValidationError("title is required")
        changes["title"] = value
    if description is not None:
        changes["description"] = str(description).strip() or None
    if service_id is not None:
        changes["service"] = _require_service(service_id, team)
    if priority_slug is not None:
        priority = incidents_repo.get_priority_by_slug(priority_slug)
        if not priority:
            raise IncidentValidationError("priority must be an enabled incident priority")
        changes["priority"] = priority
    if root_cause is not None:
        changes["root_cause"] = str(root_cause).strip() or None
    if resolution_summary is not None:
        changes["resolution_summary"] = str(resolution_summary).strip() or None
    if not changes:
        return incident
    try:
        with mutable_incident(incident.id):
            updated = incident_core_repo.compare_and_swap(incident.id, expected_version, **changes)
            event = incident_core_repo.create_event(updated.id, "incident_updated", user_id=user_id, data={"fields": sorted(changes)})
            _audit(
                "incident.update", updated, user_id=user_id,
                api_token_id=api_token_id, source=source, data={"fields": sorted(changes)},
            )
            priority_changed = "priority" in changes and updated.priority_id != incident.priority_id
            if priority_changed:
                enqueue_stakeholders(updated, event, "priority_changed", skip_user_id=user_id)
        if priority_changed:
            from app.services.incidents.stakeholders import notify_stakeholders
            notify_stakeholders(updated, "priority_changed", event_id=event.id)
        return updated
    except incident_core_repo.IncidentConflictError as exc:
        raise IncidentConflictError(str(exc)) from exc


def assign_incident(
    incident_id, *, assignee_id, expected_version, user_id=None,
    api_token_id=None, source="system",
):
    incident = incident_core_repo.get_incident(incident_id)
    if not incident:
        raise IncidentValidationError("incident not found")
    team = _require_team(incident.team_id)
    assignee = _require_user_in_team_group(assignee_id, team)
    old_assignee_id = incident.assignee_id
    try:
        with mutable_incident(incident.id):
            updated = incident_core_repo.compare_and_swap(incident.id, expected_version, assignee=assignee)
            data = {"from_user_id": old_assignee_id, "to_user_id": getattr(assignee, "id", None)}
            incident_core_repo.create_event(updated.id, "incident_assignee_changed", user_id=user_id, data=data)
            _audit(
                "incident.assignee_change", updated, user_id=user_id,
                api_token_id=api_token_id, source=source, data=data,
            )
        return updated
    except incident_core_repo.IncidentConflictError as exc:
        raise IncidentConflictError(str(exc)) from exc


def transition_incident(
    incident_id, new_status, *, expected_version, user_id=None,
    api_token_id=None, source="system",
):
    incident = incident_core_repo.get_incident(incident_id)
    if not incident:
        raise IncidentValidationError("incident not found")
    new_status = str(new_status or "").strip().lower()
    if new_status not in VALID_STATUSES:
        raise IncidentValidationError("invalid incident workflow status")
    if new_status == incident.workflow_status:
        return incident
    if new_status not in STATUS_TRANSITIONS.get(incident.workflow_status, set()):
        raise IncidentValidationError(f"cannot change incident status from {incident.workflow_status} to {new_status}")
    now = utc_now()
    changes = {"workflow_status": new_status}
    if new_status == "investigating" and not incident.investigation_started_at:
        changes["investigation_started_at"] = now
    if new_status == "identified" and not incident.identified_at:
        changes["identified_at"] = now
    if new_status == "monitoring":
        changes["monitoring_at"] = now
    if new_status == "resolved":
        changes["resolved_at"] = now
    elif incident.workflow_status == "resolved" and new_status == "investigating":
        changes["resolved_at"] = None
    if new_status == "closed":
        changes.update(closed_at=now, closed_by=user_id)
    elif incident.workflow_status == "closed" and new_status == "investigating":
        changes.update(closed_at=None, closed_by=None, resolved_at=None)
    try:
        with mutable_incident(incident.id) as locked:
            if locked.workflow_status == "closed" and new_status == "investigating":
                # A group may have acquired a different open Incident while this one was closed.
                links = incident_core_repo.list_active_links(incident.id)
                for group_id in sorted(link.alert_group_id for link in links):
                    group = incident_core_repo.lock_alert_group(group_id)
                    if group is not None and group.merged_into_id:
                        raise IncidentConflictError("Unlink the merged alert group before reopening this incident")
                    if incident_core_repo.active_link_for_group(group_id):
                        raise IncidentConflictError("alert group is already linked to another open incident")
            updated = incident_core_repo.compare_and_swap(incident.id, expected_version, **changes)
            data = {"from": incident.workflow_status, "to": new_status}
            event = incident_core_repo.create_event(updated.id, "incident_status_changed", user_id=user_id, data=data)
            _audit(
                "incident.status_change", updated, user_id=user_id,
                api_token_id=api_token_id, source=source, data=data,
            )
            event_type = "resolved" if new_status == "resolved" else "status_changed"
            enqueue_stakeholders(updated, event, event_type, skip_user_id=user_id)
        from app.services.incidents.stakeholders import notify_stakeholders
        notify_stakeholders(updated, event_type, event_id=event.id,
                            old_value=incident.workflow_status, skip_user_id=user_id)
        return updated
    except incident_core_repo.IncidentConflictError as exc:
        raise IncidentConflictError(str(exc)) from exc


def _validate_relation_type(relation_type):
    if relation_type not in CORE_RELATION_TYPES:
        raise IncidentValidationError(f"relation_type must be one of {', '.join(CORE_RELATION_TYPES)}")


def _require_available_primary(incident_id, relation_type):
    if relation_type == "primary" and incident_core_repo.active_primary_link(incident_id):
        raise IncidentConflictError("incident already has an active primary alert group")


def matching_open_incidents(team_id, service_id, title):
    """Use the same exact match at intake and when confirming a draft."""
    return Incident.select(Incident.id, Incident.coordinator).where(
        Incident.team == team_id, Incident.service == service_id, Incident.title == title,
        Incident.workflow_status.in_(("declared", "investigating", "identified", "monitoring")),
    )


def _require_link_responder(user, team_id):
    authority = refresh_authority(lock=True)
    actor = authority.user if authority.token else User.get_or_none(
        User.id == getattr(user, "id", None), User.active == True, User.deleted == False,  # noqa: E712
    )
    if not actor or not (is_admin_user(actor) or (team_id and can_respond_team(actor, team_id))):
        raise PermissionError("Team responder role is required for this incident")
    return actor


def link_alert_group(
    incident_id, alert_group_id, *, relation_type="related", user_id=None,
    api_token_id=None, source="system", user=None, expected_version=None, automation=None,
):
    incident = incident_core_repo.get_incident(incident_id)
    if not incident:
        raise IncidentValidationError("incident not found")
    relation_type = str(relation_type or "related").strip().lower()
    _validate_relation_type(relation_type)
    alert_group = AlertGroup.get_or_none(AlertGroup.id == int(alert_group_id))
    if not alert_group:
        raise IncidentValidationError("alert group not found")
    if alert_group.team_id != incident.team_id:
        raise IncidentValidationError("alert group belongs to another team")
    with incident_core_repo.incident_transaction(incident.id) as locked_incident:
        if user is not None:
            _require_link_responder(user, locked_incident.team_id)
        # The AlertGroup lock also serializes links from different Incidents.
        locked_group = incident_core_repo.lock_alert_group(alert_group.id)
        if not locked_group:
            raise IncidentValidationError("incident or alert group disappeared during linking")
        if locked_group.team_id != locked_incident.team_id:
            raise IncidentValidationError("alert group belongs to another team")
        if expected_version is not None and locked_incident.row_version != expected_version:
            raise IncidentConflictError("incident was modified after preview")
        if locked_incident.workflow_status in TERMINAL_STATUSES:
            raise IncidentValidationError("cannot link alert groups to a terminal incident")
        if locked_group.merged_into_id or locked_group.status == "merged":
            raise IncidentConflictError("the selected alert group has been merged")
        existing = incident_core_repo.active_link(incident.id, alert_group.id)
        if existing:
            if expected_version is not None and existing.relation_type != relation_type:
                raise IncidentConflictError("alert group is already linked with a different relation type")
            return existing
        conflicting = incident_core_repo.active_link_for_group(alert_group.id)
        if conflicting and conflicting.incident_id != incident.id:
            raise IncidentConflictError("alert group is already linked to another open incident")
        _require_available_primary(incident.id, relation_type)
        link = incident_core_repo.create_link(
            incident=locked_incident,
            alert_group=locked_group,
            relation_type=relation_type,
            linked_by=user_id,
        )
        data = {"alert_group_id": alert_group.id, "relation_type": relation_type, **(automation or {})}
        incident_core_repo.create_event(incident.id, "incident_group_linked", user_id=user_id, data=data)
        _audit(
            "incident.group_link", incident, user_id=user_id,
            api_token_id=api_token_id, source=source, data=data,
        )
    return link


def reconcile_merged_group_links(target, source_ids, *, user_id, authority, now):
    """Move open Incident links while the merge transaction holds all group locks."""
    groups = [target.id, *source_ids]
    links = list(incident_core_repo.open_links_for_groups(groups))
    if not any(link.alert_group_id != target.id for link in links):
        return
    if authority.token and not token_allows_operation(authority.token, ["incidents:write"]):
        raise AccessDenied("Incident write permission is required to move alert group links")
    if any(link.incident.team_id != target.team_id for link in links):
        raise AccessDenied("Linked incident is outside the alert group team")
    if len({link.incident_id for link in links}) > 1:
        raise IncidentConflictError("Selected alert groups belong to different open incidents")

    # Link editors lock Incident before AlertGroup. Never wait for that Incident
    # while holding group locks. Re-read links after acquiring it (unlink/close).
    incident = incident_core_repo.lock_incident(links[0].incident_id, skip_locked=True)
    if incident is None:
        raise IncidentConflictError("Incident links are being modified. Retry the merge")
    if incident.team_id != target.team_id:
        raise AccessDenied("Linked incident is outside the alert group team")
    if authority.kind != "internal":
        _require_link_responder(authority.user, incident.team_id)
    links = list(incident_core_repo.open_links_for_groups(groups).order_by(
        IncidentAlertGroupLink.linked_at, IncidentAlertGroupLink.id,
    ))
    sources = [link for link in links if link.alert_group_id != target.id]
    if not sources:
        return
    existing = next((link for link in links if link.alert_group_id == target.id), None)
    relation = (existing or sources[0]).relation_type
    if any(link.relation_type == "primary" for link in sources):
        relation = "primary"
    for link in sources:
        incident_core_repo.remove_link(link.id, user_id=user_id, removed_at=now)
    if existing is None:
        incident_core_repo.create_link(
            incident=incident, alert_group=target, relation_type=relation, linked_by=user_id, linked_at=now,
        )
    elif existing.relation_type != relation:
        existing.relation_type = relation
        existing.save(only=[IncidentAlertGroupLink.relation_type])
    incident_core_repo.compare_and_swap(incident.id, incident.row_version)
    data = {
        "alert_group_id": target.id, "relation_type": relation,
        "source_group_ids": [link.alert_group_id for link in sources],
    }
    incident_core_repo.create_event(incident.id, "incident_group_links_merged", user_id=user_id, data=data)
    _audit(
        "incident.group_links_merge", incident, user_id=user_id, data=data,
        api_token_id=getattr(authority.token, "id", None),
        source="system" if authority.kind == "internal" else "api",
    )


def change_alert_group_relation(
    incident_id, alert_group_id, *, link_id, relation_type, expected_version,
    user, api_token_id=None, source="system",
):
    """Change the active link in place and record the old and new types atomically."""
    _validate_relation_type(relation_type)
    with incident_core_repo.incident_transaction(incident_id) as incident:
        _require_link_responder(user, incident.team_id)
        link = incident_core_repo.active_link(incident.id, alert_group_id)
        if not link:
            raise LookupError("Active Incident/AlertGroup link not found")
        group = incident_core_repo.lock_alert_group(alert_group_id)
        if not group:
            raise LookupError("Alert group not found")
        if group.team_id != incident.team_id:
            raise PermissionError("Alert group is outside the incident team")
        if incident.workflow_status in TERMINAL_STATUSES:
            raise IncidentConflictError("cannot change alert group relations on a terminal incident")
        if link.id != link_id or incident.row_version != expected_version:
            raise IncidentConflictError("incident or alert group link was modified by another request")
        if link.relation_type == relation_type:
            link.incident = incident
            return link
        _require_available_primary(incident.id, relation_type)
        data = {
            "alert_group_id": group.id, "link_id": link.id,
            "from": link.relation_type, "to": relation_type,
        }
        link.relation_type = relation_type
        link.save(only=[IncidentAlertGroupLink.relation_type])
        link.incident = incident_core_repo.compare_and_swap(incident.id, expected_version)
        incident_core_repo.create_event(incident.id, "incident_group_relation_changed", user_id=user.id, data=data)
        _audit(
            "incident.group_relation_change", incident, user_id=user.id,
            api_token_id=api_token_id, source=source, data=data,
        )
    return link


def unlink_alert_group(
    incident_id, alert_group_id, *, user_id=None, api_token_id=None,
    source="system", user=None, link_id=None, expected_version=None,
):
    incident = incident_core_repo.get_incident(incident_id)
    if not incident:
        raise IncidentValidationError("incident not found")
    with incident_core_repo.incident_transaction(incident.id) as locked_incident:
        if user is not None:
            actor = _require_link_responder(user, locked_incident.team_id)
            group = incident_core_repo.lock_alert_group(alert_group_id)
            if group is None:
                return None
            if group.team_id != locked_incident.team_id and not (
                is_admin_user(actor) or (group.team_id and can_respond_team(actor, group.team_id))
            ):
                raise PermissionError("Team responder role is required for this alert group")
        link = incident_core_repo.active_link(incident.id, alert_group_id)
        if not link:
            return None
        if ((link_id is not None and link.id != link_id)
                or (expected_version is not None and locked_incident.row_version != expected_version)):
            raise IncidentConflictError("incident or alert group link was modified after preview")
        removed = incident_core_repo.remove_link(link.id, user_id=user_id)
        data = {"alert_group_id": int(alert_group_id), "relation_type": link.relation_type}
        incident_core_repo.create_event(incident.id, "incident_group_unlinked", user_id=user_id, data=data)
        _audit(
            "incident.group_unlink", incident, user_id=user_id,
            api_token_id=api_token_id, source=source, data=data,
        )
    return removed


def create_incident_from_alert_group(
    alert_group_id,
    *,
    user=None,
    user_id=None,
    api_token_id=None,
    source="system",
    title=None,
    description=None,
    priority_slug=None,
    assignee_id=None,
    notify=True,
    automation=None,
):
    """Create a first-class Incident and primary-link one AlertGroup atomically."""
    with incident_core_repo.write_transaction():
        group = AlertGroup.get_or_none(AlertGroup.id == int(alert_group_id))
        if not group:
            raise IncidentValidationError("alert group not found")
        if not group.team_id:
            raise IncidentValidationError("alert group has no owning team")
        effective_priority = priority_slug or getattr(group, "priority_slug", None)
        if user is not None:
            _require_link_responder(user, group.team_id)
        incident = create_incident(
            team_id=group.team_id,
            service_id=group.service_id,
            title=(title or group.title),
            description=description,
            priority_slug=effective_priority,
            assignee_id=assignee_id,
            user_id=user_id,
            api_token_id=api_token_id,
            source=source,
            notify=False,
            orchestration_role_id=alert_group_role_id(group.id),
            automation=automation,
        )
        link_alert_group(
            incident.id,
            group.id,
            relation_type="primary",
            user_id=user_id,
            api_token_id=api_token_id,
            source=source,
            automation=automation,
        )
    if notify:
        from app.services.incidents.stakeholders import notify_stakeholders
        notify_stakeholders(incident, "created", skip_user_id=user_id)
    return incident

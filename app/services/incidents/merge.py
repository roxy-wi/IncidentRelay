"""Preview and commit a same-team Incident merge against the same locked inputs."""

import hashlib
import json

from app.modules.common import utc_now
from app.modules.db import incident_core_repo as repo
from app.modules.db.models import (
    AlertGroup, IncidentAlertGroupLink, IncidentMerge, IncidentResponder, IncidentService, Service,
)
from app.modules.db.transactions import write_transaction
from app.services.authorization import AccessDenied
from app.services.incidents import core
from app.services.rbac import can_respond_team, is_admin_user


def _resources(model, ids, *, lock):
    """Never wait for a group held by intake while we hold its Incident lock."""
    query = model.select().where(model.id.in_(ids)).order_by(model.id)
    if lock:
        query = repo.lock_available_rows(query)
    rows = {row.id: row for row in query}
    if rows.keys() != ids:
        raise core.IncidentConflictError("Merge resources changed or are busy. Refresh the preview.")
    return rows


def _group_changes(source, target, *, lock):
    links = list(IncidentAlertGroupLink.select().where(
        IncidentAlertGroupLink.incident.in_([source.id, target.id]),
        IncidentAlertGroupLink.removed_at.is_null(True),
    ).order_by(IncidentAlertGroupLink.id))
    groups = _resources(AlertGroup, {link.alert_group_id for link in links}, lock=lock)
    if any(group.team_id != source.team_id for group in groups.values()):
        raise AccessDenied("Linked alert group is outside the incident team")
    source_links = [link for link in links if link.incident_id == source.id]
    target_links = {link.alert_group_id: link for link in links if link.incident_id == target.id}
    for incident_id in (source.id, target.id):
        active = [link for link in links if link.incident_id == incident_id]
        if (len({link.alert_group_id for link in active}) != len(active)
                or sum(link.relation_type == "primary" for link in active) > 1):
            raise core.IncidentConflictError(f"Resolve duplicate active links on incident #{incident_id} before merging")
    conflicting_link = repo.open_links_for_groups(list(groups)).where(
        IncidentAlertGroupLink.incident.not_in([source.id, target.id]),
    ).first()
    if conflicting_link:
        raise core.IncidentConflictError(
            f"Alert group #{conflicting_link.alert_group_id} is linked to another open incident"
        )
    for group in groups.values():
        if group.merged_into_id or group.status == "merged":
            raise core.IncidentConflictError(f"Remove the link to merged alert group #{group.id} before merging incidents")

    primary = next((link.alert_group_id for link in target_links.values() if link.relation_type == "primary"), None)
    moved_groups = []
    primary_conflict = None
    for link in source_links:
        group = groups[link.alert_group_id]
        existing = target_links.get(group.id)
        result = existing.relation_type if existing else link.relation_type
        if link.relation_type == "primary":
            if primary and primary != group.id:
                result = "related"
                primary_conflict = {"source_id": group.id, "target_id": primary}
            else:
                result = "primary"
        moved_groups.append({
            "id": group.id, "title": group.title, "source_link_id": link.id,
            "target_link_id": existing.id if existing else None,
            "relation_type": link.relation_type, "result_type": result,
        })
    link_versions = [(row.id, row.alert_group_id, row.relation_type) for row in links]
    return moved_groups, primary_conflict, link_versions


def _service_changes(source, target, actor, *, lock):
    affected = list(IncidentService.select().where(
        IncidentService.incident.in_([source.id, target.id]),
    ).order_by(IncidentService.id))
    source_services = {row.service_id for row in affected if row.incident_id == source.id}
    if source.service_id:
        source_services.add(source.service_id)
    target_services = {row.service_id for row in affected if row.incident_id == target.id}
    services = _resources(Service, source_services, lock=lock)
    for service in services.values():
        if not (is_admin_user(actor) or (service.team_id and can_respond_team(actor, service.team_id))):
            raise AccessDenied("Responder access to every affected service is required")
    moved_services = [
        {"id": service.id, "name": service.name, "already_linked": service.id in target_services}
        for service in services.values()
    ]
    return moved_services, [(row.id, row.service_id) for row in affected]


def _plan(source, target, actor, *, lock):
    groups, primary_conflict, group_links = _group_changes(source, target, lock=lock)
    services, service_links = _service_changes(source, target, actor, lock=lock)
    requests = list(IncidentResponder.select(IncidentResponder.id).where(
        IncidentResponder.incident == source.id, IncidentResponder.status == "requested",
    ).order_by(IncidentResponder.id).scalars())
    plan = {
        "source": {"id": source.id, "title": source.title, "row_version": source.row_version},
        "target": {"id": target.id, "title": target.title, "row_version": target.row_version},
        "alert_groups": groups,
        "services": services,
        "primary_conflict": primary_conflict,
        "pending_request_count": len(requests),
    }
    # Ordinary link/unlink and service edits do not all bump the Incident version.
    snapshot = [plan, group_links, service_links, requests]
    plan["preview_token"] = hashlib.sha256(json.dumps(snapshot, sort_keys=True).encode()).hexdigest()
    return plan


def merge_incidents(source_id, target_id, *, user, api_token_id=None, preview_token=None, keep_target_primary=False):
    """Return the preview, or atomically apply exactly the confirmed preview."""
    if source_id == target_id:
        raise core.IncidentValidationError("Select two different incidents")
    with write_transaction():
        locked = {pk: repo.lock_incident(pk) for pk in sorted([source_id, target_id])}
        source, target = locked[source_id], locked[target_id]
        if source is None or target is None:
            raise LookupError("Incident not found")
        actor = core._require_link_responder(user, source.team_id)
        if target.team_id != source.team_id or not source.team_id:
            raise AccessDenied("Select an incident owned by the same team")
        if source.workflow_status in core.TERMINAL_STATUSES or target.workflow_status in core.TERMINAL_STATUSES:
            raise core.IncidentConflictError("Only open incidents can be merged")
        plan = _plan(source, target, actor, lock=preview_token is not None)
        if preview_token is None:
            return plan
        if preview_token != plan["preview_token"]:
            raise core.IncidentConflictError("The merge preview is out of date. Refresh it before confirming.")
        if plan["primary_conflict"] and not keep_target_primary:
            raise core.IncidentConflictError("Confirm which primary alert group to keep")

        now = utc_now()
        for group in plan["alert_groups"]:
            repo.remove_link(group["source_link_id"], user_id=actor.id, removed_at=now)
            if group["target_link_id"] is None:
                repo.create_link(incident=target, alert_group=group["id"], relation_type=group["result_type"],
                                 linked_by=actor.id, linked_at=now)
            else:
                (IncidentAlertGroupLink.update(relation_type=group["result_type"])
                 .where(IncidentAlertGroupLink.id == group["target_link_id"]).execute())
        for service in plan["services"]:
            if not service["already_linked"]:
                IncidentService.create(incident=target, service=service["id"], added_at=now)
        IncidentService.delete().where(IncidentService.incident == source.id).execute()
        (IncidentResponder.update(status="expired", responded_at=now, updated_at=now)
         .where(IncidentResponder.incident == source.id, IncidentResponder.status == "requested").execute())
        repo.compare_and_swap(source.id, source.row_version, workflow_status="closed", closed_at=now, closed_by=actor.id)
        repo.compare_and_swap(target.id, target.row_version)
        # Keep earlier source URLs pointing directly at the current canonical Incident.
        IncidentMerge.update(merged_into=target).where(IncidentMerge.merged_into == source.id).execute()
        IncidentMerge.create(source=source, merged_into=target, merged_by=actor.id, merged_at=now)
        data = {"source_incident_id": source.id, "target_incident_id": target.id,
                "alert_group_ids": [group["id"] for group in plan["alert_groups"]],
                "service_ids": [service["id"] for service in plan["services"]],
                "expired_request_count": plan["pending_request_count"], "primary_conflict": plan["primary_conflict"]}
        for incident, event in ((source, "incident_merged_into"), (target, "incident_merged_from")):
            repo.create_event(incident.id, event, user_id=actor.id, data={
                "source_incident_id": source.id, "target_incident_id": target.id,
            })
            core._audit("incident.merge", incident, user_id=actor.id, api_token_id=api_token_id,
                        source="api", data=data)
        return {"source_incident_id": source.id, "merged_into_id": target.id}

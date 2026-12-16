"""Preview and transfer selected links without changing technical alerts."""

import hashlib
import json

from app.modules.common import utc_now
from app.modules.db import incident_core_repo as repo
from app.modules.db.models import AlertGroup, IncidentAlertGroupLink, IncidentService, Service
from app.services.authorization import AccessDenied
from app.services.incidents import core
from app.services.rbac import can_respond_team, is_admin_user


def _selected_links(query, ids, *, lock):
    """The parent is locked. Avoid waiting on resources held by alert intake."""
    if not ids:
        return []
    rows = list(repo.lock_available_rows(query) if lock else query)
    if len(rows) != len(ids):
        raise core.IncidentConflictError("Selected links changed or are busy. Reload the incident.")
    return rows


def _plan(source, title, group_ids, service_ids, actor, *, lock):
    group_links = _selected_links(
        IncidentAlertGroupLink.select(IncidentAlertGroupLink, AlertGroup).join(AlertGroup).where(
            IncidentAlertGroupLink.incident == source.id,
            IncidentAlertGroupLink.removed_at.is_null(True),
            IncidentAlertGroupLink.alert_group.in_(group_ids),
        ).order_by(AlertGroup.id), group_ids, lock=lock,
    )
    if {row.alert_group_id for row in group_links} != set(group_ids):
        raise core.IncidentConflictError("Resolve duplicate alert group links before splitting")
    if any(row.alert_group.team_id != source.team_id for row in group_links):
        raise AccessDenied("Linked alert group is outside the incident team")
    if any(row.alert_group.merged_into_id or row.alert_group.status == "merged" for row in group_links):
        raise core.IncidentConflictError("A selected alert group has been merged")
    if sum(row.relation_type == "primary" for row in group_links) > 1:
        raise core.IncidentConflictError("Only one primary alert group can be transferred")
    if group_ids and repo.open_links_for_groups(group_ids).where(IncidentAlertGroupLink.incident != source.id).exists():
        raise core.IncidentConflictError("An alert group is already linked to another open incident")

    service_links = _selected_links(
        IncidentService.select(IncidentService, Service).join(Service).where(
            IncidentService.incident == source.id,
            IncidentService.service.in_(service_ids),
            Service.deleted == False,  # noqa: E712
        ).order_by(Service.id), service_ids, lock=lock,
    )
    if not is_admin_user(actor):
        for team_id in {row.service.team_id for row in service_links}:
            if not team_id or not can_respond_team(actor, team_id):
                raise AccessDenied("Responder access to every selected service is required")

    plan = {
        "source": {"id": source.id, "title": source.title, "row_version": source.row_version},
        "target": {"title": title, "team_id": source.team_id},
        "alert_groups": [
            {"id": row.alert_group_id, "title": row.alert_group.title, "status": row.alert_group.status,
             "relation_type": row.relation_type, "source_link_id": row.id}
            for row in group_links
        ],
        "services": [
            {"id": row.service_id, "name": row.service.name, "source_link_id": row.id}
            for row in service_links
        ],
    }
    # Removing and re-adding a link need not change the Incident version.
    snapshot = [
        plan,
        [str(row.linked_at) for row in group_links],
        [(row.service.team_id, str(row.added_at)) for row in service_links],
    ]
    plan["preview_token"] = hashlib.sha256(json.dumps(snapshot, sort_keys=True).encode()).hexdigest()
    return plan


def split_incident(source_id, *, title, alert_group_ids, service_ids, user, api_token_id=None, preview_token=None):
    """Preview or atomically move the confirmed links to a newly declared Incident."""
    if not alert_group_ids and not service_ids:
        raise core.IncidentValidationError("Select at least one alert group or affected service")
    with core.mutable_incident(source_id) as source:
        actor = core._require_link_responder(user, source.team_id)
        if not source.team_id or source.workflow_status in core.TERMINAL_STATUSES:
            raise core.IncidentConflictError("Only an open incident with an owning team can be split")
        core._require_team(source.team_id)
        plan = _plan(source, title, alert_group_ids, service_ids, actor, lock=preview_token is not None)
        if preview_token is None:
            return plan
        if preview_token != plan["preview_token"]:
            raise core.IncidentConflictError("The split preview is out of date. Refresh it before confirming.")

        target = core.create_incident(
            team_id=source.team_id, title=title, user_id=actor.id, api_token_id=api_token_id,
            source="api", notify=False,
        )
        now = utc_now()
        for group in plan["alert_groups"]:
            repo.remove_link(group["source_link_id"], user_id=actor.id, removed_at=now)
            repo.create_link(incident=target, alert_group=group["id"], relation_type=group["relation_type"],
                             linked_by=actor.id, linked_at=now)
        if service_ids:
            moved = (IncidentService.update(incident=target, added_at=now)
                     .where(IncidentService.incident == source.id,
                            IncidentService.id.in_([item["source_link_id"] for item in plan["services"]]))
                     .execute())
            if moved != len(service_ids):
                raise core.IncidentConflictError("Affected services changed during the split")
        repo.compare_and_swap(source.id, source.row_version)
        result = {"source_incident_id": source.id, "target_incident_id": target.id}
        details = {**result, "alert_group_ids": alert_group_ids, "service_ids": service_ids}
        for incident, event_type in ((source, "incident_split_to"), (target, "incident_split_from")):
            repo.create_event(incident.id, event_type, user_id=actor.id, data=result)
            core._audit("incident.split", incident, user_id=actor.id, api_token_id=api_token_id,
                        source="api", data=details)
        return result

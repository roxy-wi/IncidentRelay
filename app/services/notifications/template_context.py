"""Explicit data contract for route-attached notification channels."""

from app.modules.db import incident_core_repo
from app.modules.db.models import Alert, AlertGroup
from app.modules.redaction import redact_secrets
from app.services.links import build_alert_web_url, build_source_event_url
from app.services.serializers.common import serialize_utc_datetime


def fields(obj, *names):
    return {name: getattr(obj, name, None) for name in names}


def email_recipient_context(source, assignee):
    user = assignee if source in {"assignee.email", "test_user.email"} else None
    return {"kind": source, **fields(user, "id", "username")}


def notification_context(group, event_type, *, recipient=None, include_incident=True):
    """Use one child for all occurrence metadata, and the AlertGroup for lifecycle data."""
    occurrence = None
    incident = None
    if isinstance(group, AlertGroup) and group.id:
        occurrence = (
            Alert.select()
            .where(Alert.group == group.id, Alert.team == group.team_id)
            .order_by(Alert.last_seen_at.desc(), Alert.id.desc())
            .first()
        )
        if include_incident:
            link = incident_core_repo.active_link_for_group(group.id)
            if link and link.incident.team_id == group.team_id:
                incident = link.incident

    labels = getattr(occurrence, "labels", None) or {}
    payload = getattr(occurrence, "payload", None) or {}
    annotations = {}
    if isinstance(payload, dict):
        annotations = payload.get("annotations")
        instances = payload.get("alerts")
        if not isinstance(annotations, dict) and isinstance(instances, list) and len(instances) == 1:
            if isinstance(instances[0], dict):
                annotations = instances[0].get("annotations")
        if not isinstance(annotations, dict):
            nested = payload.get("alert")
            annotations = nested.get("annotations") if isinstance(nested, dict) else None
        if not isinstance(annotations, dict):
            annotations = payload.get("commonAnnotations", {})
    if not isinstance(annotations, dict):
        annotations = {}

    group_data = fields(group, "id", "title", "message", "status", "severity", "source", "alert_count")
    group_data.update(
        priority=str(getattr(group, "priority_slug", "") or "").upper(),
        common_labels=getattr(group, "common_labels", None) or {},
        url=build_alert_web_url(group),
        event_url=build_source_event_url(group),
    )
    for timestamp in ("first_seen_at", "last_seen_at", "acknowledged_at", "resolved_at"):
        group_data[timestamp] = serialize_utc_datetime(getattr(group, timestamp, None))
    alert = fields(occurrence, "id", "external_id", "title", "message", "source", "severity", "status")
    alert.update(
        labels=labels,
        annotations=annotations,
        priority=str(getattr(occurrence, "priority_slug", "") or "").upper(),
        event_url=build_source_event_url(occurrence),
    )
    return redact_secrets(
        {
            "event": {**group_data, "type": event_type},
            "group": group_data,
            "alert": alert,
            "labels": labels,
            "annotations": annotations,
            "incident": fields(incident, "id", "title", "workflow_status"),
            "team": fields(getattr(group, "team", None), "id", "name", "slug"),
            "route": fields(getattr(group, "route", None), "id", "name", "slug"),
            "service": fields(
                getattr(group, "service", None), "id", "name", "slug", "criticality", "environment", "tier"
            ),
            "assignee": fields(getattr(group, "assignee", None), "id", "username", "display_name"),
            "recipient": recipient or {"kind": "channel", "id": None, "username": None},
        }
    )


def sample_context(event_type):
    """Deterministic preview without a database lookup or a delivery."""
    from types import SimpleNamespace

    group = SimpleNamespace(
        id=42,
        title="Database latency",
        message="Query latency is high",
        status="firing",
        severity="critical",
        source="alertmanager",
        priority_slug="p2",
        common_labels={"service": "compute"},
        alert_count=1,
        first_seen_at="2026-01-01T10:00:00Z",
    )
    if event_type in {"resolved", "acknowledged"}:
        group.status = event_type
        setattr(group, event_type + "_at", "2026-01-01T10:05:00Z")
    data = notification_context(group, event_type)
    data["labels"] = {"alertname": "DatabaseLatency", "instance": "db-01", "service": "compute"}
    data["annotations"] = {
        "description": group.message,
        "runbook_url": "https://example.org/runbooks/database",
    }
    data["assignee"].update(id=5, username="oncall", display_name="On-call engineer")
    data["alert"].update(
        id=7,
        title=group.title,
        labels=data["labels"],
        annotations=data["annotations"],
        priority="P2",
        status=group.status,
        severity=group.severity,
        source=group.source,
        message=group.message,
    )
    data["team"].update(id=1, slug="operations", name="Operations")
    data["service"].update(id=1, slug="compute", name="Compute")
    return data

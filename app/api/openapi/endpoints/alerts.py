from typing import get_args

from app.api.openapi.common import response, path_param, json_body, query_param
from app.api.schemas.alerts import AlertClassification
from app.api.schemas.incidents import IncidentPrioritySlug
from app.api.schemas.teams import ClassificationPolicy
from app.api.openapi.endpoints.business_services import BUSINESS_SERVICE_IMPACT_SCHEMA
from app.api.openapi.endpoints.incidents import INCIDENT_RELATION_TYPE_SCHEMA
from app.services.orchestration.actions import PARTICIPANT_ROLES


def review_schema(*, writable=False):
    """Describe the assessment returned by the API or accepted in a replacement."""
    classification = {"type": "string", "enum": list(get_args(AlertClassification))}
    fields = {
        "version": {"type": "integer", "minimum": 0},
        "classification": classification,
        "note": {"type": "string", "nullable": True, "maxLength": 5000},
        "canonical_group_id": {"type": "integer", "minimum": 1, "nullable": True},
        "incident_id": {"type": "integer", "minimum": 1, "nullable": True},
    }
    if writable:
        fields["create_incident"] = {"type": "boolean", "default": False}
    else:
        classification.update(nullable=True)
        classification["enum"].append(None)
        fields.update({
            "classified_by_id": {"type": "integer", "nullable": True},
            "classified_by": {"type": "string", "nullable": True},
            "classified_by_color": {"type": "string", "pattern": "^#[0-9a-fA-F]{6}$", "nullable": True},
            "classified_at": {"type": "string", "format": "date-time", "nullable": True},
            "can_classify": {"type": "boolean"},
            "classification_policy": {"type": "string", "enum": list(get_args(ClassificationPolicy))},
            "review_required": {"type": "boolean"},
        })
    return {"type": "object", "properties": fields, "additionalProperties": False,
            "required": ["version", "classification"] if writable else list(fields)}


def incident_overrides():
    """Describe optional edits for both ways to declare an Incident from an AlertGroup."""
    return json_body("Optional Incident overrides.", {"type": "object", "properties": {
        "title": {"type": "string", "minLength": 1, "maxLength": 255, "nullable": True},
        "description": {"type": "string", "maxLength": 10000, "nullable": True},
        "priority": {"type": "string", "enum": [*get_args(IncidentPrioritySlug), None], "nullable": True},
        "assignee_id": {"type": "integer", "minimum": 1, "nullable": True},
    }}, required=False)


def incident_draft_operations():
    """Describe idempotent decisions on an AlertGroup's proposed Incident."""
    operations = {}
    for action, state in (("confirm", "confirmed"), ("dismiss", "dismissed")):
        draft_id = string_path_param("draft_id", "UUID from the current AlertGroup details.")
        draft_id["schema"]["format"] = "uuid"
        operation = {
            "tags": ["alerts"], "security": bearer_security(),
            "summary": f"{action.capitalize()} an incident draft",
            "operationId": f"{action}AlertGroupIncidentDraft",
            "description": (
                "Requires responder rights and token scopes alerts:write and incidents:write. "
                "Confirm creates and links the Incident. Dismiss leaves the alert active. "
                "Repeating the same decision returns the original result."
            ),
            "parameters": [path_param("alert_id", "AlertGroup ID."), draft_id],
            "responses": {
                "200": response("Recorded decision.", {
                    "type": "object", "required": ["id", "state", "incident_id"],
                    "properties": {
                        "id": {"type": "string", "format": "uuid"},
                        "state": {"type": "string", "enum": [state]},
                        "incident_id": {"type": "integer", "nullable": True},
                    },
                }),
                "403": response("Access denied."),
                "404": response("AlertGroup or draft not found."),
                "409": response("Draft no longer current, opposite decision recorded or matching Incident open."),
            },
        }
        if action == "confirm":
            operation["requestBody"] = incident_overrides()
            operation["responses"]["400"] = response("Invalid Incident fields.")
        operations["/api/alert-groups/{alert_id}/incident-drafts/{draft_id}/" + action] = {"post": operation}
    return operations


def classification_operations():
    """Document the versioned classification resource."""
    operations = {}
    for method, summary in (("get", "Read AlertGroup classification"), ("put", "Set AlertGroup classification"),
                            ("delete", "Clear AlertGroup classification")):
        operation = {
            "tags": ["alerts"], "summary": summary, "security": bearer_security(),
            "operationId": {"get": "getAlertGroupClassification", "put": "setAlertGroupClassification",
                            "delete": "clearAlertGroupClassification"}[method],
            "parameters": [path_param("alert_id", "AlertGroup ID.")],
            "responses": {
                "200": response("Current assessment.", review_schema()),
                "403": response("Access denied."), "404": response("Group or target unavailable."),
            },
        }
        if method != "get":
            operation["responses"].update({
                "400": response("Invalid assessment. Target errors include a reason: self_target, "
                                "target_is_duplicate or incident_team."),
                "409": response("Classification conflict. The reason is version_changed, disabled, canonical_in_use, "
                                "already_linked or conflict. Reload the assessment after a version change."),
            })
        if method == "put":
            operation["requestBody"] = json_body(
                "Supply the last review version (initially 0). For duplicate, specify exactly one canonical_group_id "
                "or incident_id. For incident, supply incident_id or set create_incident. "
                "Creating an Incident or adding an operational link requires incidents:write in addition to "
                "alerts:write. Selecting an existing target requires read access to that target and its API "
                "domain. Other outcomes accept a note only.", review_schema(writable=True),
            )
        if method == "delete":
            operation["parameters"].append(query_param(
                "version", "Last review version.", {"type": "integer", "minimum": 0}, required=True,
            ))
        operations[method] = operation
    return operations


def string_path_param(name, description):
    """Build a string path parameter."""
    return {
        "name": name,
        "in": "path",
        "required": True,
        "description": description,
        "schema": {"type": "string", "minLength": 1},
    }


def query_array_param(name, description, items_schema=None):
    """Build a repeated query parameter.

    Example:
        ?status=firing&status=acknowledged
    """

    return {
        "name": name,
        "in": "query",
        "required": False,
        "description": description,
        "style": "form",
        "explode": True,
        "schema": {
            "type": "array",
            "items": items_schema or {"type": "string"},
        },
    }


def date_time_property(description, nullable=False):
    """Build an OpenAPI date-time property."""

    schema = {
        "type": "string",
        "format": "date-time",
        "description": description,
    }

    if nullable:
        schema["nullable"] = True

    return schema


def user_short_schema():
    """Build a compact user schema."""

    return {
        "type": "object",
        "nullable": True,
        "properties": {
            "id": {"type": "integer"},
            "username": {"type": "string"},
            "display_name": {"type": "string", "nullable": True},
            "color": {"type": "string", "pattern": "^#[0-9a-f]{6}$"},
            "email": {"type": "string", "nullable": True},
            "telegram_user_id": {"type": "string", "nullable": True},
            "slack_user_id": {"type": "string", "nullable": True},
            "mattermost_user_id": {"type": "string", "nullable": True},
        },
    }


def alert_group_incident_link_schema():
    """Build the active AlertGroup -> Incident link response schema."""
    return {
        "type": "object",
        "nullable": True,
        "properties": {
            "id": {"type": "integer"},
            "relation_type": INCIDENT_RELATION_TYPE_SCHEMA,
            "linked_by_id": {"type": "integer", "nullable": True},
            "linked_at": date_time_property("Time when the AlertGroup was linked to the Incident."),
            "incident": {
                "type": "object",
                "properties": {
                    "id": {"type": "integer"},
                    "type": {"type": "string", "enum": ["incident"]},
                    "title": {"type": "string"},
                    "workflow_status": {"type": "string"},
                    "priority": {"type": "string", "nullable": True},
                    "team_id": {"type": "integer", "nullable": True},
                    "service_id": {"type": "integer", "nullable": True},
                    "assignee_id": {"type": "integer", "nullable": True},
                    "row_version": {"type": "integer"},
                },
            },
        },
    }


def alert_resource_links_schema():
    """Describe typed links extracted from alert labels and stored payloads."""
    return {
        "type": "array",
        "description": "Distinct HTTP(S) links from this alert or the group's latest alert.",
        "items": {
            "type": "object",
            "required": ["kind", "url"],
            "properties": {
                "kind": {"type": "string", "enum": ["source", "dashboard", "panel", "runbook"]},
                "url": {"type": "string", "format": "uri"},
            },
        },
    }


def alert_child_schema(include_payload=False):
    """Build a child alert response schema."""

    properties = {
        "type": {"type": "string", "enum": ["alert"]},
        "id": {"type": "integer"},
        "group_id": {"type": "integer", "nullable": True},
        "team_id": {"type": "integer", "nullable": True},
        "route_id": {"type": "integer", "nullable": True},
        "service_id": {"type": "integer", "nullable": True},
        "rotation_id": {"type": "integer", "nullable": True},
        "source": {"type": "string"},
        "external_id": {"type": "string", "nullable": True},
        "dedup_key": {"type": "string"},
        "group_key": {"type": "string"},
        "title": {"type": "string"},
        "message": {"type": "string", "nullable": True},
        "severity": {"type": "string", "nullable": True},
        "status": {"type": "string"},
        "previous_status": {"type": "string", "nullable": True},
        "silenced": {"type": "boolean"},
        "labels": {"type": "object", "additionalProperties": True},
        "labels_count": {"type": "integer"},
        "resource_links": alert_resource_links_schema(),
        "assignee": {"type": "string", "nullable": True},
        "assignee_id": {"type": "integer", "nullable": True},
        "assignee_details": user_short_schema(),
        "first_seen_at": date_time_property(
            "First time this child alert was seen in UTC.",
        ),
        "last_seen_at": date_time_property(
            "Last time this child alert was seen in UTC.",
        ),
        "resolved_at": date_time_property(
            "Time when this child alert was resolved in UTC.",
            nullable=True,
        ),
    }

    if include_payload:
        properties["payload"] = {
            "type": "object",
            "nullable": True,
            "additionalProperties": True,
        }

    return {
        "type": "object",
        "properties": properties,
    }


def alert_activity_schema():
    """Build one cross-group activity feed item schema."""

    return {
        "type": "object",
        "properties": {
            "id": {"type": "integer"},
            "event_type": {"type": "string"},
            "message": {"type": "string", "nullable": True},
            "created_at": date_time_property("Activity timestamp in UTC."),
            "user": {
                "type": "object",
                "nullable": True,
                "properties": {
                    "id": {"type": "integer"},
                    "username": {"type": "string"},
                    "display_name": {"type": "string", "nullable": True},
                    "color": {"type": "string", "pattern": "^#[0-9a-f]{6}$"},
                },
            },
            "alert_group": {
                "type": "object",
                "properties": {
                    "id": {"type": "integer"},
                    "title": {"type": "string"},
                    "status": {"type": "string"},
                    "severity": {"type": "string", "nullable": True},
                    "priority": {"type": "string", "nullable": True},
                    "team_id": {"type": "integer", "nullable": True},
                    "team_name": {"type": "string", "nullable": True},
                    "team_slug": {"type": "string", "nullable": True},
                },
            },
        },
    }


def alert_event_schema():
    """Build alert event response schema."""

    return {
        "type": "object",
        "properties": {
            "id": {"type": "integer"},
            "alert_id": {"type": "integer", "nullable": True},
            "group_id": {"type": "integer", "nullable": True},
            "event_type": {"type": "string"},
            "message": {"type": "string", "nullable": True},
            "user_id": {"type": "integer", "nullable": True},
            "created_at": date_time_property("Event timestamp in UTC."),
        },
        "additionalProperties": True,
    }


def alert_notification_schema():
    """Build alert notification response schema."""

    return {
        "type": "object",
        "properties": {
            "id": {"type": "integer"},
            "alert_id": {"type": "integer", "nullable": True},
            "group_id": {"type": "integer", "nullable": True},
            "channel_id": {"type": "integer", "nullable": True},
            "provider": {"type": "string", "nullable": True},
            "status": {"type": "string", "nullable": True},
            "event_type": {"type": "string", "nullable": True},
            "external_message_id": {"type": "string", "nullable": True},
            "last_error": {"type": "string", "nullable": True},
            "created_at": date_time_property("Notification record creation timestamp in UTC.", nullable=True),
            "updated_at": date_time_property("Notification record update timestamp in UTC.", nullable=True),
        },
        "additionalProperties": True,
    }


def alert_explain_step_schema():
    """Build alert explain step response schema."""
    return {
        "type": "object",
        "properties": {
            "id": {"type": "integer"},
            "position": {
                "type": "integer",
                "description": "Step order inside this trace.",
            },
            "stage": {
                "type": "string",
                "description": "Processing stage, for example intake, routing, grouping or notification.",
                "example": "routing",
            },
            "code": {
                "type": "string",
                "description": "Machine-readable step code.",
                "example": "route_matched",
            },
            "status": {
                "type": "string",
                "description": "Step status.",
                "example": "success",
            },
            "title": {
                "type": "string",
                "description": "Human-readable step title.",
                "example": "Route matched",
            },
            "message": {
                "type": "string",
                "nullable": True,
                "description": "Optional human-readable details.",
            },
            "data": {
                "type": "object",
                "additionalProperties": True,
                "description": "Step-specific diagnostic data.",
            },
            "created_at": date_time_property(
                "Step creation timestamp in UTC.",
                nullable=True,
            ),
        },
        "additionalProperties": True,
    }


def alert_explain_trace_schema(include_steps=False):
    """Build alert explain trace response schema."""
    properties = {
        "id": {"type": "integer"},
        "trace_id": {
            "type": "string",
            "description": "Public trace id returned by integration ingest responses.",
            "example": "4fd2a8c9-8c2f-44e8-96fd-77b7f03e72f2",
        },
        "mode": {
            "type": "string",
            "description": "Trace mode.",
            "example": "live",
        },
        "trace_level": {
            "type": "string",
            "enum": ["full", "compact"],
            "description": "Detail level recorded for this processing trace.",
            "example": "compact",
        },
        "group_id": {
            "type": "integer",
            "nullable": True,
            "description": "Alert group id when processing created or reused an alert group.",
        },
        "alert_id": {
            "type": "integer",
            "nullable": True,
            "description": "Child alert id when processing created or updated an alert.",
        },
        "source": {
            "type": "string",
            "nullable": True,
            "description": "Alert source.",
            "example": "alertmanager",
        },
        "dedup_key": {
            "type": "string",
            "nullable": True,
            "description": "Normalized alert deduplication key.",
        },
        "status": {
            "type": "string",
            "description": "Trace processing status.",
            "example": "completed",
        },
        "outcome": {
            "type": "string",
            "nullable": True,
            "description": "Processing outcome.",
            "example": "created",
        },
        "reason": {
            "type": "string",
            "nullable": True,
            "description": "Reason for stopped or failed processing.",
        },
        "input_summary": {
            "type": "object",
            "additionalProperties": True,
            "description": "Safe summary of the incoming alert payload.",
        },
        "result": {
            "type": "object",
            "additionalProperties": True,
            "description": "Safe summary of the processing result.",
        },
        "started_at": date_time_property(
            "Trace start timestamp in UTC.",
            nullable=True,
        ),
        "finished_at": date_time_property(
            "Trace finish timestamp in UTC.",
            nullable=True,
        ),
    }

    if include_steps:
        properties["steps"] = {
            "type": "array",
            "items": alert_explain_step_schema(),
        }

    return {
        "type": "object",
        "properties": properties,
        "additionalProperties": True,
    }


def alert_correlation_summary_schema():
    """Build compact alert correlation summary schema."""
    return {
        "type": "object",
        "properties": {
            "total": {"type": "integer", "minimum": 0},
            "root_candidates": {"type": "integer", "minimum": 0},
            "downstream_impacts": {"type": "integer", "minimum": 0},
            "best_score": {"type": "integer", "minimum": 0, "maximum": 100},
            "roles": {
                "type": "array",
                "items": {
                    "type": "string",
                    "enum": ["possible_symptom", "possible_root_cause"],
                },
            },
            "has_correlation": {"type": "boolean"},
        },
        "additionalProperties": True,
    }


def alert_correlation_group_ref_schema():
    """Build compact alert group reference schema for correlations."""
    return {
        "type": "object",
        "nullable": True,
        "properties": {
            "id": {"type": "integer"},
            "title": {"type": "string"},
            "status": {"type": "string"},
            "severity": {"type": "string", "nullable": True},
            "priority": {"type": "string", "nullable": True},
            "service_id": {"type": "integer", "nullable": True},
            "service_slug": {"type": "string", "nullable": True},
            "service_name": {"type": "string", "nullable": True},
            "source": {"type": "string", "nullable": True},
            "last_seen_at": date_time_property("Last seen timestamp in UTC.", nullable=True),
        },
        "additionalProperties": True,
    }


def alert_group_correlation_schema():
    """Build saved alert group correlation schema."""
    group_ref = alert_correlation_group_ref_schema()

    return {
        "type": "object",
        "properties": {
            "id": {"type": "integer"},
            "role": {
                "type": "string",
                "enum": ["possible_symptom", "possible_root_cause", "related"],
            },
            "relation_type": {
                "type": "string",
                "enum": [
                    "possible_root_cause",
                    "possible_downstream_impact",
                    "same_dependency_chain",
                ],
            },
            "direction": {"type": "string", "enum": ["upstream", "downstream"]},
            "score": {"type": "integer", "minimum": 0, "maximum": 100},
            "depth": {"type": "integer", "minimum": 1},
            "dependency_type": {"type": "string", "nullable": True},
            "criticality": {"type": "string", "nullable": True},
            "reason": {"type": "string", "nullable": True},
            "active": {"type": "boolean"},
            "first_seen_at": date_time_property("First correlation timestamp in UTC."),
            "last_seen_at": date_time_property("Last correlation timestamp in UTC."),
            "root_group": group_ref,
            "related_group": group_ref,
            "peer_group": group_ref,
        },
        "additionalProperties": True,
    }


def alert_group_correlations_schema():
    """Build alert group details correlation block schema."""
    return {
        "type": "object",
        "properties": {
            "root_candidates": {
                "type": "array",
                "items": alert_group_correlation_schema(),
            },
            "downstream_impacts": {
                "type": "array",
                "items": alert_group_correlation_schema(),
            },
            "total": {"type": "integer", "minimum": 0},
        },
        "additionalProperties": True,
    }


def alert_group_business_impact_summary_schema():
    return {
        "type": "object",
        "properties": {
            "has_business_impact": {"type": "boolean"},
            "total": {"type": "integer"},
            "highest_status": {
                "type": "string",
                "nullable": True,
                "enum": [
                    "unknown",
                    "operational",
                    "degraded",
                    "partial_outage",
                    "major_outage",
                    "maintenance",
                    None,
                ],
            },
            "highest_score": {"type": "integer"},
            "services": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "business_service_id": {"type": "integer"},
                        "business_service_slug": {"type": "string"},
                        "business_service_name": {"type": "string"},
                        "public_name": {"type": "string"},
                        "impact_status": {"type": "string"},
                        "impact_score": {"type": "integer"},
                    },
                },
            },
        },
    }


def alert_group_schema(include_details=False):
    """Build an alert group response schema."""

    properties = {
        "type": {"type": "string", "enum": ["alert_group"]},
        "id": {"type": "integer"},
        "team_id": {"type": "integer", "nullable": True},
        "team_slug": {"type": "string", "nullable": True},
        "team_name": {"type": "string", "nullable": True},
        "route_id": {"type": "integer", "nullable": True},
        "route_name": {"type": "string", "nullable": True},
        "route_source": {"type": "string", "nullable": True},
        "service_id": {"type": "integer", "nullable": True},
        "service_slug": {"type": "string", "nullable": True},
        "service_name": {"type": "string", "nullable": True},
        "rotation_id": {"type": "integer", "nullable": True},
        "rotation_name": {"type": "string", "nullable": True},
        "rotation_reminder_interval_seconds": {
            "type": "integer",
            "nullable": True,
            "minimum": 0,
            "description": "Reminder interval in seconds. 0 disables reminders.",
        },
        "source": {"type": "string"},
        "group_key": {"type": "string"},
        "title": {"type": "string"},
        "message": {"type": "string", "nullable": True},
        "severity": {"type": "string", "nullable": True},
        "status": {
            "type": "string",
            "enum": ["firing", "acknowledged", "resolved", "silenced", "merged"],
        },
        "previous_status": {"type": "string", "nullable": True},
        "silenced": {"type": "boolean"},
        "shelved": {
            "type": "boolean",
            "description": "Whether this alert group is temporarily shelved.",
        },
        "shelve": {
            "type": "object",
            "nullable": True,
            "description": "Current effective shelf. Shelving does not change technical status.",
            "properties": {
                "active": {"type": "boolean"},
                "id": {"type": "integer"},
                "shelved_at": date_time_property("Shelf start timestamp in UTC."),
                "until": date_time_property("Automatic shelf expiry timestamp in UTC."),
                "reason": {"type": "string", "nullable": True},
                "source": {"type": "string"},
                "shelved_by": user_short_schema(),
            },
        },
        "common_labels": {
            "type": "object",
            "nullable": True,
            "additionalProperties": True,
            "description": "Labels common to all child alerts in this group.",
        },
        "resource_links": alert_resource_links_schema(),
        "label_values": {
            "type": "object",
            "nullable": True,
            "additionalProperties": True,
            "description": "Collected label values across child alerts.",
        },
        "payload_summary": {
            "type": "object",
            "nullable": True,
            "additionalProperties": True,
        },
        "alert_count": {"type": "integer"},
        "firing_count": {"type": "integer"},
        "acknowledged_count": {"type": "integer"},
        "resolved_count": {"type": "integer"},
        "silenced_count": {"type": "integer"},
        "assignee": {"type": "string", "nullable": True},
        "assignee_id": {"type": "integer", "nullable": True},
        "assignee_details": user_short_schema(),
        "acknowledged_by": {"type": "string", "nullable": True},
        "acknowledged_by_details": user_short_schema(),
        "acknowledged_at": date_time_property(
            "Alert group acknowledgement timestamp in UTC.",
            nullable=True,
        ),
        "resolved_by": {"type": "string", "nullable": True},
        "resolved_at": date_time_property(
            "Time when this alert group was resolved in UTC.",
            nullable=True,
        ),
        "first_seen_at": date_time_property(
            "First time any child alert in this group was seen in UTC.",
        ),
        "last_seen_at": date_time_property(
            "Last time any child alert in this group was seen in UTC.",
        ),
        "last_notification_at": date_time_property(
            "Last notification timestamp in UTC.",
            nullable=True,
        ),
        "notification_due_at": date_time_property(
            "Pending notification due timestamp in UTC.",
            nullable=True,
        ),
        "notification_pending": {"type": "boolean"},
        "notification_reason": {"type": "string", "nullable": True},
        "recovery_notification_due_at": date_time_property(
            "Deferred external recovery notification due timestamp (null when not pending).",
            nullable=True,
        ),
        "reminder_count": {"type": "integer"},
        "escalation_level": {"type": "integer"},
        "escalation_rule_role": {"type": "string", "nullable": True},
        "escalation_recipient_ids": {
            "type": "array", "items": {"type": "integer"}, "nullable": True,
            "description": "User IDs selected at the current duty step, or null for a regular assignment.",
        },
        "correlation_summary": alert_correlation_summary_schema(),
        "business_impact_summary": alert_group_business_impact_summary_schema(),
        "merged_into_id": {"type": "integer", "nullable": True},
        "merged_at": date_time_property(
            "Timestamp when this group was merged into another group.",
            nullable=True,
        ),
        "merge_reason": {"type": "string", "nullable": True},
        "created_at": date_time_property("Group creation timestamp in UTC."),
        "updated_at": date_time_property("Group update timestamp in UTC."),
    }

    if include_details:
        properties["alerts"] = {
            "type": "array",
            "items": alert_child_schema(include_payload=True),
        }
        properties["events"] = {
            "type": "array",
            "items": alert_event_schema(),
        }
        properties["review"] = review_schema()
        properties["incident_draft"] = {
            "type": "object", "nullable": True,
            "description": "Pending proposal for the current episode. Tokens need alerts:read and incidents:read.",
            "properties": {
                "id": {"type": "string", "format": "uuid"},
                "title": {"type": "string"},
                "priority": {"type": "string", "nullable": True},
                "created_at": {"type": "string", "format": "date-time"},
                "participant_roles": {
                    "type": "array", "items": {"type": "string", "enum": list(PARTICIPANT_ROLES)},
                    "description": "Roles whose on-call coverage will be checked when confirming this draft.",
                },
            },
        }
        properties["events_pagination"] = {
            "type": "object",
            "additionalProperties": True,
        }
        properties["notifications"] = {
            "type": "array",
            "items": alert_notification_schema(),
        }
        properties["correlations"] = alert_group_correlations_schema()
        properties["business_impacts"] = {
            "type": "array",
            "items": BUSINESS_SERVICE_IMPACT_SCHEMA,
        }

    return {
        "type": "object",
        "properties": properties,
    }


def alert_list_schema():
    """Build list alert groups response schema."""

    item = alert_group_schema()
    item["properties"]["classification"] = review_schema()["properties"]["classification"]
    item["properties"]["review_required"] = {"type": "boolean"}
    item["properties"]["has_incident_draft"] = {"type": "boolean"}
    return {
        "type": "object",
        "properties": {
            "items": {
                "type": "array",
                "items": item,
            },
            "pagination": {
                "type": "object",
                "additionalProperties": True,
            },
            "summary": {
                "type": "object",
                "additionalProperties": True,
            },
            "sort": {
                "type": "object",
                "additionalProperties": True,
            },
        },
    }


def alert_analytics_group_row_schema():
    """Build a compact AlertGroup row used by Alert Analytics v1."""

    return {
        "type": "object",
        "properties": {
            "id": {"type": "integer"},
            "title": {"type": "string"},
            "status": {"type": "string"},
            "severity": {"type": "string", "nullable": True},
            "priority": {"type": "string", "nullable": True},
            "team_id": {"type": "integer", "nullable": True},
            "team_slug": {"type": "string", "nullable": True},
            "team_name": {"type": "string", "nullable": True},
            "service_id": {"type": "integer", "nullable": True},
            "service_slug": {"type": "string", "nullable": True},
            "service_name": {"type": "string", "nullable": True},
            "first_seen_at": date_time_property(
                "First AlertGroup occurrence timestamp in UTC.",
                nullable=True,
            ),
            "last_seen_at": date_time_property(
                "Most recent AlertGroup activity timestamp in UTC.",
                nullable=True,
            ),
            "acknowledged_at": date_time_property(
                "AlertGroup acknowledgement timestamp in UTC.",
                nullable=True,
            ),
            "resolved_at": date_time_property(
                "AlertGroup resolution timestamp in UTC.",
                nullable=True,
            ),
            "age_seconds": {
                "type": "integer",
                "minimum": 0,
                "nullable": True,
            },
            "problem": {"type": "string", "nullable": True},
        },
    }


def alert_analytics_schema():
    """Build Alert Analytics v1 response schema."""

    nullable_duration = {
        "type": "integer",
        "minimum": 0,
        "nullable": True,
    }
    nullable_ratio = {
        "type": "number",
        "minimum": 0,
        "maximum": 1,
        "nullable": True,
    }
    group_row = alert_analytics_group_row_schema()

    schema = {
        "type": "object",
        "properties": {
            "version": {"type": "integer", "enum": [1]},
            "window": {
                "type": "object",
                "properties": {
                    "days": {"type": "integer", "minimum": 1, "maximum": 365},
                    "since": date_time_property("Analytics window start in UTC."),
                    "until": date_time_property("Analytics window end in UTC."),
                },
            },
            "summary": {
                "type": "object",
                "properties": {
                    "alert_groups": {"type": "integer", "minimum": 0},
                    "occurrences": {"type": "integer", "minimum": 0},
                    "open_now": {"type": "integer", "minimum": 0},
                    "unacknowledged": {"type": "integer", "minimum": 0},
                    "ack_rate": nullable_ratio,
                    "resolved_without_ack": {"type": "integer", "minimum": 0},
                    "mtta_seconds_p50": nullable_duration,
                    "mtta_seconds_p95": nullable_duration,
                    "mttr_seconds_p50": nullable_duration,
                    "mttr_seconds_p95": nullable_duration,
                },
            },
            "top_noisy": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "alertname": {"type": "string"},
                        "occurrences": {"type": "integer", "minimum": 0},
                        "groups": {"type": "integer", "minimum": 0},
                        "dedup_ratio": {
                            "type": "number",
                            "minimum": 0,
                            "nullable": True,
                        },
                        "open": {"type": "integer", "minimum": 0},
                        "ack_rate": nullable_ratio,
                    },
                },
            },
            "oldest_unresolved": {
                "type": "array",
                "items": group_row,
            },
            "attention": {
                "type": "object",
                "properties": {
                    "unacknowledged": {
                        "type": "array",
                        "items": group_row,
                    },
                    "resolved_without_ack": {
                        "type": "array",
                        "items": group_row,
                    },
                    "resolved_without_ack_by_alert": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "alertname": {"type": "string"},
                                "resolved_groups": {
                                    "type": "integer",
                                    "minimum": 0,
                                },
                                "resolved_without_ack": {
                                    "type": "integer",
                                    "minimum": 0,
                                },
                                "rate": nullable_ratio,
                                "median_lifetime_seconds": nullable_duration,
                            },
                        },
                    },
                },
            },
            "series": {
                "type": "object",
                "properties": {
                    "lifecycle_by_day": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "bucket": {"type": "string", "format": "date"},
                                "created": {"type": "integer", "minimum": 0},
                                "acknowledged": {"type": "integer", "minimum": 0},
                                "resolved": {"type": "integer", "minimum": 0},
                            },
                        },
                    },
                },
            },
            "filters": {
                "type": "object",
                "properties": {
                    "team_id": {"type": "integer", "nullable": True},
                    "days": {"type": "integer", "minimum": 1, "maximum": 365},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 50},
                },
            },
        },
    }

    metric_properties = {
        key: value
        for key, value in schema["properties"]["summary"]["properties"].items()
        if key not in {"open_now", "unacknowledged"}
    }
    metric_properties.update(
        {
            key: {"type": "integer", "minimum": 0}
            for key in ("ack_eligible", "mtta_samples", "mttr_samples")
        }
    )
    metrics = {"type": "object", "properties": metric_properties}
    window = {
        "type": "object",
        "properties": {
            "since": date_time_property("Inclusive start in UTC."),
            "until": date_time_property("Exclusive end in UTC."),
        },
    }
    schema["properties"].update(
        {
            "comparison": {
                "type": "object",
                "properties": {
                    "previous_window": window,
                    "current": metrics,
                    "previous": metrics,
                    "deltas": {
                        "type": "object",
                        "additionalProperties": {
                            "type": "object",
                            "properties": {
                                "absolute": {"type": "number", "nullable": True},
                                "percent": {"type": "number", "nullable": True},
                            },
                        },
                    },
                },
            },
            "heatmap": {
                "type": "object",
                "properties": {
                    "timezone": {"type": "string"},
                    "cells": {
                        "type": "array",
                        "minItems": 168,
                        "maxItems": 168,
                        "items": {
                            "type": "object",
                            "properties": {
                                "weekday": {
                                    "type": "integer",
                                    "minimum": 0,
                                    "maximum": 6,
                                    "description": "Monday = 0.",
                                },
                                "hour": {"type": "integer", "minimum": 0, "maximum": 23},
                                "count": {"type": "integer", "minimum": 0},
                            },
                        },
                    },
                },
            },
            "noise_growth": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "alertname": {"type": "string"},
                        "current": {"type": "integer", "minimum": 0},
                        "previous": {"type": "integer", "minimum": 0},
                        "increase": {"type": "integer", "minimum": 1},
                        "percent": {"type": "number", "nullable": True},
                    },
                },
            },
        }
    )
    return schema


def alert_group_merge_request_schema():
    """Build alert group merge request schema."""

    return {
        "type": "object",
        "required": ["source_group_ids"],
        "properties": {
            "source_group_ids": {
                "type": "array",
                "minItems": 1,
                "items": {"type": "integer", "minimum": 1},
                "description": "Source group ids. Their child alerts are moved into the target group.",
            },
            "reason": {
                "type": "string",
                "nullable": True,
                "description": "Optional human-readable merge reason.",
            },
        },
    }


def alert_comment_user_schema():
    """Build compact alert comment author schema."""
    return {
        "type": "object",
        "nullable": True,
        "properties": {
            "id": {"type": "integer", "readOnly": True, "example": 7},
            "username": {"type": "string", "nullable": True, "example": "alice"},
            "display_name": {"type": "string", "nullable": True, "example": "Alice"},
            "email": {
                "type": "string",
                "format": "email",
                "nullable": True,
                "example": "alice@example.com",
            },
        },
    }


def alert_comment_schema():
    """Build alert comment response schema."""
    return {
        "type": "object",
        "properties": {
            "id": {"type": "integer", "readOnly": True, "example": 42},
            "group_id": {
                "type": "integer",
                "nullable": True,
                "description": "Alert group id.",
                "example": 1001,
            },
            "alert_id": {
                "type": "integer",
                "nullable": True,
                "description": "Concrete child alert id when the comment is attached to a child alert.",
                "example": None,
            },
            "user_id": {
                "type": "integer",
                "nullable": True,
                "description": "Author user id.",
                "example": 7,
            },
            "user": alert_comment_user_schema(),
            "source": {
                "type": "string",
                "readOnly": True,
                "description": "Comment origin: web or max.",
                "example": "max",
            },
            "author_is_fallback": {
                "type": "boolean",
                "readOnly": True,
                "description": "MAX did not disclose the author; user is the default system administrator, not the verified sender.",
            },
            "body": {
                "type": "string",
                "description": "Comment text.",
                "minLength": 1,
                "maxLength": 5000,
                "example": "Investigating disk usage on host1.",
            },
            "created_at": date_time_property("Comment creation timestamp in UTC."),
            "updated_at": date_time_property("Last comment update timestamp in UTC."),
            "edited": {
                "type": "boolean",
                "description": "True when updated_at is later than created_at.",
                "example": False,
            },
        },
    }




def alert_comment_create_request_schema():
    """Build alert comment create request schema."""
    return {
        "type": "object",
        "required": ["body"],
        "properties": {
            "body": {
                "type": "string",
                "minLength": 1,
                "maxLength": 5000,
                "description": "Comment body. Leading and trailing whitespace is trimmed.",
            },
        },
    }


def alert_comment_update_request_schema():
    """Build alert comment update request schema."""
    return {
        "type": "object",
        "required": ["body"],
        "properties": {
            "body": {
                "type": "string",
                "minLength": 1,
                "maxLength": 5000,
                "description": "Updated comment body. Leading and trailing whitespace is trimmed.",
            },
        },
    }


def delete_alert_comment_response_schema():
    """Build delete alert comment response schema."""
    return {
        "type": "object",
        "properties": {
            "deleted": {"type": "boolean"},
            "id": {"type": "integer"},
        },
    }


def tags():
    """Return OpenAPI tags."""

    return [
        {
            "name": "alerts",
            "description": (
                "Alert group lifecycle endpoints. /api/alert-groups returns "
                "alert groups. Each group contains one or more child alerts."
            ),
        }
    ]


def bearer_security():
    """Return bearer auth security requirement."""

    return [{"bearerAuth": []}]


def paths():
    """Return OpenAPI paths for alert group endpoints."""

    status_schema = {
        "type": "string",
        "enum": ["firing", "acknowledged", "resolved", "silenced", "merged"],
    }

    severity_schema = {"type": "string"}

    return {
        "/api/alert-groups": {
            "get": {
                "tags": ["alerts"],
                "summary": "List alert groups",
                "description": (
                    "Returns alert groups with optional filtering and sorting. "
                    "Use repeated query parameters for multi-value filters, for example "
                    "?status=firing&status=acknowledged."
                ),
                "operationId": "listAlertGroups",
                "security": bearer_security(),
                "parameters": [
                    query_param(
                        "team_id",
                        "Filter alert groups by team id.",
                        {"type": "integer", "minimum": 1},
                    ),
                    query_array_param(
                        "status",
                        "Filter by one or more group statuses.",
                        status_schema,
                    ),
                    query_array_param(
                        "classification",
                        "Match any selected outcome, none for unclassified, or review_required for resolved groups awaiting mandatory review.",
                        {"type": "string", "enum": [*get_args(AlertClassification), "none", "review_required"]},
                    ),
                    query_array_param(
                        "severity",
                        "Filter by one or more severities.",
                        severity_schema,
                    ),
                    query_array_param(
                        "service_id",
                        "Filter by one or more service ids.",
                        {"type": "integer", "minimum": 1},
                    ),
                    query_param(
                        "source",
                        "Filter by source: alertmanager, zabbix or webhook.",
                    ),
                    query_param("service_slug", "Filter by service slug."),
                    query_param("service_status", "Filter by service status."),
                    query_param("service_criticality", "Filter by service criticality."),
                    query_param(
                        "involvement",
                        "Current user's involvement: assigned to the alert group, responder "
                        "(requested, accepted or resolved) or active stakeholder of a linked "
                        "Incident, or any of these. Removed links do not count. Does not "
                        "expand team permissions. Returns no groups without a user identity.",
                        {"type": "string", "enum": ["assigned", "responder", "stakeholder", "any"]},
                    ),
                    query_param(
                        "assigned_to_me",
                        "Legacy assignment filter; combined with involvement using AND.",
                        {"type": "boolean", "default": False},
                    ),
                    query_param(
                        "include_merged",
                        "Set to 1 to include groups marked as merged.",
                        {"type": "string", "enum": ["0", "1"], "default": "0"},
                    ),
                    query_param(
                        "shelved",
                        "Set to 1 to return only currently shelved alert groups.",
                        {"type": "string", "enum": ["0", "1"], "default": "0"},
                    ),
                    query_param(
                        "incident_draft",
                        "Limit results to pending incident drafts. Requires alerts:read and incidents:read.",
                        {"type": "string", "enum": ["0", "1"], "default": "0"},
                    ),
                    query_param(
                        "sort",
                        "Sort field.",
                        {
                            "type": "string",
                            "enum": [
                                "id",
                                "status",
                                "title",
                                "severity",
                                "team",
                                "assignee",
                                "created",
                                "last_seen",
                                "activity",
                                "reminders",
                            ],
                            "default": "activity",
                        },
                    ),
                    query_param(
                        "order",
                        "Sort order.",
                        {
                            "type": "string",
                            "enum": ["asc", "desc"],
                            "default": "desc",
                        },
                    ),
                    query_param(
                        "search",
                        "Search text in group and child alert fields, including labels, or use one "
                        "case-sensitive label=value condition. Values may be double-quoted JSON strings. "
                        "Exact label conditions only match scalar labels, not titles or payload fields. "
                        "With search_mode=labels, use expressions like env=prod AND (region=eu OR region=us).",
                        {
                            "type": "string",
                            "maxLength": 300,
                            "example": "alertgroup=NET_GOBGPD_GROUP AND priority=2",
                        },
                    ),
                    query_param(
                        "search_mode",
                        "Require one child alert to match the entire search expression. AND precedes OR. "
                        "Up to 20 conditions and 5 nested parentheses. Omit for legacy search.",
                        {"type": "string", "enum": ["labels"], "example": "labels"},
                    ),
                    query_param(
                        "page",
                        "Page number.",
                        {"type": "integer", "minimum": 1, "default": 1},
                    ),
                    query_param(
                        "page_size",
                        "Rows per page. Maximum value is 100.",
                        {
                            "type": "integer",
                            "minimum": 1,
                            "maximum": 100,
                            "default": 25,
                        },
                    ),
                ],
                "responses": {
                    "200": response("List of alert groups.", alert_list_schema()),
                    "401": response("Authentication required."),
                    "403": response("Access denied."),
                },
            },
            "post": {
                "tags": ["alerts"],
                "summary": "Create manual AlertGroup",
                "description": "Creates exactly one technical AlertGroup and one manual child Alert in the same transaction. It does not create a first-class Incident.",
                "operationId": "createManualAlertGroup",
                "security": bearer_security(),
                "requestBody": json_body("Manual AlertGroup fields.", {
                    "type": "object",
                    "required": ["team_id", "title"],
                    "properties": {
                        "team_id": {"type": "integer", "minimum": 1},
                        "service_id": {"type": "integer", "minimum": 1, "nullable": True},
                        "title": {"type": "string", "minLength": 1, "maxLength": 500},
                        "message": {"type": "string", "nullable": True},
                        "severity": {"type": "string"},
                        "priority": {"type": "string", "enum": ["p1", "p2", "p3", "p4", "p5"], "nullable": True},
                        "notify": {"type": "boolean", "default": True},
                    },
                }),
                "responses": {
                    "201": response("Manual AlertGroup created.", alert_group_schema(include_details=True)),
                    "400": response("Validation error."),
                    "403": response("Access denied."),
                    "404": response("Team or service not found."),
                },
            }
        },
        "/api/alert-groups/{target_group_id}/merge": {
            "post": {
                "tags": ["alerts"],
                "summary": "Merge alert groups",
                "description": (
                    "Moves child alerts from source groups into the target group. "
                    "Transfers open Incident links to the target, preserving a primary relation. "
                    "Moving links requires incidents:write for API tokens. "
                    "Source groups are marked as merged. The response is the recalculated target group."
                ),
                "operationId": "mergeAlertGroups",
                "security": bearer_security(),
                "parameters": [
                    path_param("target_group_id", "Target alert group id."),
                ],
                "requestBody": json_body(
                    "Merge target and source alert groups.",
                    alert_group_merge_request_schema(),
                ),
                "responses": {
                    "200": response("Merged target alert group.", alert_group_schema(include_details=True)),
                    "400": response("Invalid merge request."),
                    "401": response("Authentication required."),
                    "403": response("Access denied."),
                    "404": response("Alert group not found."),
                    "409": response("Merge conflict, including links to different open Incidents."),
                },
            }
        },
        "/api/alert-groups/label-suggestions": {
            "get": {
                "tags": ["alerts"],
                "summary": "Suggest alert label keys or values",
                "description": (
                    "Samples the 200 most recently seen child alerts in readable, unmerged groups "
                    "within the active group and selected services. Returns up to 20 distinct strings "
                    "ordered by frequency, then text. The sample is not exhaustive. Omit key to suggest names. "
                    "For example, key=env&prefix=pr suggests values such as prod. Values are raw strings. "
                    "Quote and escape them as JSON strings when constructing search expressions."
                ),
                "operationId": "listAlertLabelSuggestions",
                "security": bearer_security(),
                "parameters": [
                    query_param("team_id", "One readable team.", {"type": "integer", "minimum": 1}),
                    query_array_param("service_id", "Filter groups by service.", {"type": "integer", "minimum": 1}),
                    query_param(
                        "key", "Exact label name. Omit to suggest names instead of values.",
                        {"type": "string", "minLength": 1, "maxLength": 300, "example": "env"},
                    ),
                    query_param(
                        "prefix", "Case-sensitive prefix. Spaces are significant.",
                        {"type": "string", "maxLength": 300, "example": "pr"},
                    ),
                ],
                "responses": {
                    "200": response(
                        "Suggested label names or scalar values.",
                        {
                            "type": "object",
                            "required": ["items"],
                            "example": {"items": ["prod", "preview"]},
                            "properties": {
                                "items": {"type": "array", "maxItems": 20, "items": {"type": "string"}},
                            },
                        },
                    ),
                    "400": response("Invalid suggestion parameters."),
                    "401": response("Authentication required."),
                    "403": response("Team access denied."),
                    "503": response("Label suggestions temporarily unavailable."),
                },
            }
        },
        "/api/alert-groups/activity": {
            "get": {
                "tags": ["alerts"],
                "summary": "List recent alert group activity",
                "description": (
                    "Returns the newest meaningful lifecycle and operator events "
                    "across AlertGroups visible to the current user."
                ),
                "operationId": "listAlertGroupActivity",
                "security": bearer_security(),
                "parameters": [
                    query_param(
                        "team_id",
                        "Restrict activity to one readable team.",
                        {"type": "integer", "minimum": 1},
                    ),
                    query_param(
                        "limit",
                        "Maximum number of activity entries.",
                        {"type": "integer", "minimum": 1, "maximum": 25, "default": 6},
                    ),
                ],
                "responses": {
                    "200": response(
                        "Recent alert group activity.",
                        {
                            "type": "object",
                            "properties": {
                                "items": {
                                    "type": "array",
                                    "items": alert_activity_schema(),
                                },
                            },
                        },
                    ),
                    "401": response("Authentication required."),
                    "403": response("Access denied."),
                },
            }
        },
        "/api/alert-groups/analytics": {
            "get": {
                "tags": ["alerts"],
                "summary": "Get alert analytics",
                "description": (
                    "Returns Alert Analytics v1 for a rolling time window. "
                    "Occurrences are persisted child Alert lifecycle rows; repeated updates "
                    "to the same still-open child alert are not counted as separate occurrences. "
                    "Response-quality metrics exclude currently maintenance- or orchestration-suppressed "
                    "groups. Oldest unresolved rows are current-state and may predate the selected window. "
                    "Periods are adjacent half-open windows [since, until). Response samples use timestamps before each "
                    "window end. Comparison uses retained records and current saved lifecycle timestamps, not historical snapshots."
                ),
                "operationId": "getAlertAnalytics",
                "security": bearer_security(),
                "parameters": [
                    query_param(
                        "timezone",
                        "IANA timezone for weekday/hour buckets.",
                        {"type": "string", "default": "UTC"},
                    ),
                    query_param(
                        "team_id",
                        "Restrict analytics to one readable team.",
                        {"type": "integer", "minimum": 1},
                    ),
                    query_param(
                        "days",
                        "Rolling analytics window in days.",
                        {
                            "type": "integer",
                            "minimum": 1,
                            "maximum": 365,
                            "default": 30,
                        },
                    ),
                    query_param(
                        "limit",
                        "Maximum rows in each ranked or attention list.",
                        {
                            "type": "integer",
                            "minimum": 1,
                            "maximum": 50,
                            "default": 10,
                        },
                    ),
                ],
                "responses": {
                    "200": response(
                        "Alert analytics.",
                        alert_analytics_schema(),
                    ),
                    "400": response("Validation error."),
                    "401": response("Authentication required."),
                    "403": response("Access denied."),
                },
            }
        },
        "/api/alert-groups/analytics/selection": {
            "get": {
                "tags": ["alerts"],
                "summary": "Inspect groups behind an analytics metric",
                "operationId": "getAlertAnalyticsSelection",
                "security": bearer_security(),
                "description": "Returns exact contributing groups with the same team access checks. Occurrences are grouped by parent group; alert names match exactly. Windows are limited to 365 days. Record changes and retention cleanup can change the selection after analytics was loaded.",
                "parameters": [
                    query_param("team_id", "Readable team.", {"type": "integer", "minimum": 1}),
                    query_param(
                        "since",
                        "Inclusive UTC/offset timestamp.",
                        {"type": "string", "format": "date-time"},
                        required=True,
                    ),
                    query_param(
                        "until",
                        "Exclusive UTC/offset timestamp.",
                        {"type": "string", "format": "date-time"},
                        required=True,
                    ),
                    query_param(
                        "metric",
                        "ACK rate selects its eligible cohort; MTTA/MTTR select completed samples.",
                        {
                            "type": "string",
                            "enum": [
                                "alert_groups",
                                "occurrences",
                                "ack_rate",
                                "mtta",
                                "mttr",
                                "resolved_without_ack",
                            ],
                        },
                        required=True,
                    ),
                    query_param(
                        "alertname",
                        "Exact occurrence name; only valid with metric=occurrences.",
                        {"type": "string", "maxLength": 5000},
                    ),
                    query_param(
                        "timezone",
                        "IANA timezone for heatmap selection.",
                        {"type": "string", "default": "UTC"},
                    ),
                    query_param(
                        "weekday",
                        "Monday=0; requires hour and metric=alert_groups.",
                        {"type": "integer", "minimum": 0, "maximum": 6},
                    ),
                    query_param(
                        "hour",
                        "Local hour; requires weekday.",
                        {"type": "integer", "minimum": 0, "maximum": 23},
                    ),
                    query_param(
                        "page",
                        "Page number.",
                        {"type": "integer", "minimum": 1, "maximum": 1000000},
                    ),
                    query_param(
                        "page_size",
                        "Page size.",
                        {"type": "integer", "minimum": 1, "maximum": 100, "default": 25},
                    ),
                ],
                "responses": {
                    "200": response(
                        "Matching groups.",
                        {
                            "type": "object",
                            "properties": {
                                "items": {
                                    "type": "array",
                                    "items": {
                                        "allOf": [
                                            alert_analytics_group_row_schema(),
                                            {
                                                "type": "object",
                                                "properties": {
                                                    "occurrences": {
                                                        "type": "integer",
                                                        "nullable": True,
                                                        "minimum": 0,
                                                    }
                                                },
                                            },
                                        ]
                                    },
                                },
                                "unlinked_occurrences": {"type": "integer", "minimum": 0},
                                "pagination": {
                                    "type": "object",
                                    "properties": {
                                        **{
                                            key: {"type": "integer"}
                                            for key in (
                                                "page",
                                                "page_size",
                                                "total_items",
                                                "total_pages",
                                            )
                                        },
                                        "has_prev": {"type": "boolean"},
                                        "has_next": {"type": "boolean"},
                                    },
                                },
                            },
                        },
                    ),
                    "400": response("Validation error."),
                    "401": response("Authentication required."),
                    "403": response("Access denied."),
                },
            },
        },
        "/api/alert-groups/{alert_id}": {
            "get": {
                "tags": ["alerts"],
                "summary": "Get alert group",
                "description": (
                    "Returns a single alert group with child alerts, group-level events and "
                    "notification delivery records."
                ),
                "operationId": "getAlertGroup",
                "security": bearer_security(),
                "parameters": [
                    path_param("alert_id", "Alert group id."),
                    query_param(
                        "events_page",
                        "Optional embedded event-history page. Supplying this or events_page_size enables bounded event history in the detail response.",
                        {"type": "integer", "minimum": 1},
                    ),
                    query_param(
                        "events_page_size",
                        "Optional embedded event-history page size. Maximum 100.",
                        {"type": "integer", "minimum": 1, "maximum": 100},
                    ),
                ],
                "responses": {
                    "200": response(
                        "Alert group details.",
                        alert_group_schema(include_details=True),
                    ),
                    "401": response("Authentication required."),
                    "403": response("Access denied."),
                    "404": response("Alert group not found."),
                },
            }
        },
        "/api/alert-groups/{alert_id}/explain": {
            "get": {
                "tags": ["alerts"],
                "summary": "List alert explain traces",
                "description": (
                    "Returns explain traces linked to an alert group. "
                    "The alert_id path parameter is the alert group id used by the alert details endpoint."
                ),
                "operationId": "listAlertExplainTraces",
                "security": bearer_security(),
                "parameters": [
                    path_param("alert_id", "Alert group id."),
                ],
                "responses": {
                    "200": response(
                        "List of explain traces linked to the alert group.",
                        {
                            "type": "array",
                            "items": alert_explain_trace_schema(
                                include_steps=False,
                            ),
                        },
                    ),
                    "401": response("Authentication required."),
                    "403": response("Access denied."),
                    "404": response("Alert group not found."),
                },
            },
        },

        "/api/alert-groups/explain/{trace_id}": {
            "get": {
                "tags": ["alerts"],
                "summary": "Get alert explain trace",
                "description": (
                    "Returns one explain trace with ordered processing steps. "
                    "Traces linked to an alert group use alert group read access checks. "
                    "Orphan traces without group_id can be read only by administrators."
                ),
                "operationId": "getAlertExplainTrace",
                "security": bearer_security(),
                "parameters": [
                    string_path_param(
                        "trace_id",
                        "Explain trace id returned by an integration ingest response.",
                    ),
                ],
                "responses": {
                    "200": response(
                        "Explain trace with ordered processing steps.",
                        alert_explain_trace_schema(include_steps=True),
                    ),
                    "401": response("Authentication required."),
                    "403": response("Access denied."),
                    "404": response("Alert explain trace not found."),
                },
            },
        },
        "/api/alert-groups/{alert_id}/acknowledge": {
            "post": {
                "tags": ["alerts"],
                "summary": "Acknowledge alert group",
                "description": (
                    "Marks an alert group as acknowledged and cancels queued firing/reminder/"
                    "escalation deliveries. Child alerts are not individually acknowledged. "
                    "A new child normally reopens the group. On routes grouped only by a "
                    "non-empty incident_key, correlated children preserve acknowledgement "
                    "unless they raise the effective incident priority."
                ),
                "operationId": "acknowledgeAlertGroup",
                "security": bearer_security(),
                "parameters": [
                    path_param("alert_id", "Alert group id."),
                ],
                "requestBody": json_body(
                    "Optional acknowledge user.",
                    {
                        "type": "object",
                        "properties": {
                            "user_id": {
                                "type": "integer",
                                "minimum": 1,
                                "nullable": True,
                            },
                        },
                    },
                    required=False,
                ),
                "responses": {
                    "200": response("Alert group acknowledged.", alert_group_schema()),
                    "401": response("Authentication required."),
                    "403": response("Access denied."),
                    "404": response("Alert group not found."),
                },
            }
        },
        "/api/alert-groups/{alert_id}/shelve": {
            "post": {
                "tags": ["alerts"],
                "summary": "Shelve alert group",
                "description": (
                    "Temporarily pauses notification, update, reminder and escalation delivery "
                    "for one open alert group without changing its technical status or service impact."
                ),
                "operationId": "shelveAlertGroup",
                "security": bearer_security(),
                "parameters": [path_param("alert_id", "Alert group id.")],
                "requestBody": json_body(
                    "Shelf duration and optional reason.",
                    {
                        "type": "object",
                        "properties": {
                            "duration_seconds": {
                                "type": "integer", "minimum": 60, "maximum": 604800, "default": 3600
                            },
                            "reason": {"type": "string", "nullable": True, "maxLength": 1000},
                        },
                    },
                ),
                "responses": {
                    "200": response("Alert group shelved.", alert_group_schema()),
                    "400": response("Invalid shelf request."),
                    "401": response("Authentication required."),
                    "403": response("Access denied."),
                    "404": response("Alert group not found."),
                },
            }
        },
        "/api/alert-groups/{alert_id}/unshelve": {
            "post": {
                "tags": ["alerts"],
                "summary": "Unshelve alert group",
                "description": (
                    "Ends the current shelf. If the group is still firing, IncidentRelay sends "
                    "the current state and restarts escalation from the unshelve time."
                ),
                "operationId": "unshelveAlertGroup",
                "security": bearer_security(),
                "parameters": [path_param("alert_id", "Alert group id.")],
                "responses": {
                    "200": response("Alert group unshelved.", alert_group_schema()),
                    "401": response("Authentication required."),
                    "403": response("Access denied."),
                    "404": response("Alert group not found."),
                },
            }
        },
        "/api/alert-groups/{alert_id}/resolve": {
            "post": {
                "tags": ["alerts"],
                "summary": "Resolve alert group",
                "description": (
                    "Marks an alert group as resolved and resolves all child alerts in the group. "
                    "If the group was already notified, a resolved notification is sent."
                ),
                "operationId": "resolveAlertGroup",
                "security": bearer_security(),
                "parameters": [
                    path_param("alert_id", "Alert group id."),
                ],
                "requestBody": json_body(
                    "Optional resolve user.",
                    {
                        "type": "object",
                        "properties": {
                            "user_id": {
                                "type": "integer",
                                "minimum": 1,
                                "nullable": True,
                            },
                        },
                    },
                    required=False,
                ),
                "responses": {
                    "200": response("Alert group resolved.", alert_group_schema()),
                    "409": response("Team policy requires classification before manual resolution."),
                    "401": response("Authentication required."),
                    "403": response("Access denied."),
                    "404": response("Alert group not found."),
                },
            }
        },
        "/api/alert-groups/{alert_id}/events": {
            "get": {
                "tags": ["alerts"],
                "summary": "List alert group events",
                "description": (
                    "Returns group-level events and child-alert events for an alert group. "
                    "This is the main debug endpoint for notifications, reminders, escalations and merge history."
                ),
                "operationId": "listAlertGroupEvents",
                "security": bearer_security(),
                "parameters": [
                    path_param("alert_id", "Alert group id."),
                    query_param(
                        "page",
                        "Optional page number. Supplying page or page_size enables paginated object response.",
                        {"type": "integer", "minimum": 1, "default": 1},
                    ),
                    query_param(
                        "page_size",
                        "Optional page size. Maximum 100.",
                        {"type": "integer", "minimum": 1, "maximum": 100, "default": 50},
                    ),
                ],
                "responses": {
                    "200": response(
                        "Alert group event history. Without pagination parameters the legacy array response is preserved.",
                        {
                            "oneOf": [
                                {
                                    "type": "array",
                                    "items": alert_event_schema(),
                                },
                                {
                                    "type": "object",
                                    "properties": {
                                        "items": {
                                            "type": "array",
                                            "items": alert_event_schema(),
                                        },
                                        "pagination": {
                                            "type": "object",
                                            "additionalProperties": True,
                                        },
                                    },
                                },
                            ]
                        },
                    ),
                    "401": response("Authentication required."),
                    "403": response("Access denied."),
                    "404": response("Alert group not found."),
                },
            }
        },
        "/api/alert-groups/{alert_id}/comments": {
            "get": {
                "tags": ["alerts"],
                "summary": "List alert group comments",
                "description": (
                    "Returns non-deleted human comments attached to an alert group."
                ),
                "operationId": "listAlertGroupComments",
                "security": bearer_security(),
                "parameters": [
                    path_param("alert_id", "Alert group id."),
                ],
                "responses": {
                    "200": response(
                        "Alert group comments.",
                        {
                            "type": "array",
                            "items": alert_comment_schema(),
                        },
                    ),
                    "401": response("Authentication required."),
                    "403": response("Access denied."),
                    "404": response("Alert group not found."),
                },
            },
            "post": {
                "tags": ["alerts"],
                "summary": "Create alert group comment",
                "description": (
                    "Creates a human comment attached to an alert group and records "
                    "a comment event in the alert timeline."
                ),
                "operationId": "createAlertGroupComment",
                "security": bearer_security(),
                "parameters": [
                    path_param("alert_id", "Alert group id."),
                ],
                "requestBody": json_body(
                    "Comment payload.",
                    alert_comment_create_request_schema(),
                ),
                "responses": {
                    "201": response(
                        "Created alert group comment.",
                        alert_comment_schema(),
                    ),
                    "400": response("Invalid comment payload."),
                    "401": response("Authentication required."),
                    "403": response("Access denied."),
                    "404": response("Alert group not found."),
                },
            },
        },
        "/api/alert-groups/{alert_id}/comments/{comment_id}": {
            "put": {
                "tags": ["alerts"],
                "summary": "Update alert group comment",
                "description": (
                    "Updates an existing non-deleted comment attached to an alert group "
                    "and records a comment update event in the alert timeline."
                ),
                "operationId": "updateAlertGroupComment",
                "security": bearer_security(),
                "parameters": [
                    path_param("alert_id", "Alert group id."),
                    path_param("comment_id", "Comment id."),
                ],
                "requestBody": json_body(
                    "Updated comment payload.",
                    alert_comment_update_request_schema(),
                ),
                "responses": {
                    "200": response(
                        "Updated alert group comment.",
                        alert_comment_schema(),
                    ),
                    "400": response("Invalid comment payload."),
                    "401": response("Authentication required."),
                    "403": response("Access denied."),
                    "404": response("Alert group or comment not found."),
                },
            },
            "delete": {
                "tags": ["alerts"],
                "summary": "Delete alert group comment",
                "description": (
                    "Soft-deletes a comment attached to an alert group and records "
                    "a comment deletion event in the alert timeline."
                ),
                "operationId": "deleteAlertGroupComment",
                "security": bearer_security(),
                "parameters": [
                    path_param("alert_id", "Alert group id."),
                    path_param("comment_id", "Comment id."),
                ],
                "responses": {
                    "200": response(
                        "Deleted alert group comment.",
                        delete_alert_comment_response_schema(),
                    ),
                    "401": response("Authentication required."),
                    "403": response("Access denied."),
                    "404": response("Alert group or comment not found."),
                },
            },
        },
        "/api/alert-groups/priorities": {
            "get": {
                "tags": ["alerts"],
                "summary": "List AlertGroup priority definitions",
                "security": bearer_security(),
                "responses": {"200": response("Priority definitions.", {"type": "array", "items": {"type": "object"}})},
            }
        },
        "/api/alert-groups/{alert_id}/classification": classification_operations(),
        "/api/alert-groups/{alert_id}/assignee": {
            "put": {
                "tags": ["alerts"],
                "summary": "Assign, reassign or unassign technical AlertGroup responsibility",
                "description": "Changes only AlertGroup.assignee. It does not acknowledge the group or reset escalation state.",
                "security": bearer_security(),
                "parameters": [path_param("alert_id", "AlertGroup id.")],
                "requestBody": json_body("Technical assignee.", {
                    "type": "object",
                    "properties": {"assignee_id": {"type": "integer", "minimum": 1, "nullable": True}},
                }),
                "responses": {
                    "200": response("AlertGroup assignment updated.", alert_group_schema()),
                    "400": response("Invalid assignee."),
                    "403": response("Access denied."),
                    "404": response("AlertGroup not found."),
                },
            }
        },
        "/api/alert-groups/{alert_id}/assignee/me": {
            "put": {
                "tags": ["alerts"],
                "summary": "Assign AlertGroup to current user",
                "description": "Changes only the technical assignee and leaves ACK/escalation state untouched.",
                "security": bearer_security(),
                "parameters": [path_param("alert_id", "AlertGroup id.")],
                "responses": {"200": response("AlertGroup assigned.", alert_group_schema())},
            }
        },
        "/api/alert-groups/{alert_id}/incident": {
            "get": {
                "tags": ["alerts"],
                "summary": "Get the active Incident linked to an AlertGroup",
                "description": (
                    "Returns the active operational link when both objects are readable, otherwise null for a "
                    "readable AlertGroup without a visible link. API tokens require alerts:read and incidents:read."
                ),
                "security": bearer_security(),
                "parameters": [path_param("alert_id", "AlertGroup id.")],
                "responses": {
                    "200": response("Active Incident link or null.", alert_group_incident_link_schema()),
                    "403": response("Access denied."),
                    "404": response("AlertGroup not found."),
                },
            }
        },
        **incident_draft_operations(),
        "/api/alert-groups/{alert_id}/create-incident": {
            "post": {
                "tags": ["alerts"],
                "summary": "Create first-class Incident from AlertGroup",
                "description": (
                    "Creates an operational Incident and a primary link, preserving the AlertGroup technical "
                    "lifecycle. API tokens require alerts:write and incidents:write."
                ),
                "security": bearer_security(),
                "parameters": [path_param("alert_id", "AlertGroup id.")],
                "requestBody": incident_overrides(),
                "responses": {
                    "201": response("Incident created.", {"type": "object"}),
                    "400": response("Validation error."),
                    "403": response("Access denied."),
                    "409": response("AlertGroup is already linked to another open Incident."),
                },
            }
        },

    }

from app.api.openapi.common import ERROR_SCHEMA, response, path_param, json_body
from app.api.schemas.integrations import YandexMoniumWebhookSchema


def header_param(name, description, schema=None, required=False):
    """Build a header parameter."""
    return {
        "name": name,
        "in": "header",
        "required": required,
        "description": description,
        "schema": schema or {"type": "string"},
    }


ALERT_PROCESSING_RESULT_SCHEMA = {
    "type": "object",
    "description": "Result of processing one normalized incoming alert.",
    "properties": {
        "created": {
            "type": "boolean",
            "description": "True when a new alert group was created.",
            "example": True,
        },
        "id": {
            "type": "integer",
            "nullable": True,
            "description": "Alert group id. Kept for backward compatibility.",
            "example": 123,
        },
        "group_id": {
            "type": "integer",
            "nullable": True,
            "description": "Alert group id when an alert group exists.",
            "example": 123,
        },
        "alert_id": {
            "type": "integer",
            "nullable": True,
            "description": "Child alert id when an alert exists.",
            "example": 456,
        },
        "status": {
            "type": "string",
            "nullable": True,
            "description": "Resulting alert group or alert status.",
            "example": "firing",
        },
        "outcome": {
            "type": "string",
            "description": "Alert processing outcome.",
            "enum": [
                "created",
                "updated",
                "resolved",
                "routing_failed",
                "suppressed",
                "orphan_resolved_ignored",
                "failed",
            ],
            "example": "created",
        },
        "processing_status": {
            "type": "string",
            "description": "High-level processing status.",
            "enum": [
                "completed",
                "stopped",
                "failed",
            ],
            "example": "completed",
        },
        "reason": {
            "type": "string",
            "nullable": True,
            "description": "Reason for stopped or failed processing.",
            "example": "Alert did not match any active route.",
        },
        "trace_id": {
            "type": "string",
            "nullable": True,
            "description": (
                "Explain trace id. Use GET /api/alert-groups/explain/{trace_id} "
                "to inspect routing and processing steps."
            ),
            "example": "4fd2a8c9-8c2f-44e8-96fd-77b7f03e72f2",
        },
        "routing_error": {
            "type": "string",
            "nullable": True,
            "description": "Routing error alias for routing_failed responses.",
            "example": "Alert did not match any active route.",
        },
        "team_id": {
            "type": "integer",
            "nullable": True,
            "description": "Matched team id.",
        },
        "team_slug": {
            "type": "string",
            "nullable": True,
            "description": "Matched team slug.",
        },
        "route_id": {
            "type": "integer",
            "nullable": True,
            "description": "Matched route id.",
        },
        "rotation_id": {
            "type": "integer",
            "nullable": True,
            "description": "Resolved rotation id.",
        },
        "assignee": {
            "type": "string",
            "nullable": True,
            "description": "Assigned username, when available.",
        },
    },
    "additionalProperties": True,
}


ALERT_PROCESSING_RESULT_LIST_SCHEMA = {
    "type": "array",
    "items": ALERT_PROCESSING_RESULT_SCHEMA,
}


def incoming_alert_responses(success_description="Alerts accepted."):
    """Build standard incoming alert processing responses."""
    return {
        "200": response(
            success_description,
            ALERT_PROCESSING_RESULT_LIST_SCHEMA,
        ),
        "202": response(
            "Alerts processed, but no alert group was created.",
            ALERT_PROCESSING_RESULT_LIST_SCHEMA,
        ),
        "207": response(
            "Batch contains both accepted and failed alerts.",
            ALERT_PROCESSING_RESULT_LIST_SCHEMA,
        ),
        "400": response(
            "Invalid payload or all alerts failed routing.",
        ),
        "401": response("Route intake token or API token is required."),
    }


AZURE_MONITOR_WEBHOOK_BODY_SCHEMA = {
    "type": "object",
    "required": ["schemaId", "data"],
    "additionalProperties": True,
    "description": "Azure Monitor Common Alert Schema webhook payload.",
    "properties": {
        "schemaId": {
            "type": "string",
            "enum": ["azureMonitorCommonAlertSchema"],
        },
        "data": {
            "type": "object",
            "required": ["essentials"],
            "additionalProperties": True,
            "properties": {
                "essentials": {
                    "type": "object",
                    "required": ["monitorCondition"],
                    "additionalProperties": True,
                    "properties": {
                        "alertId": {"type": "string", "nullable": True},
                        "alertRule": {"type": "string", "nullable": True},
                        "alertRuleId": {"type": "string", "nullable": True},
                        "severity": {
                            "type": "string",
                            "enum": ["Sev0", "Sev1", "Sev2", "Sev3", "Sev4"],
                        },
                        "signalType": {"type": "string", "nullable": True},
                        "monitorCondition": {
                            "type": "string",
                            "enum": ["Fired", "Resolved"],
                        },
                        "monitoringService": {"type": "string", "nullable": True},
                        "alertTargetIDs": {
                            "type": "array",
                            "items": {"type": "string"},
                        },
                        "configurationItems": {
                            "type": "array",
                            "items": {"type": "string"},
                        },
                        "originAlertId": {"type": "string", "nullable": True},
                        "description": {"type": "string", "nullable": True},
                        "targetResourceGroup": {"type": "string", "nullable": True},
                        "targetResourceType": {"type": "string", "nullable": True},
                        "investigationLink": {"type": "string", "nullable": True},
                    },
                },
                "alertContext": {
                    "type": "object",
                    "additionalProperties": True,
                },
                "customProperties": {
                    "type": "object",
                    "additionalProperties": True,
                    "description": (
                        "Custom Azure alert properties copied to matcher-friendly labels."
                    ),
                },
            },
        },
    },
    "example": {
        "schemaId": "azureMonitorCommonAlertSchema",
        "data": {
            "essentials": {
                "alertId": (
                    "/subscriptions/example/providers/"
                    "Microsoft.AlertsManagement/alerts/example-1"
                ),
                "alertRule": "Checkout API latency",
                "severity": "Sev1",
                "signalType": "Metric",
                "monitorCondition": "Fired",
                "monitoringService": "Platform",
                "configurationItems": ["checkout-api"],
                "description": "p95 latency exceeded 2 seconds",
            },
            "customProperties": {
                "team": "sre",
                "service": "checkout",
                "environment": "production",
            },
        },
    },
}


SENTRY_WEBHOOK_BODY_SCHEMA = {
    "type": "object",
    "description": (
        "Sentry Internal Integration webhook payload. "
        "The payload structure depends on Sentry-Hook-Resource and action. "
        "IncidentRelay accepts event_alert, metric_alert and issue lifecycle events."
    ),
    "additionalProperties": True,
    "properties": {
        "action": {
            "type": "string",
            "description": "Sentry webhook action.",
            "example": "triggered",
        },
        "actor": {
            "type": "object",
            "nullable": True,
            "additionalProperties": True,
            "description": "Sentry actor that caused the event, when present.",
        },
        "installation": {
            "type": "object",
            "nullable": True,
            "additionalProperties": True,
            "description": "Sentry integration installation object, when present.",
        },
        "data": {
            "type": "object",
            "additionalProperties": True,
            "description": (
                "Sentry event data. For issue alert rules this usually contains "
                "event_alert, issue, event, project and organization. For metric "
                "alerts it contains metric_alert. For issue lifecycle events it "
                "contains issue."
            ),
            "properties": {
                "event_alert": {
                    "type": "object",
                    "nullable": True,
                    "additionalProperties": True,
                    "description": "Sentry issue alert rule object.",
                },
                "metric_alert": {
                    "type": "object",
                    "nullable": True,
                    "additionalProperties": True,
                    "description": "Sentry metric alert object.",
                },
                "issue": {
                    "type": "object",
                    "nullable": True,
                    "additionalProperties": True,
                    "description": "Sentry issue/group object.",
                },
                "event": {
                    "type": "object",
                    "nullable": True,
                    "additionalProperties": True,
                    "description": "Sentry event object.",
                },
                "project": {
                    "type": "object",
                    "nullable": True,
                    "additionalProperties": True,
                    "description": "Sentry project object.",
                },
                "organization": {
                    "type": "object",
                    "nullable": True,
                    "additionalProperties": True,
                    "description": "Sentry organization object.",
                },
            },
        },
    },
    "example": {
        "action": "triggered",
        "data": {
            "event_alert": {"id": "event-rule-1", "name": "New issue alert"},
            "issue": {
                "id": "12345",
                "shortId": "BACKEND-1",
                "title": "ZeroDivisionError",
                "level": "error",
                "permalink": "https://sentry.example.com/issues/12345/",
            },
            "event": {
                "event_id": "event-abc",
                "environment": "production",
                "message": "division by zero",
            },
            "project": {"id": 42, "slug": "backend-api", "name": "Backend API"},
            "organization": {"slug": "acme", "name": "Acme"},
        },
    },
}


SENTRY_WEBHOOK_RESPONSE_SCHEMA = ALERT_PROCESSING_RESULT_LIST_SCHEMA

SENTRY_WEBHOOK_PATH_ITEM = {
    "post": {
        "tags": ["integrations"],
        "summary": "Receive Sentry webhook",
        "description": (
            "Receives signed webhooks from a Sentry Internal Integration. "
            "The route id in the URL selects an IncidentRelay route with source=sentry. "
            "The request is authenticated by Sentry-Hook-Signature using the "
            "Sentry Client Secret stored in route integration_config. "
            "This endpoint does not use IncidentRelay bearer intake tokens."
        ),
        "operationId": "receiveSentryWebhook",
        "parameters": [
            path_param("route_id", "Sentry IncidentRelay route id."),
            header_param(
                "Sentry-Hook-Signature",
                "HMAC-SHA256 signature generated by Sentry using the Internal Integration Client Secret.",
                {"type": "string", "minLength": 1},
                required=True,
            ),
            header_param(
                "Sentry-Hook-Resource",
                "Sentry resource name. IncidentRelay uses this to normalize event_alert, metric_alert and issue events.",
                {
                    "type": "string",
                    "enum": ["event_alert", "metric_alert", "issue"],
                },
                required=False,
            ),
        ],
        "requestBody": json_body(
            "Sentry Internal Integration webhook payload.",
            SENTRY_WEBHOOK_BODY_SCHEMA,
        ),
        "responses": {
            "200": response("Sentry webhook accepted.", SENTRY_WEBHOOK_RESPONSE_SCHEMA),
            "400": response("Invalid payload or route source mismatch."),
            "403": response("Missing or invalid Sentry-Hook-Signature, disabled route, or inactive team/group."),
            "404": response("Sentry route was not found."),
            "409": response("Sentry webhook secret is not configured for this route."),
        },
    }
}

VOICE_CALLBACK_BODY_SCHEMA = {
    "type": "object",
    "description": (
        "Provider-specific voice callback payload. "
        "IncidentRelay passes this payload to the selected voice provider module. "
        "The provider normalizes it into status, DTMF or error events."
    ),
    "additionalProperties": True,
    "properties": {
        "call_id": {
            "type": "string",
            "description": "External provider call id.",
            "example": "abc-123",
        },
        "event": {
            "type": "string",
            "description": "Provider event name.",
            "example": "dtmf",
        },
        "event_type": {
            "type": "string",
            "description": "Normalized or provider-specific event type.",
            "enum": ["status", "dtmf", "error"],
            "example": "dtmf",
        },
        "status": {
            "type": "string",
            "description": "Provider call status.",
            "example": "answered",
        },
        "digit": {
            "type": "string",
            "description": "DTMF digit pressed by the call recipient.",
            "example": "1",
        },
        "action": {
            "type": "string",
            "description": (
                "Optional normalized action. "
                "If omitted, IncidentRelay maps digit through channel config dtmf_actions."
            ),
            "enum": ["acknowledge", "resolve"],
            "example": "acknowledge",
        },
        "alert_id": {
            "type": "integer",
            "nullable": True,
            "description": "Optional alert id returned by the provider.",
            "example": 123,
        },
        "message": {
            "type": "string",
            "nullable": True,
            "description": "Optional provider event message.",
            "example": "User pressed 1",
        },
    },
    "example": {
        "call_id": "abc-123",
        "event_type": "dtmf",
        "status": "answered",
        "digit": "1",
    },
}


VOICE_CALLBACK_RESPONSE_SCHEMA = {
    "type": "object",
    "properties": {
        "status": {
            "type": "string",
            "example": "processed",
        },
        "events": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "call_id": {
                        "type": "string",
                        "example": "abc-123",
                    },
                    "event_type": {
                        "type": "string",
                        "example": "dtmf",
                    },
                    "status": {
                        "type": "string",
                        "nullable": True,
                        "example": "answered",
                    },
                    "digit": {
                        "type": "string",
                        "nullable": True,
                        "example": "1",
                    },
                    "action": {
                        "type": "string",
                        "nullable": True,
                        "example": "acknowledge",
                    },
                    "alert_id": {
                        "type": "integer",
                        "nullable": True,
                        "example": 123,
                    },
                },
            },
        },
    },
}

SLACK_ACTION_FORM_SCHEMA = {
    "type": "object",
    "required": ["payload"],
    "properties": {
        "payload": {
            "type": "string",
            "description": (
                "JSON-encoded Slack Block Kit interaction payload. "
                "Slack sends this field using "
                "application/x-www-form-urlencoded."
            ),
            "example": (
                '{"type":"block_actions",'
                '"user":{"id":"U0123456789"},'
                '"channel":{"id":"C0123456789"},'
                '"actions":[{'
                '"action_id":"incidentrelay_acknowledge",'
                '"value":"{\\"action\\":\\"acknowledge\\",'
                '\\"alert_id\\":123,'
                '\\"channel_id\\":12}"'
                "}]}",
            ),
        },
    },
    "additionalProperties": True,
}


SLACK_ACTION_RESPONSE_SCHEMA = {
    "type": "object",
    "required": [
        "ok",
        "action",
        "alert_id",
        "user_id",
    ],
    "properties": {
        "ok": {
            "type": "boolean",
            "description": "Whether the Slack action was processed.",
            "example": True,
        },
        "action": {
            "type": "string",
            "enum": [
                "acknowledge",
                "resolve",
                "shelve",
                "unshelve",
            ],
            "description": "Alert action performed by IncidentRelay.",
            "example": "acknowledge",
        },
        "alert_id": {
            "type": "integer",
            "description": "IncidentRelay alert group ID.",
            "example": 123,
        },
        "user_id": {
            "type": "integer",
            "description": (
                "IncidentRelay user matched by Slack user ID and authorized "
                "as a responder for the alert team."
            ),
            "example": 7,
        },
    },
    "additionalProperties": False,
}


SLACK_ACTION_ERROR_SCHEMA = {
    "type": "object",
    "required": [
        "error",
        "message",
    ],
    "properties": {
        "error": {
            "type": "string",
            "enum": [
                "invalid_payload",
                "invalid_action",
                "invalid_signature",
                "stale_request",
                "action_rejected",
                "alert_not_found",
            ],
            "description": "Machine-readable Slack action error.",
            "example": "invalid_signature",
        },
        "message": {
            "type": "string",
            "description": "Human-readable error description.",
            "example": "Slack request signature is invalid.",
        },
    },
    "additionalProperties": False,
}

librenms_body = {
    "type": "object",
    "description": (
        "LibreNMS API transport payload. Configure LibreNMS to send JSON "
        "using alert template variables such as id, uid, state, severity, "
        "title, msg, hostname and device_id."
    ),
    "additionalProperties": True,
    "properties": {
        "id": {
            "type": "string",
            "nullable": True,
            "description": "LibreNMS alert id.",
            "example": "12345",
        },
        "uid": {
            "type": "string",
            "nullable": True,
            "description": "LibreNMS unique alert uid. Prefer this as stable external id.",
            "example": "lnms-alert-12345",
        },
        "alert_id": {
            "type": "string",
            "nullable": True,
            "description": "Alternative alert id field.",
            "example": "12345",
        },
        "alert_uid": {
            "type": "string",
            "nullable": True,
            "description": "Alternative alert uid field.",
            "example": "lnms-alert-12345",
        },
        "external_id": {
            "type": "string",
            "nullable": True,
            "description": (
                "Stable LibreNMS alert identifier used by IncidentRelay for "
                "deduplication. Must be the same for firing and recovery events."
            ),
            "example": "12345",
        },
        "state": {
            "oneOf": [
                {"type": "string"},
                {"type": "integer"},
            ],
            "nullable": True,
            "description": (
                "LibreNMS alert state. 0/ok/clear/recovered/resolved are "
                "normalized as resolved, other values are normalized as firing."
            ),
            "example": "1",
        },
        "status": {
            "type": "string",
            "nullable": True,
            "description": "Alternative status/state field.",
            "example": "firing",
        },
        "severity": {
            "type": "string",
            "nullable": True,
            "description": "LibreNMS severity.",
            "example": "critical",
        },
        "title": {
            "type": "string",
            "nullable": True,
            "description": "Alert title.",
            "example": "Device down",
        },
        "subject": {
            "type": "string",
            "nullable": True,
            "description": "Alternative alert title.",
            "example": "Device down",
        },
        "name": {
            "type": "string",
            "nullable": True,
            "description": "LibreNMS alert rule name.",
            "example": "Device down",
        },
        "rule": {
            "type": "string",
            "nullable": True,
            "description": "Alternative alert rule name.",
            "example": "Device down",
        },
        "message": {
            "type": "string",
            "nullable": True,
            "description": "Alert message.",
            "example": "Device router1 is unreachable",
        },
        "msg": {
            "type": "string",
            "nullable": True,
            "description": "LibreNMS alert message variable.",
            "example": "Device router1 is unreachable",
        },
        "description": {
            "type": "string",
            "nullable": True,
            "description": "Alternative alert description.",
            "example": "Device router1 is unreachable",
        },
        "alert_notes": {
            "type": "string",
            "nullable": True,
            "description": "LibreNMS alert notes.",
            "example": "Check uplink and power.",
        },
        "hostname": {
            "type": "string",
            "nullable": True,
            "description": "Device hostname.",
            "example": "router1",
        },
        "display": {
            "type": "string",
            "nullable": True,
            "description": "Device display name.",
            "example": "router1",
        },
        "sysName": {
            "type": "string",
            "nullable": True,
            "description": "Device sysName.",
            "example": "router1.example.com",
        },
        "device_id": {
            "oneOf": [
                {"type": "string"},
                {"type": "integer"},
            ],
            "nullable": True,
            "description": "LibreNMS device id.",
            "example": "77",
        },
        "ip": {
            "type": "string",
            "nullable": True,
            "description": "Device IP address.",
            "example": "10.0.0.1",
        },
        "os": {
            "type": "string",
            "nullable": True,
            "description": "Device OS.",
            "example": "linux",
        },
        "type": {
            "type": "string",
            "nullable": True,
            "description": "Device type.",
            "example": "network",
        },
        "hardware": {
            "type": "string",
            "nullable": True,
            "description": "Device hardware.",
            "example": "Cisco IOS",
        },
        "version": {
            "type": "string",
            "nullable": True,
            "description": "Device OS or hardware version.",
            "example": "17.9",
        },
        "location": {
            "type": "string",
            "nullable": True,
            "description": "Device location.",
            "example": "DC1",
        },
        "timestamp": {
            "type": "string",
            "nullable": True,
            "description": "LibreNMS alert timestamp.",
            "example": "2026-06-17 10:00:00",
        },
        "elapsed": {
            "type": "string",
            "nullable": True,
            "description": "Alert elapsed time.",
            "example": "5m",
        },
        "proc": {
            "type": "string",
            "nullable": True,
            "description": "LibreNMS procedure or source link when available.",
        },
        "team": {
            "type": "string",
            "nullable": True,
            "description": "Optional IncidentRelay team slug override.",
            "example": "sre",
        },
        "fingerprint": {
            "type": "string",
            "nullable": True,
            "description": "Optional explicit IncidentRelay dedup key.",
            "example": "librenms-router1-device-down",
        },
        "event_link": {
            "type": "string",
            "nullable": True,
            "description": "External alert URL.",
            "example": "https://librenms.example.com/alerts",
        },
        "event_url": {
            "type": "string",
            "nullable": True,
            "description": "Alternative external alert URL.",
        },
        "alert_url": {
            "type": "string",
            "nullable": True,
            "description": "Alternative external alert URL.",
        },
        "source_url": {
            "type": "string",
            "nullable": True,
            "description": "Alternative external source URL.",
        },
        "device_url": {
            "type": "string",
            "nullable": True,
            "description": "LibreNMS device URL.",
        },
        "librenms_url": {
            "type": "string",
            "nullable": True,
            "description": (
                "LibreNMS base URL. IncidentRelay can build a device link "
                "from this plus hostname/device_id."
            ),
            "example": "https://librenms.example.com",
        },
        "labels": {
            "type": "object",
            "additionalProperties": True,
            "description": "Additional labels copied to the normalized alert.",
            "example": {
                "environment": "prod",
                "service": "network",
            },
        },
        "faults": {
            "description": "LibreNMS faults payload, if included by the transport.",
            "nullable": True,
        },
        "contacts": {
            "description": "LibreNMS contacts payload, if included by the transport.",
            "nullable": True,
        },
        "applications": {
            "description": "LibreNMS applications payload, if included by the transport.",
            "nullable": True,
        },
    },
    "example": {
        "id": "12345",
        "uid": "lnms-alert-12345",
        "state": "1",
        "severity": "critical",
        "title": "Device down",
        "message": "Device router1 is unreachable",
        "hostname": "router1",
        "device_id": "77",
        "ip": "10.0.0.1",
        "rule": "Device down",
        "timestamp": "2026-06-17 10:00:00",
        "team": "sre",
        "librenms_url": "https://librenms.example.com",
    },
}


def tags():
    """Return OpenAPI tags."""
    return [
        {
            "name": "integrations",
            "description": (
                "Incoming alert endpoints for Alertmanager, vmalert, Grafana, RMON, "
                "Amazon SNS and CloudWatch, Zabbix, LibreNMS, Uptime Kuma, "
                "generic webhooks and Sentry. Alertmanager, Grafana, RMON, "
                "Zabbix, LibreNMS, Uptime Kuma and generic webhooks use route "
                "intake tokens. Sentry uses a "
                "route-specific webhook signature. Amazon SNS requests are "
                "verified using the SNS signature and the exact Topic ARN "
                "configured for the route."
            ),
        },
    ]


OPENSEARCH_WEBHOOK_BODY_SCHEMA = {
    "type": "object",
    "additionalProperties": True,
    "description": (
        "OpenSearch Alerting custom webhook action JSON. "
        "For bucket monitors include a stable bucket_key, and send one payload "
        "per bucket. monitor_id and trigger_id are required logically, "
        "but may come from nested monitor.id/trigger.id or ctx; title, "
        "severity, alert ID and status do not affect dedup."
    ),
    "properties": {
        "monitor_id": {"type": "string", "description": "Stable monitor id."},
        "trigger_id": {"type": "string", "description": "Stable trigger id."},
        "bucket_key": {"type": "string", "description": "Stable bucket key for bucket-level monitors."},
        "bucket_keys": {"type": "array", "items": {"type": "string"}},
        "alert_id": {"type": "string", "description": "OpenSearch alert record id for tracing only."},
        "monitor_name": {"type": "string"},
        "trigger_name": {"type": "string"},
        "title": {"type": "string"},
        "message": {"type": "string"},
        "severity": {"type": "string", "description": "OpenSearch trigger severity 1-5 or a severity name."},
        "status": {
            "type": "string",
            "description": (
                "ACTIVE (firing) or COMPLETED/recovered/resolved (resolved). "
                "Recovery is processed only when the sender explicitly posts a recovery payload."
            ),
        },
        "labels": {"type": "object", "additionalProperties": True},
        "monitor_url": {"type": "string", "format": "uri"},
        "team": {"type": "string"},
    },
    "example": {
        "monitor_id": "monitor-123",
        "trigger_id": "trigger-456",
        "monitor_name": "Production error rate",
        "trigger_name": "Errors exceed threshold",
        "status": "ACTIVE",
        "severity": "2",
        "message": "Error rate exceeded 5%",
        "labels": {"service": "api", "environment": "prod"},
    },
}

KIBANA_WEBHOOK_BODY_SCHEMA = {
    "type": "object",
    "additionalProperties": True,
    "description": (
        "Kibana Alerting per-alert Webhook connector body. Use a separate "
        "recovery action with the same rule_id, alert_id and space_id. "
        "rule_id/alert_id (or nested rule.id/alert.id) are required logically; "
        "alert summaries without individual IDs are not accepted."
    ),
    "properties": {
        "rule_id": {"type": "string", "description": "Stable Kibana rule ID."},
        "alert_id": {"type": "string", "description": "Stable alert instance ID (alert.id)."},
        "space_id": {"type": "string", "description": "Kibana space; defaults to default."},
        "rule_name": {"type": "string"},
        "title": {"type": "string"},
        "message": {"type": "string"},
        "status": {
            "type": "string",
            "description": "active/firing or recovered/resolved; can be an alert action group.",
        },
        "action_group": {"type": "string"},
        "flapping": {"oneOf": [{"type": "boolean"}, {"type": "string"}]},
        "severity": {"type": "string"},
        "labels": {"type": "object", "additionalProperties": True},
        "rule_url": {"type": "string", "format": "uri"},
        "team": {"type": "string"},
    },
    "example": {
        "rule_id": "rule-123",
        "alert_id": "instance-api-1",
        "space_id": "default",
        "rule_name": "API error rate",
        "message": "Error rate exceeded 5%",
        "status": "active",
        "rule_url": "https://kibana.example.com/app/management/insightsAndAlerting/triggersActions/rule/rule-123",
    },
}


def paths():
    """
    Return OpenAPI paths for integration endpoints.
    """

    alertmanager_alert_schema = {
        "type": "object",
        "required": ["labels"],
        "additionalProperties": True,
        "properties": {
            "status": {
                "type": "string",
                "enum": ["firing", "resolved"],
                "default": "firing",
                "description": "Alert status from Alertmanager.",
            },
            "labels": {
                "type": "object",
                "additionalProperties": {"type": "string"},
                "description": "Alert labels.",
                "example": {
                    "alertname": "TargetMissingOrDown",
                    "instance": "10.101.164.165:9290",
                    "severity": "critical",
                    "team": "infra",
                },
            },
            "annotations": {
                "type": "object",
                "additionalProperties": {"type": "string"},
                "description": "Alert annotations.",
                "example": {
                    "summary": "Target missing or down",
                    "description": "Target 10.101.164.165:9290 is not available",
                },
            },
            "startsAt": {
                "type": "string",
                "format": "date-time",
                "nullable": True,
                "description": "Alert start time.",
            },
            "endsAt": {
                "type": "string",
                "format": "date-time",
                "nullable": True,
                "description": "Alert end time.",
            },
            "generatorURL": {
                "type": "string",
                "nullable": True,
                "description": "URL to the source that generated the alert.",
            },
            "fingerprint": {
                "type": "string",
                "nullable": True,
                "description": "Alertmanager alert fingerprint. Used for deduplication when available.",
                "example": "target-missing-10.101.164.165",
            },
            "silenceURL": {
                "type": "string",
                "nullable": True,
                "description": "Alertmanager silence URL.",
                "example": "https://alertmanager.example.com/#/silences/new",
            },
            "dashboardURL": {
                "type": "string",
                "nullable": True,
                "description": "Dashboard URL related to this alert.",
                "example": "https://grafana.example.com/d/node",
            },
            "panelURL": {
                "type": "string",
                "nullable": True,
                "description": "Panel URL related to this alert.",
                "example": "https://grafana.example.com/d/node?viewPanel=12",
            },
        },
    }

    alertmanager_body = {
        "type": "object",
        "required": ["alerts"],
        "additionalProperties": True,
        "properties": {
            "receiver": {
                "type": "string",
                "nullable": True,
                "description": "Alertmanager receiver name.",
                "example": "incidentrelay-infra",
            },
            "status": {
                "type": "string",
                "enum": ["firing", "resolved"],
                "default": "firing",
                "description": "Overall payload status.",
            },
            "alerts": {
                "type": "array",
                "description": "Alerts included in the Alertmanager notification.",
                "items": alertmanager_alert_schema,
            },
            "groupLabels": {
                "type": "object",
                "additionalProperties": {"type": "string"},
                "description": "Alertmanager groupLabels field.",
                "example": {
                    "alertname": "TargetMissingOrDown",
                    "instance": "10.101.164.165:9290",
                },
            },
            "commonLabels": {
                "type": "object",
                "additionalProperties": {"type": "string"},
                "description": "Alertmanager commonLabels field.",
                "example": {
                    "alertname": "TargetMissingOrDown",
                    "severity": "critical",
                    "team": "infra",
                },
            },
            "commonAnnotations": {
                "type": "object",
                "additionalProperties": {"type": "string"},
                "description": "Alertmanager commonAnnotations field.",
                "example": {
                    "summary": "Target missing or down",
                    "event_link": "https://grafana.example.com/d/node?viewPanel=12",
                    "runbook_url": "https://wiki.example.com/runbooks/disk-full",
                },
            },
            "externalURL": {
                "type": "string",
                "nullable": True,
                "description": "Alertmanager external URL.",
                "example": "https://alertmanager.example.com",
            },
            "version": {
                "type": "string",
                "nullable": True,
                "description": "Alertmanager webhook payload version.",
                "example": "4",
            },
            "groupKey": {
                "type": "string",
                "nullable": True,
                "description": "Alertmanager group key.",
                "example": '{}/{severity="critical"}:{alertname="TargetMissingOrDown"}',
            },
            "truncatedAlerts": {
                "type": "integer",
                "nullable": True,
                "description": "Number of truncated alerts.",
                "example": 0,
            },
        },
        "example": {
            "receiver": "incidentrelay-infra",
            "status": "firing",
            "alerts": [
                {
                    "status": "firing",
                    "labels": {
                        "alertname": "TargetMissingOrDown",
                        "instance": "10.101.164.165:9290",
                        "severity": "critical",
                        "team": "infra",
                    },
                    "annotations": {
                        "summary": "Target missing or down",
                        "description": "Target 10.101.164.165:9290 is not available",
                    },
                    "startsAt": "2026-04-28T15:35:00Z",
                    "endsAt": "0001-01-01T00:00:00Z",
                    "generatorURL": "https://prometheus.example.com/graph?g0.expr=up",
                    "fingerprint": "target-missing-10.101.164.165",
                }
            ],
            "groupLabels": {
                "alertname": "TargetMissingOrDown",
                "instance": "10.101.164.165:9290",
            },
            "commonLabels": {
                "severity": "critical",
                "team": "infra",
            },
            "commonAnnotations": {
                "summary": "Target missing or down",
            },
            "externalURL": "https://alertmanager.example.com",
            "version": "4",
            "groupKey": '{}/{severity="critical"}:{alertname="TargetMissingOrDown"}',
            "truncatedAlerts": 0,
        },
    }

    grafana_alert_schema = {
        "type": "object",
        "additionalProperties": True,
        "properties": {
            "status": {
                "type": "string",
                "description": (
                    "Grafana alert instance status. Resolved-like values are "
                    "normalized to resolved; other values are treated as firing."
                ),
                "example": "firing",
            },
            "labels": {
                "type": "object",
                "additionalProperties": True,
                "description": "Labels attached to this Grafana alert instance.",
                "example": {
                    "alertname": "DiskFull",
                    "severity": "critical",
                    "instance": "host1",
                    "grafana_folder": "Infrastructure",
                    "__alert_rule_uid__": "disk-full-rule",
                },
            },
            "annotations": {
                "type": "object",
                "additionalProperties": True,
                "description": (
                    "Annotations attached to this Grafana alert instance."
                ),
                "example": {
                    "summary": "Disk is full",
                    "description": "/var is 95% full",
                },
            },
            "startsAt": {
                "type": "string",
                "format": "date-time",
                "nullable": True,
                "description": "Time when the alert instance started firing.",
            },
            "endsAt": {
                "type": "string",
                "format": "date-time",
                "nullable": True,
                "description": "Time when the alert instance was resolved.",
            },
            "generatorURL": {
                "type": "string",
                "nullable": True,
                "description": "URL of the Grafana alert rule.",
            },
            "fingerprint": {
                "type": "string",
                "nullable": True,
                "description": (
                    "Stable Grafana alert instance fingerprint used for "
                    "deduplication. When omitted, IncidentRelay generates a "
                    "stable deduplication key."
                ),
                "example": "grafana-disk-full-host1",
            },
            "silenceURL": {
                "type": "string",
                "nullable": True,
                "description": "Grafana URL for creating a matching silence.",
            },
            "dashboardURL": {
                "type": "string",
                "nullable": True,
                "description": "Related Grafana dashboard URL.",
                "example": (
                    "https://grafana.example.com/d/system-overview"
                ),
            },
            "panelURL": {
                "type": "string",
                "nullable": True,
                "description": "Related Grafana panel URL.",
                "example": (
                    "https://grafana.example.com/d/system-overview"
                    "?viewPanel=12"
                ),
            },
            "values": {
                "type": "object",
                "additionalProperties": True,
                "description": "Evaluated Grafana expression values.",
                "example": {
                    "A": 95,
                },
            },
            "valueString": {
                "type": "string",
                "nullable": True,
                "description": (
                    "Human-readable Grafana expression values."
                ),
                "example": "[ var='A' value=95 ]",
            },
        },
    }

    grafana_body = {
        "type": "object",
        "required": ["alerts"],
        "additionalProperties": True,
        "properties": {
            "receiver": {
                "type": "string",
                "nullable": True,
                "description": "Grafana contact point receiver name.",
                "example": "incidentrelay",
            },
            "status": {
                "type": "string",
                "nullable": True,
                "description": (
                    "Overall Grafana notification status. The status of each "
                    "individual alert instance takes precedence."
                ),
                "example": "firing",
            },
            "orgId": {
                "oneOf": [
                    {"type": "integer"},
                    {"type": "string"},
                ],
                "nullable": True,
                "description": "Grafana organization id.",
                "example": 1,
            },
            "alerts": {
                "type": "array",
                "minItems": 1,
                "description": (
                    "Grafana alert instances included in the notification."
                ),
                "items": grafana_alert_schema,
            },
            "groupLabels": {
                "type": "object",
                "additionalProperties": True,
                "description": "Labels used by Grafana to group the notification.",
                "example": {
                    "alertname": "DiskFull",
                },
            },
            "commonLabels": {
                "type": "object",
                "additionalProperties": True,
                "description": "Labels common to all alert instances.",
                "example": {
                    "team": "sre",
                    "environment": "production",
                },
            },
            "commonAnnotations": {
                "type": "object",
                "additionalProperties": True,
                "description": "Annotations common to all alert instances.",
                "example": {
                    "runbook_url": (
                        "https://example.com/runbooks/disk"
                    ),
                },
            },
            "externalURL": {
                "type": "string",
                "nullable": True,
                "description": "Base URL of the Grafana instance.",
                "example": "https://grafana.example.com/",
            },
            "version": {
                "type": "string",
                "nullable": True,
                "description": "Grafana webhook payload version.",
            },
            "groupKey": {
                "type": "string",
                "nullable": True,
                "description": "Grafana notification group key.",
                "example": '{}:{alertname="DiskFull"}',
            },
            "truncatedAlerts": {
                "type": "integer",
                "minimum": 0,
                "nullable": True,
                "description": (
                    "Number of alert instances omitted from the payload."
                ),
                "example": 0,
            },
            "title": {
                "type": "string",
                "nullable": True,
                "description": "Rendered Grafana notification title.",
                "example": "[FIRING:1] DiskFull",
            },
            "state": {
                "type": "string",
                "nullable": True,
                "description": "Rendered Grafana notification state.",
                "example": "alerting",
            },
            "message": {
                "type": "string",
                "nullable": True,
                "description": "Rendered Grafana notification message.",
                "example": "Grafana notification",
            },
        },
        "example": {
            "receiver": "incidentrelay",
            "status": "firing",
            "orgId": 1,
            "groupKey": '{}:{alertname="DiskFull"}',
            "groupLabels": {
                "alertname": "DiskFull",
            },
            "commonLabels": {
                "team": "sre",
                "environment": "production",
            },
            "commonAnnotations": {
                "runbook_url": (
                    "https://example.com/runbooks/disk"
                ),
            },
            "externalURL": "https://grafana.example.com/",
            "title": "[FIRING:1] DiskFull",
            "state": "alerting",
            "message": "Grafana notification",
            "alerts": [
                {
                    "status": "firing",
                    "labels": {
                        "alertname": "DiskFull",
                        "severity": "critical",
                        "instance": "host1",
                        "grafana_folder": "Infrastructure",
                        "__alert_rule_uid__": "disk-full-rule",
                    },
                    "annotations": {
                        "summary": "Disk is full",
                        "description": "/var is 95% full",
                    },
                    "startsAt": "2026-06-21T10:00:00Z",
                    "endsAt": "0001-01-01T00:00:00Z",
                    "generatorURL": (
                        "https://grafana.example.com/alerting/"
                        "grafana/disk-full-rule/view"
                    ),
                    "fingerprint": "grafana-disk-full-host1",
                    "silenceURL": (
                        "https://grafana.example.com/alerting/silence/new"
                    ),
                    "dashboardURL": (
                        "https://grafana.example.com/d/system-overview"
                    ),
                    "panelURL": (
                        "https://grafana.example.com/d/system-overview"
                        "?viewPanel=12"
                    ),
                    "values": {
                        "A": 95,
                    },
                    "valueString": "[ var='A' value=95 ]",
                },
            ],
        },
    }

    datadog_body = {
        "type": "object",
        "minProperties": 1,
        "additionalProperties": True,
        "description": (
            "Custom JSON payload configured in the Datadog Webhooks "
            "integration. IncidentRelay accepts the documented lower-case "
            "keys and equivalent upper-case Datadog variable names."
        ),
        "properties": {
            "alert_title": {
                "type": "string",
                "description": "Rendered $ALERT_TITLE value.",
            },
            "text_only_msg": {
                "type": "string",
                "description": "Rendered $TEXT_ONLY_MSG value.",
            },
            "alert_id": {
                "oneOf": [{"type": "string"}, {"type": "integer"}],
                "description": "Rendered $ALERT_ID monitor id.",
            },
            "alert_cycle_key": {
                "type": "string",
                "description": (
                    "Rendered $ALERT_CYCLE_KEY. Preferred deduplication key "
                    "because it remains stable from trigger through recovery."
                ),
            },
            "aggreg_key": {
                "type": "string",
                "description": "Rendered $AGGREG_KEY fallback deduplication key.",
            },
            "alert_transition": {
                "type": "string",
                "description": "Rendered $ALERT_TRANSITION value.",
                "example": "Triggered",
            },
            "alert_type": {
                "type": "string",
                "description": "Rendered $ALERT_TYPE value.",
                "example": "error",
            },
            "alert_priority": {
                "type": "string",
                "description": "Rendered $ALERT_PRIORITY value.",
                "example": "P1",
            },
            "alert_scope": {
                "type": "string",
                "description": "Rendered $ALERT_SCOPE comma-separated tags.",
            },
            "event_type": {
                "type": "string",
                "description": "Rendered $EVENT_TYPE value.",
            },
            "hostname": {
                "type": "string",
                "description": "Rendered $HOSTNAME value.",
            },
            "link": {
                "type": "string",
                "format": "uri",
                "description": "Rendered $LINK value.",
            },
            "tags": {
                "oneOf": [
                    {"type": "string"},
                    {"type": "array", "items": {"type": "string"}},
                    {"type": "object", "additionalProperties": True},
                ],
                "description": "Rendered $TAGS value or a pre-parsed tag collection.",
            },
        },
        "example": {
            "alert_title": "[Triggered] API latency is high",
            "text_only_msg": "p95 latency exceeded 2 seconds",
            "alert_id": "1234",
            "alert_cycle_key": "cycle-1234-prod-api",
            "aggreg_key": "monitor-1234-prod-api",
            "alert_transition": "Triggered",
            "alert_type": "error",
            "alert_priority": "P1",
            "alert_scope": "env:prod,service:api",
            "event_type": "query_alert_monitor",
            "hostname": "api-01",
            "link": "https://app.datadoghq.com/monitors/1234",
            "tags": "env:prod,service:api,team:sre",
        },
    }

    new_relic_body = {
        "type": "object",
        "minProperties": 1,
        "additionalProperties": True,
        "description": (
            "JSON payload sent by a New Relic Alerts Workflow webhook. "
            "IncidentRelay supports the recommended flattened template and "
            "common native Workflow fields such as issueId, issueTitle, "
            "issuePageUrl, accumulations and entitiesData."
        ),
        "properties": {
            "issue_id": {
                "oneOf": [{"type": "string"}, {"type": "integer"}],
                "description": (
                    "Stable New Relic issue id. Map {{issueId}} to this field "
                    "so open/update/close notifications deduplicate correctly."
                ),
            },
            "title": {
                "type": "string",
                "description": "Rendered New Relic issue title.",
            },
            "message": {
                "type": "string",
                "description": "Optional human-readable issue details.",
            },
            "state": {
                "type": "string",
                "description": "New Relic issue state.",
                "example": "ACTIVATED",
            },
            "status": {
                "type": "string",
                "description": "New Relic issue notification status.",
                "example": "CREATED",
            },
            "priority": {
                "type": "string",
                "description": "New Relic issue priority.",
                "example": "CRITICAL",
            },
            "issue_url": {
                "type": "string",
                "format": "uri",
                "description": "Rendered {{issuePageUrl}} value.",
            },
            "condition_name": {
                "type": "string",
                "description": "Alert condition name.",
            },
            "policy_name": {
                "type": "string",
                "description": "Alert policy name.",
            },
            "entity_guid": {
                "type": "string",
                "description": "New Relic entity GUID.",
            },
            "entity_name": {
                "type": "string",
                "description": "New Relic entity name.",
            },
            "entity_type": {
                "type": "string",
                "description": "New Relic entity type.",
            },
            "labels": {
                "type": "object",
                "additionalProperties": True,
                "description": "Matcher-friendly labels/tags from the workflow.",
            },
        },
        "example": {
            "issue_id": "issue-abc-123",
            "title": "API latency is high",
            "message": "p95 latency exceeded 2 seconds",
            "state": "ACTIVATED",
            "status": "CREATED",
            "priority": "CRITICAL",
            "issue_url": (
                "https://one.newrelic.com/redirects/issue/issue-abc-123"
            ),
            "condition_name": "API latency",
            "policy_name": "Production API",
            "entity_guid": "MTIzfEFQTXxBUFBMSUNBVElPTnwx",
            "entity_name": "checkout-api",
            "entity_type": "APPLICATION",
            "labels": {
                "environment": "production",
                "service": "checkout",
                "team": "sre",
            },
        },
    }

    nagios_body = {
        "type": "object",
        "required": ["host_name"],
        "additionalProperties": True,
        "description": (
            "Nagios Core/XI host or service notification payload. "
            "The bundled examples/nagios/incidentrelay_notify.py sender "
            "maps standard Nagios notification macros to these fields."
        ),
        "properties": {
            "notification_type": {
                "type": "string",
                "example": "PROBLEM",
                "description": (
                    "Nagios NOTIFICATIONTYPE macro, for example PROBLEM, "
                    "RECOVERY or ACKNOWLEDGEMENT."
                ),
            },
            "host_name": {"type": "string", "example": "db01"},
            "host_alias": {"type": "string"},
            "host_address": {"type": "string", "example": "10.10.20.15"},
            "host_state": {"type": "string", "example": "UP"},
            "host_output": {"type": "string"},
            "service_description": {
                "type": "string",
                "example": "Disk Usage",
            },
            "service_state": {"type": "string", "example": "CRITICAL"},
            "service_output": {
                "type": "string",
                "example": "/var is 96% full",
            },
            "state_type": {"type": "string", "example": "HARD"},
            "event_link": {"type": "string", "format": "uri"},
            "labels": {
                "type": "object",
                "additionalProperties": True,
            },
        },
        "example": {
            "notification_type": "PROBLEM",
            "host_name": "db01",
            "host_address": "10.10.20.15",
            "host_state": "UP",
            "service_description": "Disk Usage",
            "service_state": "CRITICAL",
            "service_output": "/var is 96% full",
            "state_type": "HARD",
        },
    }

    rmon_body = {
        "type": "object",
        "required": ["title"],
        "additionalProperties": True,
        "properties": {
            "title": {
                "type": "string",
                "minLength": 1,
                "maxLength": 255,
                "description": "RMON alert title.",
                "example": "[rmon-production] critical: HTTP check failed",
            },
            "message": {
                "type": "string",
                "nullable": True,
                "description": "Detailed alert message.",
                "example": "critical: HTTP check failed",
            },
            "severity": {
                "type": "string",
                "nullable": True,
                "description": "RMON alert severity.",
                "example": "critical",
            },
            "status": {
                "type": "string",
                "nullable": True,
                "description": (
                    "RMON alert status. Resolved-like values such as resolved, "
                    "recovered, ok and up are normalized to resolved. Other "
                    "values are treated as firing."
                ),
                "example": "firing",
            },
            "fingerprint": {
                "type": "string",
                "nullable": True,
                "description": (
                    "Stable deduplication key. It must remain unchanged "
                    "between firing and resolved notifications."
                ),
                "example": "42 7",
            },
            "external_id": {
                "oneOf": [
                    {"type": "string"},
                    {"type": "integer"},
                ],
                "nullable": True,
                "description": "External RMON check or event identifier.",
                "example": 42,
            },
            "team": {
                "type": "string",
                "nullable": True,
                "description": "Optional IncidentRelay team slug fallback.",
                "example": "sre",
            },
            "labels": {
                "type": "object",
                "additionalProperties": True,
                "description": (
                    "Additional labels used for routing and grouping."
                ),
                "example": {
                    "team": "sre",
                    "environment": "production",
                },
            },
            "runbook": {
                "type": "string",
                "nullable": True,
                "description": (
                    "Runbook text or URL configured for the RMON check."
                ),
            },
            "runbook_url": {
                "type": "string",
                "nullable": True,
                "description": "Runbook URL associated with the check.",
                "example": (
                    "https://example.com/runbooks/public-api"
                ),
            },
            "event_link": {
                "type": "string",
                "nullable": True,
                "description": "Direct URL to the source event or check.",
            },
            "rmon_name": {
                "type": "string",
                "nullable": True,
                "description": "Name of the originating RMON instance.",
                "example": "rmon-production",
            },
            "check_id": {
                "oneOf": [
                    {"type": "string"},
                    {"type": "integer"},
                ],
                "nullable": True,
                "description": "RMON check identifier.",
                "example": 42,
            },
            "multi_check_id": {
                "oneOf": [
                    {"type": "string"},
                    {"type": "integer"},
                ],
                "nullable": True,
                "description": "RMON multi-check identifier.",
                "example": 42,
            },
            "state_id": {
                "oneOf": [
                    {"type": "string"},
                    {"type": "integer"},
                ],
                "nullable": True,
                "description": "RMON check-state identifier.",
                "example": 7,
            },
            "check_name": {
                "type": "string",
                "nullable": True,
                "description": "Human-readable RMON check name.",
                "example": "Public API",
            },
            "check_type": {
                "type": "string",
                "nullable": True,
                "description": "RMON check type.",
                "example": "http",
            },
            "target": {
                "type": "string",
                "nullable": True,
                "description": "Host, URL or other checked target.",
                "example": "https://api.example.com/health",
            },
            "agent": {
                "type": "string",
                "nullable": True,
                "description": "RMON agent that executed the check.",
                "example": "eu-west-agent",
            },
            "region": {
                "type": "string",
                "nullable": True,
                "description": "Region associated with the check.",
                "example": "eu-west",
            },
            "country": {
                "type": "string",
                "nullable": True,
                "description": "Country associated with the check.",
                "example": "DE",
            },
            "description": {
                "type": "string",
                "nullable": True,
                "description": "Description configured for the RMON check.",
            },
        },
        "example": {
            "title": "[rmon-production] critical: HTTP check failed",
            "message": "critical: HTTP check failed",
            "severity": "critical",
            "status": "firing",
            "fingerprint": "42 7",
            "external_id": 42,
            "rmon_name": "rmon-production",
            "multi_check_id": 42,
            "state_id": 7,
            "check_name": "Public API",
            "check_type": "http",
            "target": "https://api.example.com/health",
            "agent": "eu-west-agent",
            "region": "eu-west",
            "country": "DE",
            "runbook_url": (
                "https://example.com/runbooks/public-api"
            ),
            "labels": {
                "team": "sre",
                "environment": "production",
            },
        },
    }

    aws_sns_message_attribute = {
        "type": "object",
        "additionalProperties": True,
        "properties": {
            "Type": {
                "type": "string",
                "example": "String",
            },
            "Value": {
                "type": "string",
                "example": "production",
            },
            "StringValue": {
                "type": "string",
                "nullable": True,
            },
        },
    }

    aws_sns_body = {
        "type": "object",
        "required": [
            "Type",
            "MessageId",
            "TopicArn",
            "Message",
            "Timestamp",
            "SignatureVersion",
            "Signature",
            "SigningCertURL",
        ],
        "additionalProperties": True,
        "properties": {
            "Type": {
                "type": "string",
                "enum": [
                    "Notification",
                    "SubscriptionConfirmation",
                    "UnsubscribeConfirmation",
                ],
                "description": "Amazon SNS envelope type.",
                "example": "Notification",
            },
            "MessageId": {
                "type": "string",
                "minLength": 1,
                "description": "Unique Amazon SNS message identifier.",
                "example": "sns-message-1",
            },
            "TopicArn": {
                "type": "string",
                "minLength": 1,
                "description": (
                    "Amazon SNS Topic ARN. It must exactly match the Topic ARN "
                    "configured for the IncidentRelay route."
                ),
                "example": (
                    "arn:aws:sns:eu-west-1:"
                    "123456789012:incidentrelay-alerts"
                ),
            },
            "Subject": {
                "type": "string",
                "nullable": True,
                "description": "Optional Amazon SNS message subject.",
                "example": "ALARM: HighCPU",
            },
            "Message": {
                "type": "string",
                "description": (
                    "SNS message body. CloudWatch alarm notifications contain "
                    "a JSON-encoded CloudWatch alarm object."
                ),
            },
            "Timestamp": {
                "type": "string",
                "format": "date-time",
                "description": "Time when Amazon SNS created the message.",
                "example": "2026-06-21T10:00:01.000Z",
            },
            "SignatureVersion": {
                "type": "string",
                "enum": ["1", "2"],
                "description": (
                    "Amazon SNS signature version. Version 1 uses SHA-1 and "
                    "version 2 uses SHA-256."
                ),
                "example": "2",
            },
            "Signature": {
                "type": "string",
                "minLength": 1,
                "description": "Base64-encoded Amazon SNS RSA signature.",
            },
            "SigningCertURL": {
                "type": "string",
                "format": "uri",
                "description": (
                    "HTTPS URL of the Amazon SNS signing certificate. "
                    "IncidentRelay only accepts approved Amazon SNS hosts "
                    "and certificate paths."
                ),
                "example": (
                    "https://sns.eu-west-1.amazonaws.com/"
                    "SimpleNotificationService-example.pem"
                ),
            },
            "Token": {
                "type": "string",
                "nullable": True,
                "description": (
                    "Subscription confirmation token. Required for "
                    "confirmation messages."
                ),
            },
            "SubscribeURL": {
                "type": "string",
                "format": "uri",
                "nullable": True,
                "description": (
                    "Signed Amazon SNS subscription confirmation URL."
                ),
            },
            "UnsubscribeURL": {
                "type": "string",
                "format": "uri",
                "nullable": True,
            },
            "MessageAttributes": {
                "type": "object",
                "description": (
                    "Optional SNS message attributes. String attributes are "
                    "converted into IncidentRelay labels."
                ),
                "additionalProperties": aws_sns_message_attribute,
                "example": {
                    "team": {
                        "Type": "String",
                        "Value": "sre",
                    },
                    "environment": {
                        "Type": "String",
                        "Value": "production",
                    },
                },
            },
        },
        "example": {
            "Type": "Notification",
            "MessageId": "sns-message-1",
            "TopicArn": (
                "arn:aws:sns:eu-west-1:"
                "123456789012:incidentrelay-alerts"
            ),
            "Subject": "ALARM: HighCPU",
            "Message": (
                '{"AlarmName":"HighCPU",'
                '"AlarmDescription":"CPU usage is too high",'
                '"AWSAccountId":"123456789012",'
                '"NewStateValue":"ALARM",'
                '"NewStateReason":"Threshold crossed",'
                '"Region":"EU (Ireland)",'
                '"AlarmArn":"arn:aws:cloudwatch:eu-west-1:'
                '123456789012:alarm:HighCPU",'
                '"OldStateValue":"OK"}'
            ),
            "Timestamp": "2026-06-21T10:00:01.000Z",
            "SignatureVersion": "2",
            "Signature": "base64-signature",
            "SigningCertURL": (
                "https://sns.eu-west-1.amazonaws.com/"
                "SimpleNotificationService-example.pem"
            ),
            "MessageAttributes": {
                "team": {
                    "Type": "String",
                    "Value": "sre",
                },
                "environment": {
                    "Type": "String",
                    "Value": "production",
                },
            },
        },
    }

    aws_sns_confirmation_response = {
        "type": "object",
        "required": [
            "status",
            "message_id",
            "topic_arn",
        ],
        "properties": {
            "status": {
                "type": "string",
                "enum": [
                    "confirmed",
                    "unsubscribed",
                ],
                "example": "confirmed",
            },
            "message_id": {
                "type": "string",
                "example": "sns-confirmation-1",
            },
            "topic_arn": {
                "type": "string",
                "example": (
                    "arn:aws:sns:eu-west-1:"
                    "123456789012:incidentrelay-alerts"
                ),
            },
        },
        "additionalProperties": False,
    }

    aws_sns_responses = incoming_alert_responses(
        "Amazon SNS notification accepted."
    )

    aws_sns_ingest_response = aws_sns_responses[
        "200"
    ]["content"]["application/json"]["schema"]

    aws_sns_responses["200"] = {
        "description": (
            "Notification processed or subscription state confirmed."
        ),
        "content": {
            "application/json": {
                "schema": {
                    "oneOf": [
                        aws_sns_ingest_response,
                        aws_sns_confirmation_response,
                    ],
                },
            },
        },
    }

    # AWS SNS authenticates requests using the SNS signature and configured
    # Topic ARN, not a route intake bearer token.
    aws_sns_responses.pop("401", None)

    aws_sns_responses["403"] = {
        "description": (
            "Signature validation failed, Topic ARN did not match, "
            "or the route is not available."
        ),
    }

    aws_sns_responses["404"] = {
        "description": "AWS SNS route was not found.",
    }

    aws_sns_responses["502"] = {
        "description": (
            "The signing certificate could not be loaded or subscription "
            "confirmation failed."
        ),
    }

    zabbix_body = {
        "type": "object",
        "additionalProperties": True,
        "properties": {
            "event_id": {
                "type": "string",
                "description": "Zabbix event id. Use the same event_id for firing and resolved events.",
                "example": "100500",
            },
            "trigger_id": {
                "type": "string",
                "nullable": True,
                "description": "Zabbix trigger id.",
                "example": "200600",
            },
            "title": {
                "type": "string",
                "nullable": True,
                "description": "Alert title.",
                "example": "Disk space is low",
            },
            "host": {
                "type": "string",
                "nullable": True,
                "description": "Zabbix host name.",
                "example": "host1",
            },
            "trigger": {
                "type": "string",
                "nullable": True,
                "description": "Zabbix trigger name.",
                "example": "DiskSpaceLow",
            },
            "message": {
                "type": "string",
                "nullable": True,
                "description": "Alert message.",
                "example": "/var is 95% full",
            },
            "severity": {
                "type": "string",
                "nullable": True,
                "description": "Alert severity.",
                "example": "high",
            },
            "status": {
                "type": "string",
                "enum": ["firing", "resolved"],
                "default": "firing",
                "description": "Alert status.",
            },
            "team": {
                "type": "string",
                "nullable": True,
                "description": "Optional team slug fallback.",
                "example": "infra",
            },
            "labels": {
                "type": "object",
                "additionalProperties": {"type": "string"},
                "description": "Additional labels.",
                "example": {
                    "team": "infra",
                    "host": "host1",
                    "trigger": "DiskSpaceLow",
                },
            },
            "fingerprint": {
                "type": "string",
                "nullable": True,
                "description": "Optional stable deduplication key.",
                "example": "zabbix-100500",
            },
            "event_name": {
                "type": "string",
                "nullable": True,
                "description": "Zabbix event name, usually {EVENT.NAME}.",
                "example": "Disk space is low on host1",
            },
            "problem_name": {
                "type": "string",
                "nullable": True,
                "description": "Problem name fallback.",
                "example": "Disk space is low on host1",
            },
            "trigger_name": {
                "type": "string",
                "nullable": True,
                "description": "Zabbix trigger name.",
                "example": "Free disk space is less than 10%",
            },
            "event_tag": {
                "nullable": True,
                "description": "Zabbix event tags, for example {EVENT.TAGS} or {EVENT.TAGSJSON}.",
                "example": "team: infra, service: filesystem",
            },
            "tags": {
                "nullable": True,
                "description": "Zabbix tags. Can be object, array, JSON string or EVENT.TAGSJSON.",
                "example": [
                    {"tag": "team", "value": "infra"},
                    {"tag": "service", "value": "filesystem"}
                ],
            },
            "event_link": {
                "type": "string",
                "nullable": True,
                "description": "Direct URL to the Zabbix event/problem.",
                "example": "https://zabbix.example.com/tr_events.php?triggerid=98765&eventid=123456",
            },
            "event_url": {
                "type": "string",
                "nullable": True,
                "description": "Alias for event_link.",
            },
            "problem_url": {
                "type": "string",
                "nullable": True,
                "description": "Alias for event_link.",
            },
            "trigger_url": {
                "type": "string",
                "nullable": True,
                "description": "Alias for event_link.",
            },
            "zabbix_url": {
                "type": "string",
                "nullable": True,
                "description": "Base Zabbix frontend URL. IncidentRelay can build event_link from it when event_id is present.",
                "example": "https://zabbix.example.com",
            },
        },
        "example": {
            "status": "firing",
            "event_id": "123456",
            "trigger_id": "98765",
            "event_name": "High CPU load on host1",
            "host": "host1",
            "event_severity": "High",
            "event_status": "PROBLEM",
            "opdata": "CPU load is above 90%",
            "event_tag": "team: infra, service: cpu",
            "event_link": "https://zabbix.example.com/tr_events.php?triggerid=98765&eventid=123456",
            "team": "infra",
            "labels": {
                "host": "host1",
                "service": "cpu",
                "environment": "prod"
            }
        }
    }

    generic_webhook_body = {
        "type": "object",
        "required": ["title"],
        "additionalProperties": True,
        "properties": {
            "title": {
                "type": "string",
                "description": "Alert title.",
                "example": "Disk is full",
            },
            "message": {
                "type": "string",
                "nullable": True,
                "description": "Alert message.",
                "example": "/var is 95% full",
            },
            "severity": {
                "type": "string",
                "nullable": True,
                "description": "Alert severity.",
                "example": "critical",
            },
            "status": {
                "type": "string",
                "enum": ["firing", "resolved"],
                "default": "firing",
                "description": "Alert status.",
            },
            "team": {
                "type": "string",
                "nullable": True,
                "description": "Optional team slug fallback.",
                "example": "infra",
            },
            "labels": {
                "type": "object",
                "additionalProperties": True,
                "description": "Alert labels.",
                "example": {
                    "team": "infra",
                    "instance": "host1",
                    "alertname": "DiskFull",
                },
            },
            "fingerprint": {
                "type": "string",
                "nullable": True,
                "description": "Stable deduplication key. Use the same value for firing and resolved.",
                "example": "disk-full-host1-var",
            },
            "external_id": {
                "type": "string",
                "nullable": True,
                "description": "External system event id.",
                "example": "event-123",
            },
            "event_link": {
                "type": "string",
                "nullable": True,
                "description": "Direct URL to the source event.",
                "example": "https://monitoring.example.com/events/deploy-incident-42",
            },
            "event_url": {
                "type": "string",
                "nullable": True,
                "description": "Alias for event_link.",
            },
            "alert_url": {
                "type": "string",
                "nullable": True,
                "description": "Alias for event_link.",
            },
            "source_url": {
                "type": "string",
                "nullable": True,
                "description": "Alias for event_link.",
            },
            "dashboard_url": {
                "type": "string",
                "nullable": True,
                "description": "Dashboard URL related to the alert.",
            },
            "runbook_url": {
                "type": "string",
                "nullable": True,
                "description": "Runbook URL related to the alert.",
            },
        },
        "example": {
            "title": "Disk is full",
            "message": "/var is 95% full",
            "severity": "critical",
            "status": "firing",
            "fingerprint": "disk-full-host1-var",
            "labels": {
                "team": "infra",
                "instance": "host1",
                "alertname": "DiskFull",
            },
            "event_link": "https://monitoring.example.com/events/deploy-incident-42",
        },
    }

    pagerduty_events_v2_body = {
        "type": "object",
        "required": ["routing_key", "event_action"],
        "additionalProperties": True,
        "properties": {
            "routing_key": {
                "type": "string",
                "description": "IncidentRelay webhook route intake token.",
            },
            "event_action": {
                "type": "string",
                "enum": ["trigger", "acknowledge", "resolve"],
            },
            "dedup_key": {
                "type": "string",
                "nullable": True,
                "description": "Stable incident key. Required for acknowledge and resolve.",
                "example": "database-prod-01",
            },
            "payload": {
                "type": "object",
                "nullable": True,
                "description": "PagerDuty Common Event Format payload. Required for trigger.",
                "properties": {
                    "summary": {"type": "string"},
                    "source": {"type": "string"},
                    "severity": {
                        "type": "string",
                        "enum": ["critical", "error", "warning", "info"],
                    },
                    "timestamp": {"type": "string", "nullable": True},
                    "component": {"type": "string", "nullable": True},
                    "group": {"type": "string", "nullable": True},
                    "class": {"type": "string", "nullable": True},
                    "custom_details": {
                        "type": "object",
                        "additionalProperties": True,
                    },
                },
            },
            "links": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "href": {"type": "string"},
                        "text": {"type": "string", "nullable": True},
                    },
                },
            },
            "images": {
                "type": "array",
                "items": {"type": "object", "additionalProperties": True},
            },
            "client": {"type": "string", "nullable": True},
            "client_url": {"type": "string", "nullable": True},
        },
        "example": {
            "routing_key": "WEBHOOK_ROUTE_INTAKE_TOKEN",
            "event_action": "trigger",
            "dedup_key": "database-prod-01",
            "payload": {
                "summary": "Production database is unavailable",
                "source": "db-prod-01",
                "severity": "critical",
                "component": "postgresql",
                "group": "production",
                "class": "database",
                "custom_details": {
                    "team": "sre",
                    "environment": "prod",
                },
            },
            "links": [
                {
                    "href": "https://monitoring.example.com/incidents/db-prod-01",
                    "text": "Open monitoring",
                }
            ],
        },
    }

    slack_webhook_body = {
        "type": "object",
        "description": "Slack Incoming Webhooks message with readable text.",
        "properties": {
            "text": {"type": "string"},
            "attachments": {"type": "array", "items": {"type": "object"}},
            "blocks": {"type": "array", "items": {"type": "object"}},
        },
        "anyOf": [{"required": [key]} for key in ("text", "attachments", "blocks")],
    }

    webhook_body = {
        "anyOf": [
            generic_webhook_body,
            pagerduty_events_v2_body,
            slack_webhook_body
        ],
        "description": (
            "IncidentRelay generic webhook, Slack Incoming Webhooks message or a PagerDuty Events API "
            "v2-compatible alert event."
        ),
    }


    uptime_kuma_body = {
        "type": "object",
        "description": (
            "Standard Uptime Kuma Webhook notification payload. Uptime Kuma "
            "sends monitor, heartbeat and msg fields when the default JSON "
            "request body is used."
        ),
        "additionalProperties": True,
        "properties": {
            "heartbeat": {
                "type": "object",
                "nullable": True,
                "additionalProperties": True,
                "properties": {
                    "monitorID": {
                        "oneOf": [
                            {"type": "integer"},
                            {"type": "string"},
                        ],
                        "description": "Stable Uptime Kuma monitor id.",
                    },
                    "status": {
                        "oneOf": [
                            {"type": "integer", "enum": [0, 1, 2, 3]},
                            {"type": "string"},
                        ],
                        "description": (
                            "Uptime Kuma status: 0 DOWN, 1 UP, 2 PENDING, "
                            "3 MAINTENANCE."
                        ),
                    },
                    "msg": {
                        "type": "string",
                        "nullable": True,
                        "description": "Monitor check result message.",
                    },
                    "ping": {
                        "type": "number",
                        "nullable": True,
                        "description": "Observed latency in milliseconds.",
                    },
                    "time": {
                        "type": "string",
                        "nullable": True,
                    },
                    "localDateTime": {
                        "type": "string",
                        "nullable": True,
                    },
                },
            },
            "monitor": {
                "type": "object",
                "nullable": True,
                "additionalProperties": True,
                "properties": {
                    "id": {
                        "oneOf": [
                            {"type": "integer"},
                            {"type": "string"},
                        ],
                    },
                    "name": {"type": "string", "nullable": True},
                    "type": {"type": "string", "nullable": True},
                    "url": {"type": "string", "nullable": True},
                    "hostname": {"type": "string", "nullable": True},
                    "port": {
                        "oneOf": [
                            {"type": "integer"},
                            {"type": "string"},
                        ],
                        "nullable": True,
                    },
                    "tags": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "additionalProperties": True,
                            "properties": {
                                "name": {"type": "string"},
                                "value": {
                                    "type": "string",
                                    "nullable": True,
                                },
                            },
                        },
                    },
                },
            },
            "msg": {
                "type": "string",
                "nullable": True,
                "description": "Human-readable Uptime Kuma notification text.",
            },
            "severity": {
                "type": "string",
                "nullable": True,
                "description": (
                    "Optional IncidentRelay severity override for custom bodies."
                ),
            },
            "labels": {
                "type": "object",
                "additionalProperties": True,
                "description": "Optional additional IncidentRelay labels.",
            },
            "event_link": {
                "type": "string",
                "nullable": True,
                "description": (
                    "Optional link to the Uptime Kuma monitor for custom bodies."
                ),
            },
        },
        "example": {
            "heartbeat": {
                "monitorID": 42,
                "status": 0,
                "msg": "Connection refused",
                "ping": None,
                "time": "2026-07-27 12:00:00",
            },
            "monitor": {
                "id": 42,
                "name": "Production API",
                "type": "http",
                "url": "https://api.example.com",
                "tags": [
                    {"name": "team", "value": "sre"},
                    {"name": "severity", "value": "critical"},
                ],
            },
            "msg": "Production API is DOWN",
        },
    }


    return {
        "/api/integrations/vmalert/api/v2/alerts": {
            "post": {
                "tags": ["integrations"],
                "summary": "Receive VictoriaMetrics vmalert notifications",
                "description": (
                    "Configure -notifier.url with the base /api/integrations/vmalert. "
                    "vmalert appends /api/v2/alerts. Use a vmalert route Bearer token. "
                    "Each labels object needs alertname. Original labels identify the alert. "
                    "A missing or future endsAt means firing. An elapsed endsAt means resolved."
                ),
                "operationId": "receiveVMAlertAlerts",
                "security": [{"bearerAuth": []}],
                "requestBody": json_body("Alertmanager API v2 array from vmalert.", {
                    "type": "array", "minItems": 1, "maxItems": 1000,
                    "items": {
                        "type": "object", "required": ["labels"],
                        "properties": {
                            "labels": {
                                "type": "object", "required": ["alertname"],
                                "properties": {"alertname": {"type": "string", "minLength": 1}},
                                "additionalProperties": {"type": "string"},
                            },
                            "annotations": {"type": "object", "additionalProperties": {"type": "string"}},
                            "startsAt": {"type": "string", "format": "date-time", "nullable": True},
                            "endsAt": {"type": "string", "format": "date-time", "nullable": True},
                            "generatorURL": {"type": "string", "nullable": True},
                        },
                    },
                    "example": [{"labels": {"alertname": "HighCPU", "instance": "api:9100"},
                                 "annotations": {"summary": "High CPU usage"}}],
                }),
                "responses": incoming_alert_responses("vmalert notifications accepted."),
            }
        },
        "/api/integrations/alertmanager": {
            "post": {
                "tags": ["integrations"],
                "summary": "Receive Alertmanager alerts",
                "description": (
                    "Accepts the standard Prometheus Alertmanager webhook payload. "
                    "The route intake token must belong to a route with source=alertmanager. "
                    "Top-level Alertmanager fields such as receiver, groupLabels, commonLabels, "
                    "commonAnnotations, externalURL, version, groupKey and truncatedAlerts are accepted."
                ),
                "operationId": "receiveAlertmanagerAlerts",
                "security": [{"bearerAuth": []}],
                "requestBody": json_body("Standard Alertmanager webhook payload.", alertmanager_body),
                "responses": incoming_alert_responses("Alertmanager alerts accepted."),
            }
        },
        "/api/integrations/grafana": {
            "post": {
                "tags": ["integrations"],
                "summary": "Receive Grafana Alerting alerts",
                "description": (
                    "Receives a Grafana Alerting webhook contact point payload. "
                    "The route intake token must belong to an active route with "
                    "source=grafana. Each object in alerts is normalized and "
                    "processed independently. The individual alert status takes "
                    "precedence over the top-level notification status."
                ),
                "operationId": "receiveGrafanaAlerts",
                "security": [{"bearerAuth": []}],
                "requestBody": json_body(
                    "Grafana Alerting webhook payload.",
                    grafana_body,
                ),
                "responses": incoming_alert_responses(
                    "Grafana alerts accepted."
                ),
            },
        },
        "/api/integrations/opensearch": {
            "post": {
                "tags": ["integrations"],
                "summary": "Receive OpenSearch Alerting webhook notifications",
                "description": (
                    "Accepts custom per-trigger OpenSearch Alerting JSON via "
                    "an Authorization Bearer route token whose source is opensearch. "
                    "Stable identity is monitor_id + trigger_id + optional bucket_key "
                    "within the route. Does not infer recovery from absent events."
                ),
                "operationId": "receiveOpenSearchAlerts",
                "security": [{"bearerAuth": []}],
                "requestBody": json_body(
                    "OpenSearch Alerting custom action body.", OPENSEARCH_WEBHOOK_BODY_SCHEMA,
                ),
                "responses": incoming_alert_responses("OpenSearch alert accepted."),
            },
        },
        "/api/integrations/kibana": {
            "post": {
                "tags": ["integrations"],
                "summary": "Receive Kibana Alerting per-alert webhook notifications",
                "description": (
                    "Accepts Kibana Webhook connector JSON through an Authorization "
                    "Bearer route token with source=kibana. Rule ID, alert ID and "
                    "space ID form one dedup identity. Configure separate active and "
                    "recovery actions; aggregated summaries are not supported."
                ),
                "operationId": "receiveKibanaAlerts",
                "security": [{"bearerAuth": []}],
                "requestBody": json_body(
                    "Kibana per-alert connector body.", KIBANA_WEBHOOK_BODY_SCHEMA,
                ),
                "responses": incoming_alert_responses("Kibana alert accepted."),
            },
        },
        "/api/integrations/datadog": {
            "post": {
                "tags": ["integrations"],
                "summary": "Receive Datadog webhook alerts",
                "description": (
                    "Receives a custom payload from the Datadog Webhooks "
                    "integration. The route intake token must belong to an "
                    "active route with source=datadog. Use ALERT_CYCLE_KEY and "
                    "ALERT_TRANSITION so trigger and recovery update the same "
                    "IncidentRelay alert."
                ),
                "operationId": "receiveDatadogAlerts",
                "security": [{"bearerAuth": []}],
                "requestBody": json_body(
                    "Datadog Webhooks custom payload.",
                    datadog_body,
                ),
                "responses": incoming_alert_responses(
                    "Datadog alert accepted."
                ),
            },
        },
        "/api/integrations/new-relic": {
            "post": {
                "tags": ["integrations"],
                "summary": "Receive New Relic workflow alerts",
                "description": (
                    "Receives issue notifications from a New Relic Alerts "
                    "Workflow webhook. The route intake token must belong to "
                    "an active route with source=new_relic. Use issueId as "
                    "issue_id so open, update and close notifications update "
                    "the same IncidentRelay alert."
                ),
                "operationId": "receiveNewRelicAlerts",
                "security": [{"bearerAuth": []}],
                "requestBody": json_body(
                    "New Relic Alerts Workflow webhook payload.",
                    new_relic_body,
                ),
                "responses": incoming_alert_responses(
                    "New Relic alert accepted."
                ),
            },
        },
        "/api/integrations/google-cloud-monitoring": {
            "post": {
                "tags": ["integrations"],
                "summary": "Receive Google Cloud Monitoring alerts",
                "operationId": "receiveGoogleCloudMonitoringAlerts",
                "description": (
                    "Use HTTP Basic with username incidentrelay and the intake token "
                    "of an enabled google_cloud_monitoring route as the password. "
                    "A close is final for this route, scoping project and incident ID, "
                    "even when it arrives before the open."
                ),
                "security": [{"basicRouteAuth": []}],
                "requestBody": json_body(
                    "Direct Cloud Monitoring webhook, version 1.2.",
                    {
                        "type": "object",
                        "required": ["version", "incident"],
                        "properties": {
                            "version": {"type": "string", "enum": ["1.2"]},
                            "incident": {
                                "type": "object",
                                "required": ["incident_id", "scoping_project_id", "state"],
                                "properties": {
                                    "incident_id": {"type": "string", "minLength": 1},
                                    "scoping_project_id": {"type": "string", "minLength": 1},
                                    "state": {"type": "string", "enum": ["open", "closed"]},
                                    "policy_name": {"type": "string", "nullable": True},
                                    "condition_name": {"type": "string", "nullable": True},
                                    "severity": {"type": "string", "nullable": True},
                                    "summary": {"type": "string", "nullable": True},
                                    "resource": {"type": "object", "nullable": True},
                                    "url": {"type": "string", "nullable": True},
                                },
                            },
                        },
                    },
                ),
                "responses": {
                    **incoming_alert_responses("Google Cloud Monitoring alert processed."),
                    "401": {
                        "description": "Missing or invalid Basic route credential.",
                        "headers": {"WWW-Authenticate": {"schema": {"type": "string"}}},
                    },
                },
            },
        },
        "/api/integrations/azure-monitor": {
            "post": {
                "tags": ["integrations"],
                "summary": "Receive Azure Monitor alerts",
                "description": (
                    "Receives Azure Monitor Common Alert Schema webhook payloads. "
                    "The route must use source=azure_monitor. Native Azure Action "
                    "Group Webhook actions can authenticate with HTTP Basic using "
                    "username incidentrelay and the route intake token as password. "
                    "Bearer route tokens remain supported for clients that can set "
                    "custom Authorization headers."
                ),
                "operationId": "receiveAzureMonitorAlerts",
                "security": [
                    {"bearerAuth": []},
                    {"basicRouteAuth": []},
                ],
                "requestBody": json_body(
                    "Azure Monitor Common Alert Schema payload.",
                    AZURE_MONITOR_WEBHOOK_BODY_SCHEMA,
                ),
                "responses": incoming_alert_responses(
                    "Azure Monitor alert accepted."
                ),
            },
        },
        "/api/integrations/cloud-ru/{route_id}": {
            "post": {
                "tags": ["integrations"],
                "summary": "Receive Cloud.ru Cloud Eye alarms through SMN",
                "description": (
                    "Receives signed Cloud.ru Advanced Simple Message Notification "
                    "messages for one route. The route must use source=cloud_ru and "
                    "configure the exact SMN Topic URN. IncidentRelay verifies the SMN "
                    "V1 signature, Cloud.ru certificate URL, Topic URN and X-SMN headers "
                    "before processing Cloud Eye alarms. Subscription confirmations are "
                    "verified and confirmed automatically."
                ),
                "operationId": "receiveCloudRuSmnNotification",
                "security": [],
                "parameters": [path_param("route_id", "IncidentRelay route configured for this Cloud.ru SMN topic.")],
                "requestBody": json_body(
                    "Signed Cloud.ru SMN HTTP/HTTPS message envelope.",
                    CLOUD_RU_SMN_WEBHOOK_BODY_SCHEMA,
                ),
                "responses": {
                    **incoming_alert_responses("Cloud.ru Cloud Eye alarm accepted."),
                    "403": response("SMN signature, Topic URN, certificate URL, or route state was rejected."),
                    "502": response("Cloud.ru signing certificate or subscription confirmation endpoint was unavailable."),
                },
            },
        },
        "/api/integrations/nagios": {
            "post": {
                "tags": ["integrations"],
                "summary": "Receive Nagios Core/XI notifications",
                "description": (
                    "Receives host and service notifications from Nagios. "
                    "PROBLEM opens or updates an alert, RECOVERY resolves it, "
                    "ACKNOWLEDGEMENT acknowledges the matching group, and "
                    "downtime/flapping notification types are ignored."
                ),
                "operationId": "receiveNagiosNotifications",
                "security": [{"bearerAuth": []}],
                "requestBody": json_body(
                    "Nagios notification payload.",
                    nagios_body,
                ),
                "responses": incoming_alert_responses(
                    "Nagios notification accepted."
                ),
            },
        },
        "/api/integrations/rmon": {
            "post": {
                "tags": ["integrations"],
                "summary": "Receive RMON alerts",
                "description": (
                    "Receives an alert from RMON. The route intake token "
                    "must belong to an active route with source=rmon. "
                    "The payload is normalized and processed through the "
                    "standard IncidentRelay routing, grouping, suppression, "
                    "notification and escalation pipeline."
                ),
                "operationId": "receiveRmonAlert",
                "security": [{"bearerAuth": []}],
                "requestBody": json_body(
                    "RMON alert payload.",
                    rmon_body,
                ),
                "responses": incoming_alert_responses(
                    "RMON alert accepted."
                ),
            },
        },
        "/api/integrations/aws-sns/{route_id}": {
            "post": {
                "tags": ["integrations"],
                "summary": "Receive Amazon SNS and CloudWatch notifications",
                "description": (
                    "Receives signed Amazon SNS messages for one IncidentRelay "
                    "route. The route must use source=aws_sns and have an exact "
                    "SNS Topic ARN configured. IncidentRelay verifies the SNS "
                    "signature, signing certificate URL and Topic ARN before "
                    "processing the message. CloudWatch ALARM and "
                    "INSUFFICIENT_DATA states are normalized to firing, while "
                    "OK is normalized to resolved. Subscription confirmation "
                    "messages are verified and confirmed automatically."
                ),
                "operationId": "receiveAwsSnsNotification",
                "security": [],
                "parameters": [
                    {
                        "name": "route_id",
                        "in": "path",
                        "required": True,
                        "description": (
                            "IncidentRelay route configured for this SNS topic."
                        ),
                        "schema": {
                            "type": "integer",
                            "minimum": 1,
                        },
                    },
                ],
                "requestBody": json_body(
                    "Signed Amazon SNS message envelope.",
                    aws_sns_body,
                ),
                "responses": aws_sns_responses,
            },
        },
        "/api/integrations/zabbix": {
            "post": {
                "tags": ["integrations"],
                "summary": "Receive Zabbix alerts",
                "description": (
                    "Receives a Zabbix webhook payload. The route intake token must belong "
                    "to a route with source=zabbix. Use the same event_id for firing and resolved events."
                ),
                "operationId": "receiveZabbixAlerts",
                "security": [{"bearerAuth": []}],
                "requestBody": json_body("Zabbix webhook payload.", zabbix_body),
                "responses": incoming_alert_responses("Zabbix alert accepted."),
            }
        },

        "/api/integrations/yandex-monium": {
            "post": {
                "tags": ["integrations"],
                "summary": "Receive a Yandex Monium Cloud Function notification",
                "description": (
                    "Authenticate with the Yandex Monium route's bearer intake token. "
                    "The function supplies a stable fingerprint based on the Monium alertId "
                    "and sub-alert labels for firing and recovery."
                ),
                "operationId": "receiveYandexMoniumNotification",
                "security": [{"bearerAuth": []}],
                "requestBody": json_body(
                    "Webhook payload built by the Monium Cloud Function.",
                    YandexMoniumWebhookSchema.model_json_schema(),
                ),
                "responses": {
                    **incoming_alert_responses("Monium notification accepted."),
                    "401": response("A valid route intake token is required."),
                },
            },
        },

        "/api/integrations/uptime-kuma": {
            "post": {
                "tags": ["integrations"],
                "summary": "Receive Uptime Kuma monitor notifications",
                "description": (
                    "Receives the standard JSON body produced by the Uptime Kuma "
                    "Webhook notification provider. The route intake token must "
                    "belong to a route with source=uptime_kuma. DOWN and PENDING "
                    "events are normalized to firing; UP and MAINTENANCE events "
                    "are normalized to resolved. Monitor id is used as the stable "
                    "deduplication key so recovery updates the existing alert."
                ),
                "operationId": "receiveUptimeKumaNotification",
                "security": [{"bearerAuth": []}],
                "requestBody": json_body(
                    "Standard Uptime Kuma Webhook payload.",
                    uptime_kuma_body,
                ),
                "responses": incoming_alert_responses(
                    "Uptime Kuma notification accepted."
                ),
            },
        },
        "/api/integrations/sentry/{route_id}": {
            "post": {
                "tags": ["integrations"],
                "summary": "Receive Sentry webhook",
                "description": (
                    "Receives signed webhooks from a Sentry Internal Integration. "
                    "The route id in the URL selects an IncidentRelay route with source=sentry. "
                    "The request is authenticated by Sentry-Hook-Signature using the "
                    "Sentry Client Secret stored in route integration_config. "
                    "This endpoint does not use IncidentRelay bearer intake tokens."
                ),
                "operationId": "receiveSentryWebhook",
                "parameters": [
                    path_param("route_id", "Sentry IncidentRelay route id."),
                    {
                        "name": "Sentry-Hook-Signature",
                        "in": "header",
                        "required": True,
                        "description": (
                            "HMAC-SHA256 signature generated by Sentry using the "
                            "Internal Integration Client Secret."
                        ),
                        "schema": {
                            "type": "string",
                            "minLength": 1,
                        },
                    },
                    {
                        "name": "Sentry-Hook-Resource",
                        "in": "header",
                        "required": False,
                        "description": (
                            "Sentry resource name. IncidentRelay uses this to normalize "
                            "event_alert, metric_alert and issue events."
                        ),
                        "schema": {
                            "type": "string",
                            "enum": [
                                "event_alert",
                                "metric_alert",
                                "issue",
                            ],
                        },
                    },
                ],
                "requestBody": json_body(
                    "Sentry Internal Integration webhook payload.",
                    SENTRY_WEBHOOK_BODY_SCHEMA,
                ),
                "responses": {
                    "200": response(
                        "Sentry webhook accepted.",
                        ALERT_PROCESSING_RESULT_LIST_SCHEMA,
                    ),
                    "202": response(
                        "Sentry webhook processed, but no alert group was created.",
                        ALERT_PROCESSING_RESULT_LIST_SCHEMA,
                    ),
                    "207": response(
                        "Batch contains both accepted and failed alerts.",
                        ALERT_PROCESSING_RESULT_LIST_SCHEMA,
                    ),
                    "400": response("Invalid payload or route source mismatch."),
                    "403": response(
                        "Missing or invalid Sentry-Hook-Signature, disabled route, or inactive team/group."
                    ),
                    "404": response("Sentry route was not found."),
                    "409": response("Sentry webhook secret is not configured for this route."),
                },
            }
        },
        "/api/integrations/librenms": {
            "post": {
                "tags": ["integrations"],
                "summary": "Receive LibreNMS alerts",
                "description": (
                    "Receives a LibreNMS API transport payload. The route intake "
                    "token must belong to a route with source=librenms. Use the "
                    "same uid/id for firing and recovery events."
                ),
                "operationId": "receiveLibreNMSAlerts",
                "security": [{"bearerAuth": []}],
                "requestBody": json_body("LibreNMS API transport payload.", librenms_body),
                "responses": incoming_alert_responses("LibreNMS alert accepted."),
            }
        },
        "/api/integrations/webhook": {
            "post": {
                "tags": ["integrations"],
                "summary": "Receive generic or PagerDuty-compatible webhook alerts",
                "description": (
                    "Receives either the IncidentRelay generic payload or a PagerDuty "
                    "Events API v2-compatible trigger, acknowledge or resolve event. "
                    "Generic payloads normally use Authorization: Bearer. PagerDuty-compatible "
                    "payloads use the webhook route intake token as routing_key. Provide a "
                    "stable fingerprint or dedup_key to avoid duplicate alerts."
                ),
                "operationId": "receiveGenericWebhookAlerts",
                "security": [{"bearerAuth": []}],
                "requestBody": json_body("Generic, Slack or PagerDuty Events API v2-compatible payload.", webhook_body),
                "responses": incoming_alert_responses("Generic webhook alert accepted."),
            }
        },
        "/api/integrations/webhook/{route_token}": {
            "post": {
                "tags": ["integrations"],
                "summary": "Receive webhook alerts using a secret URL",
                "description": (
                    "Use the route intake token in the URL when the sender cannot set headers. "
                    "PagerDuty Events API v2 payloads must include routing_key in the JSON body "
                    "even when using this secret URL. For any payload that includes routing_key, "
                    "its value must match the route_token in the URL. "
                    "Configure proxy access logs to mask the token."
                ),
                "operationId": "receiveWebhookAlertsByRouteToken",
                "security": [],
                "parameters": [{
                    "name": "route_token", "in": "path", "required": True,
                    "description": "Secret route intake token.",
                    "schema": {"type": "string"},
                }],
                "requestBody": json_body("Generic, Slack or PagerDuty Events API v2-compatible payload.", webhook_body),
                "responses": {
                    **incoming_alert_responses("Webhook alert accepted."),
                    "401": response("Invalid or conflicting route intake token."),
                },
            },
        },
        "/api/integrations/mattermost/actions": {
            "post": {
                "tags": ["integrations"],
                "summary": "Handle Mattermost interactive buttons",
                "description": (
                    "Receives Mattermost interactive message button callbacks. The endpoint validates "
                    "the signed action context, resolves the Mattermost user to an authorized IncidentRelay responder, "
                    "performs acknowledge, resolve, shelve or unshelve, and updates stored Bot API messages."
                ),
                "operationId": "handleMattermostAction",
                "requestBody": json_body("Mattermost interactive action payload.", {
                    "type": "object",
                    "properties": {
                        "context": {
                            "type": "object",
                            "properties": {
                                "alert_id": {"type": "integer"},
                                "channel_id": {"type": "integer"},
                                "action": {"type": "string", "enum": ["acknowledge", "resolve", "shelve", "unshelve"]},
                                "signature": {"type": "string"},
                            },
                        }
                    },
                }),
                "responses": {
                    "200": response("Action processed."),
                    "400": response("Invalid action payload."),
                    "403": response("Invalid action signature or unauthorized Mattermost user."),
                },
            }
        },
        "/api/integrations/max/{channel_id}": {
            "post": {
                "tags": ["integrations"],
                "summary": "Queue a MAX bot update",
                "description": (
                    "MAX webhook mode only. Validates X-Max-Bot-Api-Secret "
                    "and persists the update before returning 200; "
                    "the MAX worker performs actions."
                ),
                "operationId": "receiveMaxUpdate",
                "security": [{"maxWebhookSecret": []}],
                "parameters": [path_param("channel_id", "Owner MAX channel ID.")],
                "requestBody": json_body("MAX bot update.", {"type": "object"}),
                "responses": {
                    "200": response("Update accepted or already queued."),
                    "400": response("Invalid update.", ERROR_SCHEMA),
                    "403": response("Invalid secret or disabled channel.", ERROR_SCHEMA),
                    "404": response("Channel not found.", ERROR_SCHEMA),
                    "413": response("Update exceeds 64 KiB.", ERROR_SCHEMA),
                },
            },
        },
        "/api/integrations/slack/actions": {
            "post": {
                "tags": ["integrations"],
                "summary": "Handle Slack alert action",
                "description": (
                    "Receives Slack Block Kit button interactions for alert "
                    "acknowledgement, resolution, shelving and unshelving. "
                    "The request body is application/x-www-form-urlencoded "
                    "and contains a JSON-encoded payload field. "
                    "IncidentRelay verifies the raw request body using the "
                    "Slack signing secret configured on the referenced channel. "
                    "Requests older than five minutes are rejected. "
                    "This endpoint is used only by Slack channels configured "
                    "with connection_mode=http. Socket Mode interactions are "
                    "received by the separate Slack worker and do not call this "
                    "endpoint. This endpoint does not use IncidentRelay bearer "
                    "tokens."
                ),
                "operationId": "handleSlackAlertAction",
                "security": [],
                "parameters": [
                    header_param(
                        "X-Slack-Request-Timestamp",
                        (
                            "Unix timestamp included in the Slack request. "
                            "Requests older than five minutes are rejected."
                        ),
                        {
                            "type": "string",
                            "pattern": "^[0-9]+$",
                            "example": "1782123456",
                        },
                        required=True,
                    ),
                    header_param(
                        "X-Slack-Signature",
                        (
                            "Slack v0 HMAC-SHA256 signature calculated from "
                            "the raw request body, timestamp and signing secret."
                        ),
                        {
                            "type": "string",
                            "pattern": "^v0=[a-f0-9]{64}$",
                            "example": (
                                "v0="
                                "0123456789abcdef"
                                "0123456789abcdef"
                                "0123456789abcdef"
                                "0123456789abcdef"
                            ),
                        },
                        required=True,
                    ),
                ],
                "requestBody": {
                    "required": True,
                    "description": (
                        "Slack Block Kit interaction encoded as a form field."
                    ),
                    "content": {
                        "application/x-www-form-urlencoded": {
                            "schema": SLACK_ACTION_FORM_SCHEMA,
                        },
                    },
                },
                "responses": {
                    "200": response(
                        "Slack alert action processed.",
                        SLACK_ACTION_RESPONSE_SCHEMA,
                    ),
                    "400": response(
                        (
                            "Malformed form body, unsupported interaction type, "
                            "invalid action or invalid alert context."
                        ),
                        SLACK_ACTION_ERROR_SCHEMA,
                    ),
                    "403": response(
                        (
                            "Missing or invalid Slack signature, expired request, "
                            "disabled or mismatched Slack channel, unauthorized or "
                            "unmapped Slack user, or alert and channel belong to different teams."
                        ),
                        SLACK_ACTION_ERROR_SCHEMA,
                    ),
                    "404": response(
                        "Referenced IncidentRelay alert was not found.",
                        SLACK_ACTION_ERROR_SCHEMA,
                    ),
                },
            }
        },
        "/api/integrations/voice/rule-callback/{delivery_id}": {
            "post": {
                "tags": ["integrations"],
                "summary": "Handle voice provider callback",
                "description": (
                    "Receives callbacks for voice notification-rule deliveries. "
                    "The callback credential is sent in the Authorization header "
                    "(`Bearer <voice.callback_secret>`) or the "
                    "X-IncidentRelay-Callback-Secret header; it is never embedded "
                    "in the callback URL. The configured provider then normalizes "
                    "status changes and DTMF actions through provider.parse_callback()."
                ),
                "operationId": "handleVoiceProviderCallback",
                "parameters": [
                    path_param("delivery_id", "User notification delivery id."),
                    {
                        "name": "Authorization",
                        "in": "header",
                        "required": True,
                        "description": "Bearer voice callback secret.",
                        "schema": {"type": "string", "minLength": 1},
                    },
                ],
                "requestBody": json_body(
                    "Provider-specific callback payload.",
                    VOICE_CALLBACK_BODY_SCHEMA,
                ),
                "responses": {
                    "200": response(
                        "Callback processed or ignored.",
                        VOICE_CALLBACK_RESPONSE_SCHEMA,
                    ),
                    "403": response("Missing or invalid voice callback credential."),
                    "404": response("Notification delivery was not found."),
                },
            }
        },
    }

CLOUD_RU_SMN_WEBHOOK_BODY_SCHEMA = {
    "type": "object",
    "required": [
        "type", "message_id", "topic_urn", "message", "timestamp",
        "signature_version", "signature", "signing_cert_url",
    ],
    "additionalProperties": True,
    "properties": {
        "type": {
            "type": "string",
            "enum": ["Notification", "SubscriptionConfirmation", "UnsubscribeConfirmation"],
        },
        "message_id": {"type": "string", "minLength": 1},
        "topic_urn": {"type": "string", "minLength": 1},
        "subject": {"type": "string", "nullable": True},
        "message": {
            "description": "SMN message body. Cloud Eye notifications normally contain a JSON alarm object or JSON-encoded string."
        },
        "timestamp": {"type": "string", "minLength": 1},
        "signature_version": {"type": "string", "enum": ["v1", "V1"]},
        "signature": {"type": "string", "minLength": 1},
        "signing_cert_url": {"type": "string", "minLength": 1},
        "subscribe_url": {"type": "string", "nullable": True},
        "unsubscribe_url": {"type": "string", "nullable": True},
    },
}

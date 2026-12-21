from app.api.openapi.common import ERROR_SCHEMA, json_body, path_param, query_param, response
from app.notifiers.email.email_templates import (
    DEFAULT_EMAIL_HTML_TEMPLATE,
    EMAIL_HTML_TEMPLATE_MAX_LENGTH,
)
from app.notifiers.types import CHANNEL_TYPE_VALUES


SEVERITY_FILTER_SCHEMA = {
    "type": "array",
    "description": (
        "Optional channel-level alert severity filter. If empty or omitted, "
        "the channel receives all severities. Values are normalized, for example "
        "crit -> critical, warn -> warning, information -> info."
    ),
    "items": {
        "type": "string",
        "enum": ["critical", "high", "medium", "warning", "low", "info"],
    },
    "example": ["critical", "high"],
}


EMAIL_CONFIG_SCHEMA = {
    "type": "object",
    "description": (
        "Email recipient_mode: assignee (default/legacy), fallback (assignee "
        "email or configured recipient_email), or fixed (always configured "
        "recipient_email). Test emails always target the current user's profile "
        "email, independent of the recipient mode. SMTP transport is global."
    ),
    "properties": {
        "notify_on_severities": SEVERITY_FILTER_SCHEMA,
        "recipient_mode": {
            "type": "string",
            "enum": ["assignee", "fallback", "fixed"],
            "default": "assignee",
            "description": (
                "Assignee profile email (default), fallback when missing, or "
                "fixed recipient regardless of assignee."
            ),
        },
        "recipient_email": {
            "type": "string", "format": "email", "maxLength": 254,
            "description": (
                "Exactly one mailbox; required for recipient_mode=fallback or fixed. "
                "Unused with assignee mode."
            ),
        },
        "html_template": {
            "type": "string",
            "maxLength": EMAIL_HTML_TEMPLATE_MAX_LENGTH,
            "description": (
                "Optional Python-format HTML template. Leave empty to use "
                "the service default. Supported placeholders: {alert_id}, "
                "{event_type}, {title}, {message}, {severity}, {status}, "
                "{team}, {assignee}, {source}, {alert_url}."
            ),
            "example": DEFAULT_EMAIL_HTML_TEMPLATE,
        },
    },
    "additionalProperties": True,
}


CHANNEL_SCHEMA = {
    "type": "object",
    "required": ["team_id", "name", "channel_type", "config"],
    "properties": {
        "template_id": {"type": "integer", "minimum": 1, "nullable": True,
                        "description": "Reusable template in the owner team. Null selects the built-in format."},
        "team_id": {
            "type": "integer",
            "minimum": 1,
            "nullable": True,
            "description": "Owner team id.",
        },
        "name": {
            "type": "string",
            "minLength": 2,
            "maxLength": 120,
            "example": "infra-email",
        },
        "channel_type": {
            "type": "string",
            "enum": list(CHANNEL_TYPE_VALUES),
            "example": "email",
        },
        "config": {
            "type": "object",
            "description": (
                "Channel-specific notification configuration. Channels are "
                "team-level external delivery targets attached to alert routes. "
                "All channel types support notify_on_severities as an optional "
                "channel-level severity filter. Telegram requires bot_token and "
                "chat_id. MAX requires bot_token and numeric chat_id; "
                "connection_mode is polling (default) or webhook. Webhook mode "
                "requires webhook_secret (32-256 letters/digits/_/-). "
                "actions_enabled controls signed ACK/Resolve/Shelve/Unshelve buttons. "
                "comments_enabled (default false) enables two-way text comments on MAX channel posts. "
                "Slack supports webhook mode or Bot API mode. Slack "
                "Bot API actions can use connection_mode=http with a signing "
                "secret, or connection_mode=socket_mode with an xapp app token. "
                "Webhook/Discord/Teams require webhook_url. Feishu/Lark requires "
                "webhook_url and optionally accepts signing_secret. Mattermost can use "
                "webhook_url, or mode=bot_api with api_url, "
                "bot_token and channel_id for buttons and post updates. Email sends "
                "to the assignee, a configured fallback, or a fixed recipient using "
                "recipient_mode and recipient_email, and supports html_template. "
                "Voice calls and browser push are configured through profile "
                "notification rules, not channels."
            ),
            "properties": {
                "notify_on_severities": SEVERITY_FILTER_SCHEMA,
                "recipient_mode": {
                    "type": "string", "enum": ["assignee", "fallback", "fixed"],
                    "default": "assignee",
                    "description": "Email channels only; absent means assignee email.",
                },
                "recipient_email": {
                    "type": "string", "format": "email", "maxLength": 254,
                    "description": "Email channels only; required in fallback/fixed modes.",
                },
            },
            "additionalProperties": True,
            "example": {
                "html_template": "# {event_type}: {title}\n\n{message}\n",
                "notify_on_severities": ["critical", "high"],
            },
        },
        "enabled": {
            "type": "boolean",
            "default": True,
        },
    },
}


CHANNEL_CONFLICT_RESPONSE_SCHEMA = {
    "type": "object",
    "properties": {
        "error": {"type": "string", "example": "conflict"},
        "message": {
            "type": "string",
            "example": "Channel with this name already exists in this team",
        },
        "details": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "field": {"type": "string", "example": "name"},
                    "loc": {
                        "type": "array",
                        "items": {"type": "string"},
                        "example": ["name"],
                    },
                    "message": {
                        "type": "string",
                        "example": "Channel name must be unique within a team",
                    },
                    "type": {"type": "string", "example": "unique"},
                    "input": {"type": "string", "example": "cloud-mail"},
                },
            },
        },
    },
}


CHANNEL_UPDATE_SCHEMA = {
    **CHANNEL_SCHEMA,
    "required": ["name", "channel_type", "config"],
    "properties": {
        **CHANNEL_SCHEMA["properties"],
        "team_id": {
            **CHANNEL_SCHEMA["properties"]["team_id"],
            "description": (
                "Omit to keep the current team. A different team requires write "
                "access to both the channel and the destination team. Null is "
                "accepted only for an existing channel without a team; a "
                "team-owned channel cannot be detached."
            ),
        },
    },
}


EMAIL_DEFAULT_TEMPLATE_SCHEMA = {
    "type": "object",
    "properties": {
        "html_template": {
            "type": "string",
            "description": "Default email channel HTML template.",
            "example": DEFAULT_EMAIL_HTML_TEMPLATE,
        }
    },
}


CHANNEL_DELETE_RESPONSE_SCHEMA = {
    "type": "object",
    "properties": {
        "deleted": {"type": "boolean", "example": True},
        "id": {"type": "integer", "example": 1},
        "name": {"type": "string", "example": "infra-email"},
    },
}


def tags():
    """Return OpenAPI tags."""
    return [
        {
            "name": "channels",
            "description": (
                "Team-level outbound notification channels. Channels are connected "
                "to alert routes and are used to send initial notifications, "
                "reminders, escalations and resolve messages to external systems. "
                "Legacy channels without a team require editor or administrator "
                "access to their owning group for every operation. Channels "
                "without either owner are inaccessible. Token ownership bounds "
                "apply in addition to user permissions. "
                "User-level browser push, email and voice call preferences are "
                "configured with profile notification rules."
            ),
        }
    ]


def template_paths():
    team = query_param("team_id", "Owner team id.", {"type": "integer", "minimum": 1}, required=True)
    key = path_param("template_id", "Notification template id.")
    draft = {
        "type": "object",
        "required": ["team_id", "body"],
        "properties": {
            "team_id": {"type": "integer", "minimum": 1},
            "kind": {"type": "string", "enum": ["message", "json"]},
            "subject": {"type": "string"},
            "body": {"oneOf": [{"type": "string"}, {"type": "object"}, {"type": "array", "items": {}}]},
        },
    }
    definition = {
        **draft,
        "required": ["team_id", "name", "body"],
        "properties": {
            **draft["properties"],
            "name": {"type": "string", "maxLength": 120},
            "enabled": {"type": "boolean"},
            "version": {"type": "integer", "minimum": 0},
        },
    }
    item = {
        **definition,
        "properties": {
            **definition["properties"],
            "id": {"type": "integer"},
            "team_name": {"type": "string", "description": "Owner name in the cross-team list."},
            "can_edit": {"type": "boolean", "description": "Edit permission in the cross-team list."},
            "channel_types": {
                "type": "array",
                "items": {"type": "string", "enum": list(CHANNEL_TYPE_VALUES)},
            },
        },
    }
    preview = {
        **draft,
        "properties": {
            **draft["properties"],
            "event_type": {"type": "string"},
            "channel_type": {"type": "string", "enum": list(CHANNEL_TYPE_VALUES)},
            "email_recipient_mode": {"type": "string", "enum": ["assignee", "fixed", "fallback"]},
            "alert_group_id": {"type": "integer", "nullable": True},
            "channel_id": {"type": "integer", "nullable": True},
        },
    }
    errors = {
        "400": response("Invalid template or request.", ERROR_SCHEMA),
        "403": response("Access denied.", ERROR_SCHEMA),
        "404": response("Resource unavailable.", ERROR_SCHEMA),
        "409": response("Revision, name or assignment conflict.", ERROR_SCHEMA),
    }
    return {
        "/api/channels/templates": {
            "get": {
                "tags": ["channels"],
                "summary": "List reusable templates across accessible teams or filter by owner team",
                "parameters": [{**team, "required": False}],
                "responses": {"200": response("Templates.", {"type": "array", "items": item}), **errors},
            },
            "post": {
                "tags": ["channels"],
                "summary": "Create a team template",
                "requestBody": json_body("Definition.", definition),
                "responses": {"201": response("Created.", item), **errors},
            },
        },
        "/api/channels/templates/{template_id}": {
            "put": {
                "tags": ["channels"],
                "summary": "Update a shared template",
                "parameters": [key],
                "requestBody": json_body("Definition and last seen version.", definition),
                "responses": {"200": response("Updated.", item), **errors},
            },
            "delete": {
                "tags": ["channels"],
                "summary": "Delete an unused template",
                "parameters": [
                    key,
                    team,
                    query_param("version", "Last seen revision.", {"type": "integer"}, required=True),
                ],
                "responses": {"200": response("Deleted.", {"type": "object"}), **errors},
            },
        },
        "/api/channels/templates/preview": {
            "post": {
                "tags": ["channels"],
                "summary": "Preview a draft using a sample or a readable AlertGroup",
                "requestBody": json_body("Draft and optional preview source.", preview),
                "responses": {
                    "200": response(
                        "Rendered subject/body or JSON payload.",
                        {"type": "object", "properties": {"kind": {"type": "string"}, "result": {}}},
                    ),
                    **errors,
                },
            },
        },
    }


def paths():
    """Return OpenAPI paths for channel endpoints."""
    return {
        **template_paths(),
        "/api/channels/types": {
            "get": {
                "tags": ["channels"],
                "summary": "List supported channel types",
                "description": (
                    "Returns notification channel plugins supported by the service. "
                    "The list contains route-attached channel types only; voice_call "
                    "and browser_push are not channel types."
                ),
                "operationId": "listChannelTypes",
                "responses": {
                    "200": response(
                        "Supported channel types.",
                        {
                            "type": "array",
                            "items": {
                                "type": "string",
                                "enum": list(CHANNEL_TYPE_VALUES),
                            },
                        },
                    )
                },
            }
        },
        "/api/channels/email-template/default": {
            "get": {
                "tags": ["channels"],
                "summary": "Get default email HTML template",
                "description": (
                    "Returns the built-in email HTML template used when channel config "
                    "does not define html_template."
                ),
                "operationId": "getDefaultEmailTemplate",
                "responses": {
                    "200": response("Default email template.", EMAIL_DEFAULT_TEMPLATE_SCHEMA)
                },
            }
        },
        "/api/channels": {
            "get": {
                "tags": ["channels"],
                "summary": "List channels",
                "description": "Returns notification channels. Optional team_id filters channels by owner team.",
                "operationId": "listChannels",
                "parameters": [
                    query_param(
                        "team_id",
                        "Filter channels by team id.",
                        {"type": "integer", "minimum": 1},
                    )
                ],
                "responses": {
                    "200": response(
                        "List of channels.",
                        {"type": "array", "items": CHANNEL_SCHEMA},
                    )
                },
            },
            "post": {
                "tags": ["channels"],
                "summary": "Create channel",
                "description": (
                    "Creates an outbound route channel. Intake tokens belong to alert "
                    "routes, not channels. Attach channels to routes to receive alert "
                    "notifications. Voice calls and browser push are configured in "
                    "profile notification rules."
                ),
                "operationId": "createChannel",
                "requestBody": json_body("Channel properties.", CHANNEL_SCHEMA),
                "responses": {
                    "201": response("Channel created.", CHANNEL_SCHEMA),
                    "400": response("Validation error.", ERROR_SCHEMA),
                    "409": response(
                        "Channel name already exists in this team.",
                        CHANNEL_CONFLICT_RESPONSE_SCHEMA,
                    ),
                },
            },
        },
        "/api/channels/{channel_id}": {
            "get": {
                "tags": ["channels"],
                "summary": "Get channel",
                "description": "Returns one channel by id, including config.",
                "operationId": "getChannel",
                "parameters": [path_param("channel_id", "Channel id.")],
                "responses": {
                    "200": response("Channel details.", CHANNEL_SCHEMA),
                    "403": response("Access denied.", ERROR_SCHEMA),
                },
            },
            "put": {
                "tags": ["channels"],
                "summary": "Update channel",
                "description": "Updates channel name, type, enabled flag and config.",
                "operationId": "updateChannel",
                "parameters": [path_param("channel_id", "Channel id.")],
                "requestBody": json_body("Updated channel properties.", CHANNEL_UPDATE_SCHEMA),
                "responses": {
                    "200": response("Channel updated.", CHANNEL_SCHEMA),
                    "400": response("Validation error.", ERROR_SCHEMA),
                    "403": response("Access denied.", ERROR_SCHEMA),
                    "409": response(
                        "Channel name already exists in this team.",
                        CHANNEL_CONFLICT_RESPONSE_SCHEMA,
                    ),
                },
            },
            "delete": {
                "tags": ["channels"],
                "summary": "Delete channel",
                "description": "Soft-deletes a notification channel. Historical alerts are preserved.",
                "operationId": "deleteChannel",
                "parameters": [path_param("channel_id", "Channel id.")],
                "responses": {
                    "200": response("Channel deleted.", CHANNEL_DELETE_RESPONSE_SCHEMA),
                    "403": response("Access denied.", ERROR_SCHEMA),
                    "404": response("Channel not found.", ERROR_SCHEMA),
                },
            },
        },
        "/api/channels/{channel_id}/disable": {
            "post": {
                "tags": ["channels"],
                "summary": "Disable channel",
                "description": "Disables a notification channel by setting enabled=false.",
                "operationId": "disableChannel",
                "parameters": [path_param("channel_id", "Channel id.")],
                "responses": {
                    "200": response("Channel disabled.", CHANNEL_SCHEMA),
                    "403": response("Access denied.", ERROR_SCHEMA),
                },
            }
        },
        "/api/channels/{channel_id}/enable": {
            "post": {
                "tags": ["channels"],
                "summary": "Enable channel",
                "description": "Enables a previously disabled notification channel.",
                "operationId": "enableChannel",
                "parameters": [path_param("channel_id", "Channel id.")],
                "responses": {
                    "200": response("Channel enabled.", CHANNEL_SCHEMA),
                    "403": response("Access denied.", ERROR_SCHEMA),
                },
            }
        },
        "/api/channels/{channel_id}/test": {
            "post": {
                "tags": ["channels"],
                "summary": "Send test notification",
                "description": (
                    "Sends a test message through the selected channel. Email tests "
                    "are sent to the current user's profile email."
                ),
                "operationId": "testChannel",
                "parameters": [path_param("channel_id", "Channel id.")],
                "responses": {
                    "200": response("Test notification sent."),
                    "403": response("Access denied.", ERROR_SCHEMA),
                    "400": response(
                        "Test failed. The response contains the transport error.",
                        ERROR_SCHEMA,
                    ),
                },
            }
        },
    }

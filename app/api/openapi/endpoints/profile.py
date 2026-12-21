from copy import deepcopy

from app.api.schemas.roles import TEAM_ROLE_VALUES
from app.api.openapi.common import response, path_param, json_body
from app.api.openapi.endpoints.users import MAX_USER_ID_SCHEMA, USER_TEAM_MEMBERSHIP_SCHEMA
from app.services.api_token_scopes import PROFILE_TOKEN_SCOPE_OPTIONS
from app.i18n import SUPPORTED_LOCALES
from app.notifiers.types import PERSONAL_MESSENGERS
from app.ui_preferences import (
    DEFAULT_INTERFACE_DENSITY,
    DEFAULT_INTERFACE_STYLE,
    INTERFACE_DENSITIES,
    get_interface_styles,
)


ERROR_SCHEMA = {
    "type": "object",
    "properties": {
        "error": {
            "type": "string",
            "example": "Validation error",
        },
    },
}


GROUP_MEMBERSHIP_SCHEMA = {
    "type": "object",
    "properties": {
        "id": {
            "type": "integer",
            "readOnly": True,
            "description": "Group membership id.",
            "example": 12,
        },
        "group_id": {
            "type": "integer",
            "description": "Group id.",
            "example": 1,
        },
        "group_slug": {
            "type": "string",
            "description": "Group slug.",
            "example": "production",
        },
        "group_name": {
            "type": "string",
            "description": "Group display name.",
            "example": "Production",
        },
        "role": {
            "type": "string",
            "description": "User role inside the group.",
            "enum": list(TEAM_ROLE_VALUES),
            "example": "rw",
        },
        "active": {
            "type": "boolean",
            "description": "Whether this group membership is active.",
            "example": True,
        },
    },
}


PROFILE_SCHEMA = {
    "type": "object",
    "properties": {
        "color": {"type": "string", "pattern": "^#[0-9a-f]{6}$", "example": "#3b82f6"},
        "id": {
            "type": "integer",
            "readOnly": True,
            "description": "Current user id.",
            "example": 2,
        },
        "username": {
            "type": "string",
            "readOnly": True,
            "description": "Login username.",
            "example": "ivan",
        },
        "display_name": {
            "type": "string",
            "nullable": True,
            "description": "Human-readable display name.",
            "example": "Ivan",
        },
        "email": {
            "type": "string",
            "format": "email",
            "nullable": True,
            "description": "User email address.",
            "example": "ivan@example.com",
        },
        "phone": {
            "type": "string",
            "nullable": True,
            "description": "Phone number for voice or SMS integrations.",
            "example": "+77001234567",
        },
        "timezone": {
            "type": "string",
            "nullable": True,
            "description": "Preferred IANA timezone for calendar display.",
            "example": "Asia/Almaty",
        },
        "locale": {
            "type": "string",
            "nullable": True,
            "enum": list(SUPPORTED_LOCALES),
            "description": "Preferred interface language.",
            "example": "ru",
        },
        "theme": {
            "type": "string",
            "enum": ["system", "light", "dark"],
            "description": "Preferred interface color theme.",
            "example": "dark",
        },
        "interface_style": {
            "type": "string",
            "default": DEFAULT_INTERFACE_STYLE,
            "description": "Effective style for the current user and active group.",
        },
        "interface_density": {
            "type": "string",
            "enum": list(INTERFACE_DENSITIES),
            "default": DEFAULT_INTERFACE_DENSITY,
            "description": "Effective table density for this account.",
        },
        "interface_style_override": {
            "type": "string", "nullable": True, "readOnly": True,
            "description": "Saved personal preference. Null follows the active group's style.",
        },
        "shift_messengers": {"type": "array", "items": {"type": "string", "enum": list(PERSONAL_MESSENGERS)}},
        "shift_reminder_minutes": {"type": "integer", "enum": [0, 15, 30, 60, 1440]},
        "max_user_id": {**MAX_USER_ID_SCHEMA, "readOnly": True},
        "max_user_verified": {"type": "boolean", "readOnly": True},
        "telegram_user_id": {
            "type": "string",
            "nullable": True,
            "description": "Telegram user ID used for direct notifications.",
            "example": "123456789",
        },
        "slack_user_id": {
            "type": "string",
            "nullable": True,
            "description": (
                "Slack user ID used to attribute interactive Slack "
                "ACK/Resolve actions to an IncidentRelay user."
            ),
            "example": "U012ABCDEF",
        },
        "mattermost_user_id": {
            "type": "string",
            "nullable": True,
            "description": (
                "Mattermost user id. Used to map Mattermost interactive "
                "button clicks to an IncidentRelay user."
            ),
            "example": "9x8y7z6abc",
        },
        "active": {
            "type": "boolean",
            "readOnly": True,
            "description": "Whether the current user account is active.",
            "example": True,
        },
        "is_admin": {
            "type": "boolean",
            "readOnly": True,
            "description": "Whether the current user has global admin permissions.",
            "example": False,
        },
        "active_group_id": {
            "type": "integer",
            "nullable": True,
            "description": "Currently selected group scope.",
            "example": 1,
        },
        "active_group_slug": {
            "type": "string",
            "nullable": True,
            "description": "Slug of the currently selected group scope.",
            "example": "production",
        },
        "groups": {
            "type": "array",
            "description": "Groups available to the current user.",
            "items": GROUP_MEMBERSHIP_SCHEMA,
        },
        "teams": {
            "type": "array",
            "readOnly": True,
            "description": (
                "The user's active team memberships across groups, subject to token bounds. "
                "Deleted teams and groups are excluded. Disabled teams are included with active=false. "
                "The selected active group does not restrict this list; administrative access alone "
                "is not membership."
            ),
            "items": USER_TEAM_MEMBERSHIP_SCHEMA,
        },
        "available_token_scopes": {
            "type": "array",
            "readOnly": True,
            "description": (
                "Personal API token scopes selectable by the current user. "
                "Wildcard is returned for global admins only."
            ),
            "items": {
                "type": "string",
                "enum": list(PROFILE_TOKEN_SCOPE_OPTIONS),
            },
        },
    },
}


PROFILE_UPDATE_SCHEMA = {
    "type": "object",
    "properties": {
        "color": {
            "type": "string",
            "nullable": True,
            "minLength": 7,
            "maxLength": 7,
            "pattern": "^#[0-9a-fA-F]{6}$",
            "description": (
                "Personal RGB color. Null restores the automatic color; "
                "manual choices may match other users."
            ),
        },
        "display_name": {
            "type": "string",
            "nullable": True,
            "example": "Ivan",
        },
        "email": {
            "type": "string",
            "format": "email",
            "nullable": True,
            "example": "ivan@example.com",
        },
        "phone": {
            "type": "string",
            "nullable": True,
            "example": "+77001234567",
        },
        "timezone": {
            "type": "string",
            "nullable": True,
            "example": "Asia/Almaty",
        },
        "locale": {
            "type": "string",
            "nullable": True,
            "enum": list(SUPPORTED_LOCALES),
            "example": "ru",
        },
        "theme": {
            "type": "string",
            "enum": ["system", "light", "dark"],
            "example": "dark",
        },
        "interface_density": {
            "type": "string",
            "nullable": True,
            "enum": [*INTERFACE_DENSITIES, None],
            "description": "Omit to keep the current density. Null resets to normal.",
        },
        "interface_style": {
            "type": "string",
            "nullable": True,
            "description": "Set a personal style. Null follows the active group's style.",
        },
        "shift_messengers": {"type": "array", "items": {"type": "string", "enum": list(PERSONAL_MESSENGERS)}},
        "shift_reminder_minutes": {"type": "integer", "enum": [0, 15, 30, 60, 1440]},
        "telegram_user_id": {
            "type": "string",
            "nullable": True,
            "example": "123456789",
        },
        "slack_user_id": {
            "type": "string",
            "nullable": True,
            "example": "U012ABCDEF",
        },
        "mattermost_user_id": {
            "type": "string",
            "nullable": True,
            "example": "9x8y7z6abc",
        },
    },
}


CHANGE_PASSWORD_SCHEMA = {
    "type": "object",
    "required": ["old_password", "new_password"],
    "properties": {
        "old_password": {
            "type": "string",
            "minLength": 1,
            "maxLength": 256,
            "writeOnly": True,
            "description": "Current password.",
            "example": "old-password",
        },
        "new_password": {
            "type": "string",
            "minLength": 8,
            "maxLength": 256,
            "writeOnly": True,
            "description": "New password. Minimum length is 8 characters.",
            "example": "new-secure-password",
        },
    },
}


ACTIVE_GROUP_SCHEMA = {
    "type": "object",
    "properties": {
        "group_id": {
            "type": "integer",
            "nullable": True,
            "description": (
                "Group id to use as current UI/API scope. "
                "Use null to clear active group and show all accessible groups."
            ),
            "example": 1,
        },
    },
}


PROFILE_TOKEN_SCHEMA = {
    "type": "object",
    "properties": {
        "id": {
            "type": "integer",
            "readOnly": True,
            "description": "Personal API token id.",
            "example": 10,
        },
        "name": {
            "type": "string",
            "description": "Token display name.",
            "example": "terraform-token",
        },
        "token_prefix": {
            "type": "string",
            "description": (
                "Safe token prefix used for identification. "
                "The full token is returned only once during creation."
            ),
            "example": "ir_abc12345",
        },
        "scopes": {
            "type": "array",
            "description": "Token scopes. Multiple granular scopes can be combined.",
            "items": {
                "type": "string",
                "enum": list(PROFILE_TOKEN_SCOPE_OPTIONS),
            },
            "example": [
                "alerts:read",
                "services:read",
                "incidents:read",
                "teams:read",
            ],
        },
        "group_id": {
            "type": "integer",
            "nullable": True,
            "description": "Optional group limit.",
            "example": 1,
        },
        "group_slug": {
            "type": "string",
            "nullable": True,
            "description": "Optional group slug.",
            "example": "production",
        },
        "group_name": {
            "type": "string",
            "nullable": True,
            "description": "Optional group display name.",
            "example": "Production",
        },
        "team_id": {
            "type": "integer",
            "nullable": True,
            "description": "Optional team limit.",
            "example": None,
        },
        "team_slug": {
            "type": "string",
            "nullable": True,
            "description": "Optional team slug.",
            "example": None,
        },
        "active": {
            "type": "boolean",
            "description": "Whether the token is active.",
            "example": True,
        },
        "expired": {
            "type": "boolean",
            "description": "Whether the token is expired.",
            "example": False,
        },
        "created_at": {
            "type": "string",
            "format": "date-time",
            "nullable": True,
            "description": "Token creation timestamp.",
            "example": "2026-05-01T10:00:00",
        },
        "expires_at": {
            "type": "string",
            "format": "date-time",
            "nullable": True,
            "description": "Token expiration timestamp. Null means no expiration.",
            "example": "2026-06-01T10:00:00",
        },
        "last_used_at": {
            "type": "string",
            "format": "date-time",
            "nullable": True,
            "description": "Last successful token usage timestamp.",
            "example": "2026-05-01T11:30:00",
        },
    },
}


PROFILE_TOKEN_CREATE_SCHEMA = {
    "type": "object",
    "properties": {
        "name": {
            "type": "string",
            "minLength": 1,
            "maxLength": 255,
            "default": "personal-api-token",
            "description": "Token display name.",
            "example": "terraform-token",
        },
        "group_id": {
            "type": "integer",
            "nullable": True,
            "description": (
                "Optional group limit. The current user must have access "
                "to this group."
            ),
            "example": 1,
        },
        "scopes": {
            "type": "array",
            "description": (
                "One or more token scopes. Prefer granular entity scopes; "
                "resources:read/write are legacy aggregate scopes."
            ),
            "items": {
                "type": "string",
                "enum": list(PROFILE_TOKEN_SCOPE_OPTIONS),
            },
            "default": ["alerts:read"],
            "example": [
                "alerts:read",
                "services:read",
                "incidents:read",
                "teams:read",
            ],
        },
        "days": {
            "type": "integer",
            "minimum": 0,
            "default": 0,
            "maximum": 365,
            "description": "Token lifetime in days. Use 0 for a non-expiring token.",
            "example": 30,
        },
    },
}


PROFILE_TOKEN_CREATE_RESPONSE_SCHEMA = {
    "allOf": [
        PROFILE_TOKEN_SCHEMA,
        {
            "type": "object",
            "properties": {
                "token": {
                    "type": "string",
                    "description": (
                        "Full token value. Returned only once during creation. "
                        "It is not available through the token list endpoint."
                    ),
                    "example": "ir_full_raw_token_value",
                },
            },
        },
    ],
}


def tags():
    """
    Return OpenAPI tags for profile endpoints.
    """
    return [
        {
            "name": "profile",
            "description": (
                "Current user profile, active group, password management "
                "and personal API tokens."
            ),
        }
    ]


def paths():
    """
    Return OpenAPI path definitions for profile endpoints.
    """
    styles = list(get_interface_styles())
    profile_schema = deepcopy(PROFILE_SCHEMA)
    update_schema = deepcopy(PROFILE_UPDATE_SCHEMA)
    profile_schema["properties"]["interface_style"]["enum"] = styles
    update_schema["properties"]["interface_style"]["enum"] = [*styles, None]
    return {
        "/api/profile": {
            "get": {
                "tags": ["profile"],
                "summary": "Get current user profile",
                "description": (
                    "Returns current user profile with contact fields, messenger ids, "
                    "active group and group memberships."
                ),
                "operationId": "getProfile",
                "security": [{"bearerAuth": []}],
                "responses": {
                    "200": response("Current user profile.", profile_schema),
                    "401": response("Valid JWT token is required.", ERROR_SCHEMA),
                },
            },
            "put": {
                "tags": ["profile"],
                "summary": "Update current user profile",
                "description": (
                    "Updates editable profile fields for the current user. "
                    "Username, active state and admin flag cannot be changed here."
                ),
                "operationId": "updateProfile",
                "security": [{"bearerAuth": []}],
                "requestBody": json_body(
                    "Editable profile fields.",
                    update_schema,
                ),
                "responses": {
                    "200": response("Updated current user profile.", profile_schema),
                    "400": response("Validation error.", ERROR_SCHEMA),
                    "401": response("Valid JWT token is required.", ERROR_SCHEMA),
                },
            },
        },
        "/api/profile/max-link": {
            "post": {
                "tags": ["profile"],
                "summary": "Create a single-use MAX account linking command",
                "description": (
                    "Requires profile:write for API tokens. Send the returned "
                    "command privately to the MAX bot within ten minutes."
                ),
                "operationId": "createMaxLinkCode",
                "security": [{"bearerAuth": []}],
                "responses": {
                    "200": response(
                        "Linking command. Do not log or share it.",
                        {
                            "type": "object",
                            "properties": {
                                "command": {"type": "string"},
                                "expires_in": {"type": "integer", "example": 600},
                            },
                        },
                    ),
                    "401": response("Authentication required.", ERROR_SCHEMA),
                    "403": response("Insufficient scope.", ERROR_SCHEMA),
                },
            },
            "delete": {
                "tags": ["profile"],
                "summary": "Unlink the current MAX account and revoke pending link codes",
                "operationId": "unlinkMaxAccount",
                "security": [{"bearerAuth": []}],
                "responses": {
                    "200": response("Account unlinked."),
                    "401": response("Authentication required.", ERROR_SCHEMA),
                },
            },
        },
        "/api/profile/change-password": {
            "post": {
                "tags": ["profile"],
                "summary": "Change current user password",
                "description": (
                    "Changes the current user's local password. "
                    "The old password must be valid."
                ),
                "operationId": "changeProfilePassword",
                "security": [{"bearerAuth": []}],
                "requestBody": json_body(
                    "Old and new password.",
                    CHANGE_PASSWORD_SCHEMA,
                ),
                "responses": {
                    "200": response(
                        "Password changed.",
                        {
                            "type": "object",
                            "properties": {
                                "status": {
                                    "type": "string",
                                    "example": "password_changed",
                                },
                            },
                        },
                    ),
                    "400": response(
                        "Validation error or invalid old password.",
                        ERROR_SCHEMA,
                    ),
                    "401": response("Valid JWT token is required.", ERROR_SCHEMA),
                },
            },
        },
        "/api/profile/active-group": {
            "post": {
                "tags": ["profile"],
                "summary": "Set active group",
                "description": (
                    "Sets the current user's active group scope. "
                    "Use group_id=null to clear the active group and show all "
                    "groups available to the user."
                ),
                "operationId": "setProfileActiveGroup",
                "security": [{"bearerAuth": []}],
                "requestBody": json_body(
                    "Active group selection.",
                    ACTIVE_GROUP_SCHEMA,
                ),
                "responses": {
                    "200": response("Updated current user profile.", profile_schema),
                    "400": response("Validation error.", ERROR_SCHEMA),
                    "403": response("Selected group is not accessible.", ERROR_SCHEMA),
                    "401": response("Valid JWT token is required.", ERROR_SCHEMA),
                },
            },
        },
        "/api/profile/tokens": {
            "get": {
                "tags": ["profile"],
                "summary": "List personal API tokens",
                "description": (
                    "Returns metadata for personal API tokens owned by the current user. "
                    "Token hashes and full raw token values are never returned."
                ),
                "operationId": "listProfileTokens",
                "security": [{"bearerAuth": []}],
                "responses": {
                    "200": response(
                        "Personal API token metadata.",
                        {
                            "type": "array",
                            "items": PROFILE_TOKEN_SCHEMA,
                        },
                    ),
                    "401": response("Valid JWT token is required.", ERROR_SCHEMA),
                },
            },
            "post": {
                "tags": ["profile"],
                "summary": "Create personal API token",
                "description": (
                    "Creates a personal API token for the current user. "
                    "The full token value is returned only once in this response."
                ),
                "operationId": "createProfileToken",
                "security": [{"bearerAuth": []}],
                "requestBody": json_body(
                    "Token creation properties.",
                    PROFILE_TOKEN_CREATE_SCHEMA,
                ),
                "responses": {
                    "201": response(
                        "Personal API token created.",
                        PROFILE_TOKEN_CREATE_RESPONSE_SCHEMA,
                    ),
                    "400": response("Validation error.", ERROR_SCHEMA),
                    "403": response("Selected group is not accessible.", ERROR_SCHEMA),
                    "401": response("Valid JWT token is required.", ERROR_SCHEMA),
                },
            },
        },
        "/api/profile/tokens/{token_id}": {
            "delete": {
                "tags": ["profile"],
                "summary": "Revoke personal API token",
                "description": (
                    "Revokes a personal API token owned by the current user. "
                    "The token becomes inactive and is soft-deleted."
                ),
                "operationId": "revokeProfileToken",
                "security": [{"bearerAuth": []}],
                "parameters": [
                    path_param("token_id", "Personal API token id."),
                ],
                "responses": {
                    "200": response(
                        "Personal API token revoked.",
                        {
                            "type": "object",
                            "properties": {
                                "revoked": {
                                    "type": "boolean",
                                    "example": True,
                                },
                                "id": {
                                    "type": "integer",
                                    "example": 10,
                                },
                            },
                        },
                    ),
                    "404": response("Token not found.", ERROR_SCHEMA),
                    "401": response("Valid JWT token is required.", ERROR_SCHEMA),
                },
            },
        },
    }

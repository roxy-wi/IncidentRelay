"""Manage shared notification templates and preview drafts without sending."""

from types import SimpleNamespace

from flask import Blueprint, jsonify, request

from app.api.schemas.channels import NotificationTemplateInput, NotificationTemplatePreview
from app.modules.db.models import AlertGroup, NotificationChannel, NotificationTemplate, Team
from app.notifiers.email.recipients import resolve_email_channel_recipient
from app.notifiers.types import template_channel_types
from app.services.authorization import current_authorization, token_allows_operation
from app.services.notifications.template_context import (
    email_recipient_context,
    notification_context,
    sample_context,
)
from app.services.notifications.template_management import TemplateConflict, change_template
from app.services.notifications.templates import RenderedMessage, render_definition, validate_definition
from app.services.rbac import (
    can_read_team,
    current_user,
    get_allowed_team_or_group_resource_ids,
    require_team_or_group_resource_access,
)
from app.services.validation import make_error_response, validate_body

notification_templates_bp = Blueprint("notification_templates", __name__)


def _data(template):
    result = {
        key: getattr(template, key)
        for key in (
            "id",
            "team_id",
            "name",
            "enabled",
            "kind",
            "subject",
            "body",
            "version",
        )
    }
    result["channel_types"] = template_channel_types(template.kind)
    return result


@notification_templates_bp.get("")
def list_templates():
    rows = NotificationTemplate.select().order_by(NotificationTemplate.name, NotificationTemplate.id)
    if "team_id" in request.args:
        team_id = request.args.get("team_id", type=int)
        if team_id is None or team_id < 1:
            return make_error_response("invalid_team", "A positive team_id is required", 400)
        error = require_team_or_group_resource_access(team_id)
        if error:
            return error
        return jsonify([_data(row) for row in rows.where(NotificationTemplate.team == team_id)])

    team_ids = get_allowed_team_or_group_resource_ids(use_active_group=False)
    token = current_authorization().token
    writable = set()
    if not token or token_allows_operation(token, ["channels:write"]):
        writable = set(get_allowed_team_or_group_resource_ids(write_required=True, use_active_group=False))
    rows = rows.select(NotificationTemplate, Team.id, Team.name).join(Team).where(Team.id.in_(team_ids))
    return jsonify([
        {**_data(row), "team_name": row.team.name, "can_edit": row.team_id in writable} for row in rows
    ])


@notification_templates_bp.post("")
@notification_templates_bp.route("/<int:template_id>", methods=["PUT", "DELETE"])
def templates(template_id=None):
    draft = None
    if request.method in {"POST", "PUT"}:
        draft, error = validate_body(NotificationTemplateInput)
        if error:
            return error
        team_id, version = draft.team_id, draft.version
    else:
        team_id = request.args.get("team_id", type=int)
        version = request.args.get("version", type=int)
    if team_id is None or team_id < 1:
        return make_error_response("invalid_team", "A positive team_id is required", 400)
    if request.method == "DELETE" and (version is None or version < 1):
        return make_error_response("invalid_version", "The current template version is required", 400)
    error = require_team_or_group_resource_access(team_id, write_required=True)
    if error:
        return error
    try:
        template = change_template(team_id, template_id=template_id, version=version, draft=draft)
    except PermissionError as exc:
        return make_error_response("forbidden", str(exc), 403)
    except LookupError as exc:
        return make_error_response("not_found", str(exc), 404)
    except TemplateConflict as exc:
        return make_error_response("conflict", str(exc), 409)
    except ValueError as exc:
        return make_error_response("invalid_template", str(exc), 400)
    if request.method == "DELETE":
        return jsonify({"deleted": True})
    return jsonify(_data(template)), 201 if template_id is None else 200


@notification_templates_bp.post("/preview")
def preview():
    draft, error = validate_body(NotificationTemplatePreview)
    if error:
        return error
    error = require_team_or_group_resource_access(draft.team_id, write_required=True)
    if error:
        return error
    channel = None
    if draft.channel_id:
        channel = NotificationChannel.get_or_none(id=draft.channel_id, team=draft.team_id, deleted=False)
        if not channel:
            return make_error_response("not_found", "Channel is unavailable", 404)
    try:
        validate_definition(draft.kind, draft.subject, draft.body)
        if draft.alert_group_id:
            token = current_authorization().token
            if not can_read_team(current_user(), draft.team_id) or (
                token and not token_allows_operation(token, ["alerts:read"])
            ):
                return make_error_response("forbidden", "Alert read access is required", 403)
            group = AlertGroup.get_or_none(id=draft.alert_group_id, team=draft.team_id)
            if not group:
                return make_error_response("not_found", "AlertGroup is unavailable", 404)
            assignee = group.assignee
            context = notification_context(
                group,
                draft.event_type,
                include_incident=not token or token_allows_operation(token, ["incidents:read"]),
            )
        else:
            context = sample_context(draft.event_type)
            assignee = SimpleNamespace(**context["assignee"], email="oncall@example.org")
        if (
            draft.kind == "message"
            and (draft.channel_type or getattr(channel, "channel_type", None)) == "email"
        ):
            config = dict(channel.config or {}) if channel and channel.channel_type == "email" else {}
            if draft.email_recipient_mode:
                config = {
                    "recipient_mode": draft.email_recipient_mode,
                    "recipient_email": "preview@example.org",
                }
            try:
                _, source = resolve_email_channel_recipient(config, getattr(assignee, "email", None))
            except RuntimeError:
                return make_error_response("recipient_unavailable", "No eligible email recipient", 400)
            context["recipient"] = email_recipient_context(source, assignee)
        result = render_definition(draft.kind, draft.subject, draft.body, context)
    except ValueError as exc:
        return make_error_response("invalid_template", str(exc), 400)
    return jsonify(
        {"kind": draft.kind, "result": {"subject": result.subject, "body": result.body} if isinstance(result, RenderedMessage) else result}
    )

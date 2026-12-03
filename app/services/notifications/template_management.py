"""Team ownership, revisions and channel compatibility for notification templates."""

from contextlib import contextmanager

from peewee import IntegrityError

from app.modules.db.models import NotificationChannel, NotificationTemplate, Team, User
from app.modules.db.transactions import lock_row, write_transaction
from app.notifiers.types import template_channel_types
from app.services.audit import record_audit
from app.services.authorization import refresh_authority
from app.services.notifications.templates import validate_definition
from app.services.rbac import can_access_team_or_group_resource, can_write_group


class TemplateConflict(ValueError):
    """The stored revision or an existing assignment prevents the requested change."""


class TemplateUnavailable(ValueError):
    """The template cannot be selected by this channel."""


@contextmanager
def channel_assignment(template_id, team_id, channel_type, existing=None):
    """Serialize assignment with disabling/deleting the template and changing channel ownership."""
    with write_transaction():
        auth = refresh_authority(lock=True)
        actor = auth.user
        if team_id and not can_access_team_or_group_resource(actor, team_id, write_required=True):
            raise PermissionError("Team write access is required")
        if template_id is not None:
            template = lock_row(
                NotificationTemplate.select().where(
                    NotificationTemplate.id == template_id,
                    NotificationTemplate.team == team_id,
                )
            )
            already_assigned = existing and not existing.deleted and existing.template_id == template_id
            if not template or (not template.enabled and not already_assigned):
                raise TemplateUnavailable("Template is unavailable for this team")
            if channel_type not in template_channel_types(template.kind):
                raise TemplateUnavailable("This channel does not support the template's output kind")
        if existing:
            row = lock_row(NotificationChannel.select().where(NotificationChannel.id == existing.id))
            if not row or (row.team_id, row.group_id, row.template_id, row.deleted, row.channel_type, row.config) != (
                existing.team_id,
                existing.group_id,
                existing.template_id,
                existing.deleted,
                existing.channel_type,
                existing.config,
            ):
                raise TemplateConflict("The channel changed. Reload it before saving.")
            if row.team_id:
                allowed = can_access_team_or_group_resource(actor, row.team_id, write_required=True)
            else:
                allowed = row.group_id and can_write_group(actor, row.group_id)
            if not allowed:
                raise PermissionError("Channel write access is required")
        yield


def change_template(team_id, *, template_id=None, version, draft=None):
    """Apply a versioned template change together with its audit entry."""
    if draft:
        validate_definition(draft.kind, draft.subject, draft.body)
    with write_transaction():
        auth = refresh_authority(lock=True)
        actor = User.get_or_none(id=getattr(auth.user, "id", None), active=True, deleted=False)
        if not can_access_team_or_group_resource(actor, team_id, write_required=True):
            raise PermissionError("Team write access is required")
        if not Team.select(Team.id).where(Team.id == team_id, Team.deleted == False).exists():  # noqa: E712
            raise LookupError("Team is unavailable")
        if template_id is None:
            template = NotificationTemplate(team=team_id, kind=draft.kind, version=0)
        else:
            template = lock_row(
                NotificationTemplate.select().where(
                    NotificationTemplate.id == template_id,
                    NotificationTemplate.team == team_id,
                )
            )
            if template is None:
                raise LookupError("Template is unavailable")
        if version != template.version:
            raise TemplateConflict("The template changed. Reload it before saving.")
        if draft:
            if template.kind != draft.kind:
                raise ValueError("Create a new template to change its output kind")
            template.name, template.enabled = draft.name, draft.enabled
            template.subject, template.body = draft.subject, draft.body
            template.version += 1
            try:
                template.save(force_insert=template_id is None)
            except IntegrityError as exc:
                raise TemplateConflict("A template with this name already exists in this team") from exc
            action = "update" if template_id else "create"
        else:
            assigned = NotificationChannel.template == template.id
            if NotificationChannel.select().where(assigned, NotificationChannel.deleted == False).exists():  # noqa: E712
                raise TemplateConflict("Unassign this template from its channels before deleting it")
            NotificationChannel.update(template=None).where(assigned, NotificationChannel.deleted == True).execute()  # noqa: E712
            template.delete_instance()
            action = "delete"
        record_audit(
            f"notification_template.{action}",
            "notification_template",
            template.id,
            team_id=team_id,
            user_id=actor.id,
            api_token_id=getattr(auth.token, "id", None),
            data={"kind": template.kind, "version": template.version},
        )
        return template

"""Read installation-wide settings and audit authorized partial updates."""

from app.api.schemas.system_settings import SystemSettingsUpdate
from app.modules.db.models import NotificationChannel, SystemSettings, User
from app.modules.db.system_settings_repo import get_settings as get_settings
from app.modules.db.transactions import lock_row, write_transaction
from app.services.notifications.personal import channel_key, usable_channel
from app.services.audit import record_audit
from app.services.admin_tokens import lock_admin_api_token
from app.services.rbac import current_api_token


class SystemSettingsAccessDenied(PermissionError):
    """The actor is no longer an active global administrator."""


class InvalidPersonalChannel(ValueError):
    """Selected channel is disabled or cannot deliver direct messages."""


class InvalidRetryWindow(ValueError):
    """The base delay exceeds the maximum delay in the resulting settings."""


def update_settings(payload: SystemSettingsUpdate, *, actor_id: int) -> SystemSettings:
    """Recheck the actor under lock and commit the changes and audit together."""
    with write_transaction():
        actor = lock_row(User.select().where(User.id == actor_id))
        if actor is None or not actor.active or actor.deleted or not actor.is_admin:
            raise SystemSettingsAccessDenied()
        try:
            lock_admin_api_token(actor_id, "system-settings:write")
        except PermissionError as error:
            raise SystemSettingsAccessDenied() from error
        row = lock_row(SystemSettings.select().where(SystemSettings.id == 1))
        if row is None:
            raise RuntimeError("System settings are missing; run database migrations")
        changes = {}
        fields = payload.model_dump(exclude_unset=True)
        saved_keys = dict(row.personal_channel_keys or {})
        keys = dict(saved_keys)
        if "personal_channels" in fields:
            selected = dict(row.personal_channels or {})
            for method, channel_id in fields["personal_channels"].items():
                if channel_id:
                    channel = lock_row(NotificationChannel.select().where(NotificationChannel.id == channel_id))
                    if not usable_channel(channel, method):
                        raise InvalidPersonalChannel(f"Select an enabled {method} bot channel")
                    selected[method] = channel.id
                    keys[method] = channel_key(channel)
                else:
                    selected.pop(method, None)
                    keys.pop(method, None)
            fields["personal_channels"] = selected
        for name, after in fields.items():
            before = getattr(row, name)
            if before != after:
                changes[name] = {"before": before, "after": after}
                setattr(row, name, after)
        if row.change_worker_retry_base_seconds > row.change_worker_retry_max_seconds:
            raise InvalidRetryWindow("Base retry delay must not exceed the maximum retry delay")
        if changes or keys != saved_keys:
            row.personal_channel_keys = keys
            row.save(only=[SystemSettings.personal_channel_keys, *(getattr(SystemSettings, name) for name in changes)])
            record_audit(
                "system_settings.updated",
                object_type="system_settings",
                object_id=row.id,
                user_id=actor_id,
                api_token_id=getattr(current_api_token(), "id", None),
                data={"changes": changes},
            )
        return row

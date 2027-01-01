"""Route and channel mutations, including associated heartbeat lifecycles.

This service owns the operation and its transaction; repositories must not
import it. HTTP, worker and import callers use these entry points.
"""

from app.modules.common import utc_now
from app.modules.db import routes_repo
from app.modules.db.models import (
    Alert,
    AlertGroup,
    AlertRoute,
    AlertRouteChannel,
    Heartbeat,
    MaintenanceWindowScope,
    NotificationChannel,
    ServiceMatchRule,
)
from app.modules.db.transactions import lock_row, write_transaction
from app.modules.token_hashing import hash_token
from app.services import heartbeat_management
from app.services.audit import write_audit
from app.services.authorization import AccessDenied, authorize_team, current_authorization, refresh_authority


def soft_delete_route(route_id):
    """Soft-delete a route and stop route-owned active configuration."""
    from app.modules.db.soft_delete_hardening import cancel_pending_orchestration_work

    with write_transaction():
        route = routes_repo.lock_route(route_id)
        now = utc_now()
        # Cancel before detaching AlertGroup.route so global/service
        # orchestration work can still be matched through the alert group.
        cancel_pending_orchestration_work(
            route_id=route.id,
            now=now,
            reason="route_deleted",
        )

        # Active incidents must not start using a newly restored route later.
        Alert.update(route=None).where(
            (Alert.route == route.id) & (Alert.status != "resolved")
        ).execute()
        AlertGroup.update(route=None, updated_at=now).where(
            (AlertGroup.route == route.id)
            & (~AlertGroup.status.in_(("resolved", "merged")))
        ).execute()

        for heartbeat in list(
            Heartbeat.select().where(
                (Heartbeat.route == route.id) & (Heartbeat.deleted == False)  # noqa: E712
            )
        ):
            heartbeat_management.soft_delete_heartbeat(heartbeat)

        ServiceMatchRule.update(
            enabled=False,
            deleted=True,
            deleted_at=now,
            updated_at=now,
        ).where(
            (ServiceMatchRule.route == route.id) & (ServiceMatchRule.deleted == False)  # noqa: E712
        ).execute()
        MaintenanceWindowScope.delete().where(
            MaintenanceWindowScope.route == route.id
        ).execute()
        AlertRouteChannel.delete().where(AlertRouteChannel.route == route.id).execute()

        route.enabled = False
        route.deleted = True
        route.deleted_at = now
        # Never let an old intake credential come back through an accidental
        # row restore. Explicit route restoration must provide a new token.
        route.intake_token_prefix = None
        route.intake_token_hash = None
        route.save()

    return route


def mask_route_integration_config(config):
    """Mask provider-specific secrets before audit/API output."""
    config = dict(config or {})

    sentry = dict(config.get("sentry") or {})
    if sentry.get("webhook_secret"):
        sentry["webhook_secret"] = "***"

    if sentry:
        config["sentry"] = sentry

    return config


def clean_route_config_string(value):
    """Normalize optional route integration config string values."""
    if value is None:
        return None

    value = str(value).strip()

    if not value:
        return None

    return value


def clean_sentry_base_url(value):
    """Normalize optional Sentry base URL."""
    value = clean_route_config_string(value)

    if not value:
        return None

    return value.rstrip("/")


def build_route_integration_config(payload, current_route=None):
    """Build provider-specific route integration config."""
    incoming = payload.integration_config or {}

    if payload.source == "sentry":
        incoming_sentry = dict(
            incoming.get("sentry") or {}
        )

        current_config = (
            current_route.integration_config or {}
            if current_route else {}
        )
        current_sentry = dict(
            current_config.get("sentry") or {}
        )

        new_secret = str(
            incoming_sentry.get("webhook_secret") or ""
        ).strip()
        current_secret = current_sentry.get(
            "webhook_secret"
        )

        secret = new_secret or current_secret

        base_url = clean_sentry_base_url(
            incoming_sentry.get("base_url")
        )

        organization_slug = clean_route_config_string(
            incoming_sentry.get("organization_slug")
        )

        sentry_config = {}

        if secret:
            sentry_config["webhook_secret"] = secret

        if base_url:
            sentry_config["base_url"] = base_url

        if organization_slug:
            sentry_config["organization_slug"] = organization_slug

        return {
            "sentry": sentry_config,
        }

    if payload.source == "cloud_ru":
        incoming_cloud_ru = dict(incoming.get("cloud_ru") or {})
        topic_urn = str(incoming_cloud_ru.get("topic_urn") or "").strip()
        return {
            "cloud_ru": {
                "topic_urn": topic_urn,
            },
        }

    if payload.source == "aws_sns":
        incoming_aws_sns = dict(
            incoming.get("aws_sns") or {}
        )

        topic_arn = str(
            incoming_aws_sns.get("topic_arn") or ""
        ).strip()

        return {
            "aws_sns": {
                "topic_arn": topic_arn,
            },
        }

    return {}


class RouteNameConflict(ValueError):
    """The requested route name is already in use."""


def _require_resource_write(team_id):
    """Keep the group-editor permission as well as team management rights."""
    if not authorize_team(current_authorization().user, team_id, "resource_write"):
        raise AccessDenied("Route access denied")


def _lock_route_for_write(route_id):
    """Refresh credentials before locking the route and checking its current owner."""
    refresh_authority(lock=True)
    route = routes_repo.lock_route(route_id)
    _require_resource_write(route.team_id)
    return route


def _lock_channels(team_id, channel_ids):
    """Recheck the prevalidated channels under lock in a stable order."""
    for channel_id in sorted(set(channel_ids)):
        channel = lock_row(NotificationChannel.select().where(
            NotificationChannel.id == channel_id,
            NotificationChannel.team == team_id,
            NotificationChannel.deleted == False,
        ))
        if channel is None:
            raise AccessDenied("Channel access denied")


def _replace_and_audit(route, payload, action):
    """Write all links and the redacted audit record in the caller's transaction."""
    routes_repo.replace_route_channels(route.id, payload.channel_ids)
    data = payload.model_dump()
    if "integration_config" in data:
        data["integration_config"] = mask_route_integration_config(route.integration_config)
    if action in ("route.create", "route.restore"):
        data["intake_token"] = "***"
    write_audit(action, object_type="route", object_id=route.id, team_id=route.team_id, data=data)


def create_or_restore_route(payload, matcher_preset, raw_token):
    """Publish a new or restored route only with its complete channel set."""
    with write_transaction():
        refresh_authority(lock=True)
        _require_resource_write(payload.team_id)
        existing = routes_repo.get_route_by_team_and_name(payload.team_id, payload.name, lock=True)
        if existing and not existing.deleted:
            raise RouteNameConflict
        _lock_channels(payload.team_id, payload.channel_ids)
        values = dict(
            team_id=payload.team_id,
            name=payload.name,
            source=payload.source,
            rotation_id=payload.rotation_id,
            escalation_policy_id=payload.escalation_policy_id,
            matcher_preset_id=matcher_preset.id if matcher_preset else None,
            matchers=payload.matchers,
            group_by=payload.group_by,
            enabled=payload.enabled,
            intake_token_prefix=raw_token[:12],
            intake_token_hash=hash_token(raw_token),
            service_id=payload.service_id,
            integration_config=build_route_integration_config(payload),
            notification_channel_mode=payload.notification_channel_mode,
        )
        if existing:
            route = routes_repo.restore_route(existing.id, **values)
        else:
            route = routes_repo.create_route(**values)
        _replace_and_audit(route, payload, "route.restore" if existing else "route.create")
        return route, existing is not None


def update_route(route_id, payload, matcher_preset):
    """Change route settings, channel links and audit as one write."""
    with write_transaction():
        current = _lock_route_for_write(route_id)
        if payload.team_id != current.team_id:
            _require_resource_write(payload.team_id)
        if routes_repo.get_route_by_team_and_name(payload.team_id, payload.name, exclude_route_id=route_id):
            raise RouteNameConflict
        _lock_channels(payload.team_id, payload.channel_ids)
        route = routes_repo.update_route(route_id, {
            "team": payload.team_id,
            "name": payload.name,
            "source": payload.source,
            "rotation": payload.rotation_id,
            "escalation_policy": payload.escalation_policy_id,
            "matcher_preset": matcher_preset.id if matcher_preset else None,
            "matchers": payload.matchers,
            "group_by": payload.group_by,
            "enabled": payload.enabled,
            "service": payload.service_id,
            "integration_config": build_route_integration_config(payload, current_route=current),
            "notification_channel_mode": payload.notification_channel_mode,
        })
        _replace_and_audit(route, payload, "route.update")
        return route, current.service_id


def replace_channels(route_id, payload):
    """Replace even an empty set under the same lock as single-link edits."""
    with write_transaction():
        route = _lock_route_for_write(route_id)
        _lock_channels(route.team_id, payload.channel_ids)
        _replace_and_audit(route, payload, "route.channels.replace")
        return route


def add_channel(route_id, channel_id):
    """Serialize a single addition with full replacements."""
    with write_transaction():
        route = _lock_route_for_write(route_id)
        _lock_channels(route.team_id, [channel_id])
        link = routes_repo.link_route_channel(route_id, channel_id)
        write_audit("route.channel.add", object_type="route", object_id=route.id,
                    team_id=route.team_id, data={"channel_id": channel_id})
        return link


def remove_channel(route_id, channel_id):
    """Serialize removal with replacement and audit only an existing link."""
    with write_transaction():
        route = _lock_route_for_write(route_id)
        if routes_repo.unlink_route_channel(route_id, channel_id):
            write_audit("route.channel.remove", object_type="route", object_id=route.id,
                        team_id=route.team_id, data={"source": "api", "channel_id": channel_id})

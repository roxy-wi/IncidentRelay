from app.services.incidents.coordinator import configured_role_id
from app.services.serializers.common import attach_group_permissions, attach_team_permissions


def serialize_group(group, current_user=None, *, coordinator_roles=None):
    """
    Serialize a group.
    """

    data = {
        "id": group.id,
        "slug": group.slug,
        "coordinator_role_id": configured_role_id(group, coordinator_roles),
        "default_interface_style": group.default_interface_style,
        "name": group.name,
        "description": group.description,
        "active": group.active,
    }

    return attach_group_permissions(data, group.id, current_user)


def serialize_team(team, current_user=None):
    """
    Serialize a team.
    """

    data = {
        "id": team.id,
        "group_id": team.group.id if team.group else None,
        "group_slug": team.group.slug if team.group else None,
        "group_name": team.group.name if team.group else None,
        "slug": team.slug,
        "name": team.name,
        "description": team.description,
        "escalation_enabled": team.escalation_enabled,
        "classification_policy": team.classification_policy,
        "escalation_after_reminders": team.escalation_after_reminders,
        "active": team.active,
    }

    from app.services.sync.directory.runtime import import_metadata
    data["sync"] = import_metadata("team", team.id)

    return attach_team_permissions(data, team.id, current_user)


def serialize_team_short(team):
    """Serialize a compact team object."""
    if not team:
        return None

    return {
        "id": team.id,
        "slug": team.slug,
        "name": team.name,
        "active": team.active,
        "group_id": team.group.id if team.group else None,
        "group_slug": team.group.slug if team.group else None,
    }

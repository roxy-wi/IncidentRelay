"""Configure coordinator duties and resolve them within the incident's owning group."""

from app.modules.db.models import (
    AlertGroupCoordinator, CmdbCoordinatorTeam, CoordinatorSetting, Group, OnCallRole, Team,
)
from app.modules.db.transactions import read_reference
from app.services.authorization import (
    AccessDenied, authorize_group, authorize_team, current_authorization, refresh_authority,
)

INVALID_COORDINATOR_MESSAGE = "Select an on-call role from an active team in this group"


class InvalidCoordinator(ValueError):
    """The duty is unavailable in the destination group."""


def _active_team(group_id):
    return ((Team.group == group_id) & Team.group.is_null(False) & Team.active
            & (Team.deleted == False) & Team.deleted_at.is_null(True))


def available_roles(group_id):
    """Return selectable team duties in a single group with their team names."""
    return (OnCallRole.select(OnCallRole, Team).join(Team)
            .where(_active_team(group_id))
            .order_by(Team.name, OnCallRole.name, OnCallRole.id))


def _selectable_roles(group_id):
    roles = available_roles(group_id)
    token = current_authorization().token
    return roles.where(OnCallRole.team == token.team_id) if token and token.team_id else roles


def role_options(group_id):
    """List team and role pairs for the group and orchestration editors."""
    return [{"id": role.id, "team_id": role.team_id, "slug": role.slug,
             "name": f"{role.team.name} · {role.name}"} for role in _selectable_roles(group_id)]


def _owner_field(owner):
    return CoordinatorSetting.group if isinstance(owner, Group) else CoordinatorSetting.service


def configured_roles(owners):
    """Load coordinator settings for a group or service listing in one query."""
    if not owners:
        return {}
    field = _owner_field(owners[0])
    rows = CoordinatorSetting.select(field, CoordinatorSetting.role).where(
        field.in_([owner.id for owner in owners]))
    return dict(rows.tuples())


def configured_role_id(owner, roles=None):
    """Read the explicit setting, leaving inheritance visible to editors."""
    if roles is not None:
        return roles.get(owner.id)
    return CoordinatorSetting.select(CoordinatorSetting.role).where(_owner_field(owner) == owner.id).scalar()


def set_coordinator(owner, role_id):
    """Replace or clear a setting inside its owner's catalog transaction."""
    field = _owner_field(owner)
    authority = refresh_authority(lock=True)
    if authority.user:
        if isinstance(owner, Group):
            allowed = authorize_group(authority.user, owner.id, "write")
        else:
            allowed = authorize_team(authority.user, owner.team_id, "write")
        if not allowed:
            raise AccessDenied("Coordinator settings access denied")
    if role_id is None:
        CoordinatorSetting.delete().where(field == owner.id).execute()
        return
    group_id = owner.id if isinstance(owner, Group) else owner.team.group_id
    if not read_reference(_selectable_roles(group_id).where(OnCallRole.id == role_id)):
        raise InvalidCoordinator(INVALID_COORDINATOR_MESSAGE)
    (CoordinatorSetting.insert({field: owner.id, CoordinatorSetting.role: role_id})
     .on_conflict(conflict_target=[field], update={CoordinatorSetting.role: role_id}).execute())


def record_orchestration_role(alert_group, role_id):
    """Persist only explicit, still-available overrides under the intake transaction."""
    if role_id is None or not alert_group.team_id:
        return
    roles = available_roles(alert_group.team.group_id).where(OnCallRole.id == role_id)
    if read_reference(roles):
        (AlertGroupCoordinator.insert(alert_group=alert_group.id, role=role_id)
         .on_conflict(conflict_target=[AlertGroupCoordinator.alert_group],
                      update={AlertGroupCoordinator.role: role_id},
                      where=AlertGroupCoordinator.role != role_id).execute())


def alert_group_role_id(alert_group_id):
    """Read the override persisted with the source alert group."""
    return (AlertGroupCoordinator.select(AlertGroupCoordinator.role)
            .where(AlertGroupCoordinator.alert_group == alert_group_id).scalar())


def resolve_coordinator(group_id, service, orchestration_role_id=None):
    """Snapshot the highest-priority duty still available in the owning group."""
    if not group_id:
        return None
    role = None
    source = "orchestration"
    if orchestration_role_id is not None:
        role = available_roles(group_id).where(OnCallRole.id == orchestration_role_id).first()
    if role is None:
        scope = CoordinatorSetting.group == group_id
        if service:
            scope |= CoordinatorSetting.service == service.id
        # A service override sorts before the group default. Both joins filter
        # stale references to teams that have moved or been disabled.
        setting = (CoordinatorSetting.select(CoordinatorSetting, OnCallRole, Team)
                   .join(OnCallRole).join(Team)
                   .where(scope, _active_team(group_id))
                   .order_by(CoordinatorSetting.service.is_null()).first())
        if setting:
            role = setting.role
            source = "service" if setting.service_id else "group"
        if service and service.group_id == group_id and not (setting and setting.service_id):
            duty_slug = role.slug if role else "incident_commander"
            imported_role = (available_roles(group_id)
                             .join(CmdbCoordinatorTeam, on=(CmdbCoordinatorTeam.team == Team.id))
                             .where(CmdbCoordinatorTeam.service == service.id, OnCallRole.slug == duty_slug)
                             .first())
            if imported_role:
                role, source = imported_role, "cmdb"
        if role is None:
            return None
    return {
        "team_id": role.team_id, "team_name": role.team.name,
        "role_id": role.id, "role": role.slug, "role_name": role.name, "source": source,
    }

"""Manage team duties and assign them when writing rotation schedules."""

from datetime import timedelta

from app.modules.common import as_utc_naive, utc_now
from app.modules.db import rotations_repo, teams_repo, users_repo
from app.modules.db.models import (
    AlertGroupCoordinator, CoordinatorSetting, DirectorySyncBinding, DirectorySyncSource,
    EscalationPolicy, EscalationPolicyRule, OnCallRole, Rotation, User,
)
from app.modules.db.transactions import lock_row, read_reference, write_transaction
from app.modules.on_call_roles import BUILTIN_ROLES, PRIMARY
from app.services.audit import write_audit
from app.services.authorization import (
    AccessDenied, authorize_team, current_authorization, recheck_team_write,
)
from app.services.calendar_service import utc_isoformat
from app.services.oncall import coverage_person, current_coverage, next_coverage
from app.services.orchestration.publication import references_on_call_role


class UnknownOnCallRole(ValueError):
    """The selected duty does not belong to the destination team."""


class DuplicateOnCallRole(ValueError):
    """The team's catalog already contains this slug."""


class RoleConflict(ValueError):
    """A stable error code describing why this duty cannot be changed."""


def _require_team(team_id, permission):
    """Check the stored team and the caller's current access."""
    team = teams_repo.get_team(team_id)
    if not authorize_team(current_authorization().user, team_id, permission):
        raise AccessDenied("Team access denied")
    return team


def list_roles(team_id):
    """List duties a caller can use in this team."""
    _require_team(team_id, "read")
    return OnCallRole.select().where(OnCallRole.team == team_id).order_by(OnCallRole.id)


def create_role(payload):
    """Create and audit a team duty in one transaction."""
    with write_transaction():
        recheck_team_write(payload.team_id)
        _require_team(payload.team_id, "write")
        role, created = OnCallRole.get_or_create(
            team=payload.team_id, slug=payload.slug, defaults={"name": payload.name},
        )
        if not created:
            raise DuplicateOnCallRole
        write_audit("on_call_role.create", object_type="on_call_role", object_id=role.id,
                    team_id=role.team_id, data={"slug": role.slug, "name": role.name})
        return role


def get_role(role_id):
    """Read a single duty within the caller's team scope."""
    role = OnCallRole.get_by_id(role_id)
    _require_team(role.team_id, "read")
    return role


def _lock_custom_role(role_id):
    team_id = OnCallRole.get_by_id(role_id).team_id
    recheck_team_write(team_id)
    _require_team(team_id, "write")
    role = lock_row(OnCallRole.select().where(OnCallRole.id == role_id, OnCallRole.team == team_id))
    if role is None:
        raise OnCallRole.DoesNotExist
    if role.slug in BUILTIN_ROLES:
        raise RoleConflict("builtin_role")
    return role


def rename_role(role_id, name):
    """Change only the display name. Repeating a rename creates no audit noise."""
    with write_transaction():
        role = _lock_custom_role(role_id)
        if role.name != name:
            previous = role.name
            role.name = name
            role.save(only=[OnCallRole.name])
            write_audit("on_call_role.update", object_type="on_call_role", object_id=role.id,
                        team_id=role.team_id, data={"slug": role.slug, "old_name": previous, "name": name})
        return role


def _mapped_in_directory(role):
    """A source can import several teams with independent catalogs of the same slugs."""
    bindings = (DirectorySyncBinding.select(DirectorySyncBinding.external_id, DirectorySyncSource.config,
                                            DirectorySyncSource.preview_result)
                .join(DirectorySyncSource)
                .where(DirectorySyncBinding.kind == "team", DirectorySyncBinding.local_id == role.team_id,
                       DirectorySyncBinding.owned == True, DirectorySyncBinding.present == True,
                       DirectorySyncSource.deleted == False))
    for external_id, config, preview in bindings.tuples():
        mapped = {key for key, slug in config.get("rotation_roles", {}).items() if slug == role.slug}
        if not mapped:
            continue
        teams = (preview or {}).get("team_catalog", [])
        team = next((item for item in teams if item["id"] == external_id), None)
        # Older imports may not have a catalog to disambiguate the mapping.
        if team is None or any(item["id"] in mapped for item in team.get("rotations", [])):
            return True
    return False


def _check_role_references(role):
    # Archived schedules also retain their composite (team, slug) reference.
    if Rotation.select().where(Rotation.team == role.team_id, Rotation.on_call_role == role.slug).exists():
        raise RoleConflict("role_in_rotation")
    if (EscalationPolicyRule.select().join(EscalationPolicy)
            .where(EscalationPolicy.team == role.team_id,
                   EscalationPolicyRule.target_on_call_role == role.slug).exists()):
        raise RoleConflict("role_in_escalation")
    if (CoordinatorSetting.select().where(CoordinatorSetting.role == role.id).exists()
            or AlertGroupCoordinator.select().where(AlertGroupCoordinator.role == role.id).exists()):
        raise RoleConflict("role_in_coordinator")
    if references_on_call_role(role.team.group_id, role.id):
        raise RoleConflict("role_in_orchestration")
    if _mapped_in_directory(role):
        raise RoleConflict("role_in_directory")


def delete_role(role_id):
    """Delete an unused custom duty without cascading to coordinator settings."""
    with write_transaction():
        role = _lock_custom_role(role_id)
        _check_role_references(role)
        role.delete_instance()
        write_audit("on_call_role.delete", object_type="on_call_role", object_id=role.id,
                    team_id=role.team_id, data={"slug": role.slug, "name": role.name})


def _team_role(team_id, slug):
    """Resolve the duty using both parts of its catalog key."""
    role = read_reference(OnCallRole.select().where(OnCallRole.team == team_id, OnCallRole.slug == slug))
    if role is None:
        raise UnknownOnCallRole
    return role


def lookup_coverage(query, *, upcoming=False):
    """Resolve a bounded, team-authorized schedule query without changing assignments."""
    team = _require_team(query.team_id, "oncall")
    slug = query.role
    if query.rotation_id is not None:
        rotation = rotations_repo.get_rotation(query.rotation_id)
        if rotation.team_id != team.id or (slug and rotation.on_call_role != slug):
            raise Rotation.DoesNotExist
        slug = rotation.on_call_role
    _team_role(team.id, slug)
    rotations = [
        item for item in rotations_repo.list_rotations(team_id=team.id, enabled_only=True)
        if item.on_call_role == slug and (not query.rotation_id or item.id == query.rotation_id)
    ]
    at = as_utc_naive(query.at or utc_now())
    result = {"team_id": team.id, "role": slug, "at": utc_isoformat(at), "users": []}
    if upcoming:
        until = at + timedelta(days=query.lookahead_days)
        start, people = next_coverage(rotations, team.group_id, at, until)
        result.update(starts_at=utc_isoformat(start) if start else None, until=utc_isoformat(until))
    else:
        people = current_coverage(rotations, at).get(slug, {})
    if people:
        users = users_repo.build_users_by_group_ids_query([team.group_id]).where(User.id.in_(list(people)))
        result["users"] = [coverage_person(user, people[user.id]) for user in users]
    return result


def create_rotation(payload):
    """Create the schedule, its default layer and initial members atomically."""
    with write_transaction():
        recheck_team_write(payload.team_id)
        _require_team(payload.team_id, "write")
        role = _team_role(payload.team_id, payload.on_call_role or PRIMARY)
        data = payload.model_dump(exclude={"add_team_members", "on_call_role"})
        rotation = rotations_repo.create_rotation(**data, on_call_role=role.slug)
        rotation.duty = role
        if payload.add_team_members:
            layer = rotations_repo.get_or_create_default_layer(rotation.id)
            members = teams_repo.list_team_users(rotation.team_id)
            for position, member in enumerate(m for m in members if m.active):
                rotations_repo.add_rotation_layer_member(layer.id, member.user_id, position)
        write_audit("rotation.create", object_type="rotation", object_id=rotation.id,
                    team_id=rotation.team_id, data={**payload.model_dump(mode="json"), "on_call_role": role.slug})
        return rotation


def replace_layer_restrictions(layer, payload):
    """Lock the owner before the layer and commit the schedule and audit together."""
    with write_transaction():
        recheck_team_write(layer.rotation.team_id)
        rotation = lock_row(Rotation.select().where(
            Rotation.id == layer.rotation_id, Rotation.deleted == False,
        ))
        if rotation is None:
            raise Rotation.DoesNotExist
        _require_team(rotation.team_id, "write")
        data = payload.model_dump()
        restrictions = rotations_repo.replace_rotation_layer_restrictions(layer.id, data["restrictions"])
        write_audit(
            "rotation.layer.restrictions.replace",
            object_type="rotation", object_id=rotation.id, team_id=rotation.team_id, data=data,
        )
        return restrictions


def update_rotation(rotation_id, payload):
    """Keep the current duty on legacy edits and resolve team moves in the destination."""
    with write_transaction():
        # Acquire the credential lock before the resource lock, as in other team writes.
        recheck_team_write(payload.team_id)
        current = lock_row(Rotation.select().where(Rotation.id == rotation_id, Rotation.deleted == False))
        if current is None:
            raise Rotation.DoesNotExist
        _require_team(current.team_id, "write")
        same_team = current.team_id == payload.team_id
        if not same_team:
            _require_team(payload.team_id, "write")
        default_role = current.on_call_role if same_team else PRIMARY
        role = _team_role(payload.team_id, payload.on_call_role or default_role)
        data = payload.model_dump(exclude={"team_id", "add_team_members", "on_call_role"})
        data.update(team=payload.team_id, on_call_role=role.slug)
        rotation = rotations_repo.update_rotation(rotation_id, data)
        rotation.duty = role
        write_audit("rotation.update", object_type="rotation", object_id=rotation.id,
                    team_id=rotation.team_id, data={**payload.model_dump(mode="json"), "on_call_role": role.slug})
        return rotation

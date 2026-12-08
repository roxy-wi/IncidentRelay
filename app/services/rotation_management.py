"""Manage team duties and assign them when writing rotation schedules."""

from app.modules.db import rotations_repo, teams_repo
from app.modules.db.models import OnCallRole, Rotation
from app.modules.db.transactions import lock_row, write_transaction
from app.modules.on_call_roles import PRIMARY
from app.services.audit import write_audit
from app.services.authorization import (
    AccessDenied, authorize_team, current_authorization, recheck_team_write,
)


class UnknownOnCallRole(ValueError):
    """The selected duty does not belong to the destination team."""


class DuplicateOnCallRole(ValueError):
    """The team's catalog already contains this slug."""


def _require_team(team_id, permission):
    """Check the stored team and the caller's current access."""
    teams_repo.get_team(team_id)
    if not authorize_team(current_authorization().user, team_id, permission):
        raise AccessDenied("Team access denied")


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


def _team_role(team_id, slug):
    """Resolve the duty using both parts of its catalog key."""
    role = OnCallRole.get_or_none(OnCallRole.team == team_id, OnCallRole.slug == slug)
    if role is None:
        raise UnknownOnCallRole
    return role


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

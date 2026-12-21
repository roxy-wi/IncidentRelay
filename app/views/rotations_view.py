from peewee import DoesNotExist
from flask import Blueprint, jsonify, request

from app.modules.user_colors import user_color
from app.api.schemas.rotations import (
    CoverageQuery,
    NextCoverageQuery,
    OnCallRoleCreateSchema,
    OnCallRoleUpdateSchema,
    RotationCreateSchema,
    RotationMemberAddSchema,
    RotationMemberUpdateSchema,
    RotationOverrideCreateSchema,
    RotationUpdateSchema,
    RotationLayerCreateSchema,
    RotationLayerUpdateSchema,
    RotationLayerMemberAddSchema,
    RotationLayerMemberUpdateSchema,
    RotationLayerRestrictionsReplaceSchema,
    RotationEnabledUpdateSchema,
)
from app.modules.db import rotations_repo
from app.modules.db.models import OnCallRole, Rotation, Team
from app.modules.on_call_roles import BUILTIN_ROLES
from app.services import rotation_management
from app.services.audit import write_audit
from app.services.rbac import get_allowed_team_ids, require_team_read, require_team_write
from app.services.oncall import get_current_oncall_user
from app.services.serializers.rotations import (
    serialize_rotation,
    serialize_rotation_layer,
    serialize_rotation_layer_member,
    serialize_rotation_layer_restriction,
)
from app.services.validation import (
    make_error_response,
    safe_exception_response,
    validate_body,
    validate_query,
)
from app.services.service_catalog.reconciliation import reconcile_rotation_services
from app.modules.common import (
    local_datetime_to_utc_naive,
    utc_datetime_to_local_naive,
    utc_now,
)

rotations_bp = Blueprint("rotations_api", __name__)
on_call_roles_bp = Blueprint("on_call_roles_api", __name__)
coverage_bp = Blueprint("on_call_coverage_api", __name__)


def _role_data(role):
    return {"id": role.id, "team_id": role.team_id, "slug": role.slug, "name": role.name,
            "builtin": role.slug in BUILTIN_ROLES}


@on_call_roles_bp.get("")
def list_on_call_roles():
    """Return the requested team's built-in and custom duties."""
    team_id = request.args.get("team_id", type=int)
    if team_id is None or team_id < 1:
        return make_error_response("validation_error", "A positive team_id is required.", 400)
    try:
        roles = rotation_management.list_roles(team_id)
        return jsonify([_role_data(role) for role in roles])
    except Team.DoesNotExist:
        return _not_found("Team")


@on_call_roles_bp.post("")
def create_on_call_role():
    """Add a custom duty to a team's catalog."""
    payload, error = validate_body(OnCallRoleCreateSchema)
    if error:
        return error
    try:
        return jsonify(_role_data(rotation_management.create_role(payload))), 201
    except Team.DoesNotExist:
        return _not_found("Team")
    except rotation_management.DuplicateOnCallRole:
        return make_error_response("role_conflict", "This team already has a role with this slug.", 409)


@on_call_roles_bp.route("/<int:role_id>", methods=["GET", "PATCH", "DELETE"])
def on_call_role(role_id):
    """Read, rename or remove one team duty."""
    try:
        if request.method == "PATCH":
            payload, error = validate_body(OnCallRoleUpdateSchema)
            if error:
                return error
            return jsonify(_role_data(rotation_management.rename_role(role_id, payload.name)))
        if request.method == "DELETE":
            rotation_management.delete_role(role_id)
            return jsonify(status="deleted")
        return jsonify(_role_data(rotation_management.get_role(role_id)))
    except (OnCallRole.DoesNotExist, Team.DoesNotExist):
        return _not_found("On-call role")
    except rotation_management.RoleConflict as exc:
        return make_error_response(str(exc), "This role is built in or still in use.", 409)


@coverage_bp.get("/current")
@coverage_bp.get("/next", defaults={"upcoming": True})
def on_call_coverage(upcoming=False):
    """Read the current duty or the first upcoming interval."""
    query, error = validate_query(NextCoverageQuery if upcoming else CoverageQuery)
    if error:
        return error
    try:
        return jsonify(rotation_management.lookup_coverage(query, upcoming=upcoming))
    except Team.DoesNotExist:
        return _not_found("Team")
    except Rotation.DoesNotExist:
        return _not_found("Rotation")
    except rotation_management.UnknownOnCallRole:
        return _not_found("On-call role")


def _unknown_role():
    return make_error_response("unknown_on_call_role", "Choose an on-call role from the destination team.", 400)


@rotations_bp.route("/<int:rotation_id>/imported-shifts", methods=["GET", "POST"])
def imported_rotation_shifts(rotation_id):
    """Read or edit concrete imported intervals using the rotation's access boundary."""
    from app.modules.db.models import DirectorySyncBinding, DirectorySyncShift, User
    from app.modules.db.transactions import write_transaction
    from app.services.sync.directory.config import SyncError
    from app.services.sync.directory.runtime import source_for
    from app.services.sync.directory.shift_editor import ShiftInput, edit_shift, serialize_shift
    rotation, error = (_require_rotation_read(rotation_id) if request.method == "GET"
                       else _require_rotation_write(rotation_id))
    if error:
        return error
    source = source_for("rotation", rotation_id)
    if not source:
        return _not_found("Imported schedule")
    if request.method == "GET":
        after = max(0, request.args.get("after", 0, type=int))
        rows = list(DirectorySyncShift.select().where(DirectorySyncShift.rotation == rotation_id,
                                                      DirectorySyncShift.deleted == False,
                                                      DirectorySyncShift.id > after).order_by(DirectorySyncShift.id).limit(101))
        ids = DirectorySyncBinding.select(DirectorySyncBinding.local_id).where(
            DirectorySyncBinding.source == source.id, DirectorySyncBinding.kind == "user")
        return jsonify(items=[serialize_shift(row) for row in rows[:100]],
                       next_cursor=rows[99].id if len(rows) > 100 else None,
                       users=[{"id": user.id, "name": user.display_name or user.username} for user in User.select().where(User.id.in_(ids), User.deleted == False)])
    payload, error = validate_body(ShiftInput)
    if error:
        return error
    try:
        with write_transaction():
            shift = edit_shift(rotation, payload)
            write_audit("rotation.imported_shift.create", object_type="rotation", object_id=rotation.id, team_id=rotation.team_id)
        return jsonify(serialize_shift(shift)), 201
    except SyncError as error:
        return make_error_response("sync_conflict", str(error), 409)


@rotations_bp.route("/imported-shifts/<int:shift_id>", methods=["PUT", "DELETE"])
def edit_imported_rotation_shift(shift_id):
    """Apply a local edit or tombstone within the existing rotation boundary."""
    from app.modules.db.models import DirectorySyncShift
    from app.modules.db.transactions import write_transaction
    from app.services.sync.directory.config import SyncError
    from app.services.sync.directory.shift_editor import ShiftInput, edit_shift, editable_source, serialize_shift
    shift = DirectorySyncShift.get_or_none(DirectorySyncShift.id == shift_id)
    if shift is None:
        return _not_found("Imported shift")
    rotation, error = _require_rotation_write(shift.rotation_id)
    if error:
        return error
    if request.method == "DELETE":
        try:
            with write_transaction():
                editable_source(rotation)
                DirectorySyncShift.update(deleted=True, local_override=True).where(DirectorySyncShift.id == shift.id).execute()
                write_audit("rotation.imported_shift.delete", object_type="rotation", object_id=rotation.id, team_id=rotation.team_id)
        except SyncError as error:
            return make_error_response("sync_conflict", str(error), 409)
        return jsonify(deleted=True)
    payload, error = validate_body(ShiftInput)
    if error:
        return error
    try:
        with write_transaction():
            shift = edit_shift(rotation, payload, shift)
            write_audit("rotation.imported_shift.update", object_type="rotation", object_id=rotation.id, team_id=rotation.team_id)
        return jsonify(serialize_shift(shift))
    except SyncError as error:
        return make_error_response("sync_conflict", str(error), 409)


def _not_found(resource):
    return make_error_response(
        error="not_found",
        message=f"{resource} not found.",
        status_code=404,
    )


def _layer_local_to_utc_naive(value, layer):
    """Convert layer-local wall-clock datetime to naive UTC."""
    timezone_name = (
        getattr(layer, "timezone", None)
        or getattr(layer.rotation, "timezone", None)
        or "UTC"
    )
    return local_datetime_to_utc_naive(value, timezone_name)


def _rotation_local_to_utc_naive(value, rotation):
    """Convert rotation-local wall-clock datetime to naive UTC."""
    return local_datetime_to_utc_naive(
        value,
        getattr(rotation, "timezone", None) or "UTC",
    )


def _utc_naive_to_rotation_local(value, rotation):
    """Convert stored UTC datetime to rotation-local wall-clock time."""
    return utc_datetime_to_local_naive(
        value,
        getattr(rotation, "timezone", None) or "UTC",
    )


def _get_rotation_or_404(rotation_id):
    try:
        rotation = rotations_repo.get_rotation(rotation_id)
    except (DoesNotExist, TypeError, ValueError):
        return None, _not_found("Rotation")

    if not rotation:
        return None, _not_found("Rotation")

    return rotation, None


def _require_rotation_read(rotation_id):
    rotation, error = _get_rotation_or_404(rotation_id)
    if error:
        return None, error

    error = require_team_read(rotation.team_id)
    if error:
        return None, error

    return rotation, None


def _require_rotation_write(rotation_id):
    rotation, error = _get_rotation_or_404(rotation_id)
    if error:
        return None, error

    error = require_team_write(rotation.team_id)
    if error:
        return None, error

    return rotation, None


def _get_rotation_member_or_404(member_id):
    try:
        member = rotations_repo.get_rotation_member(member_id)
    except (DoesNotExist, TypeError, ValueError):
        return None, _not_found("Rotation member")

    if not member:
        return None, _not_found("Rotation member")

    return member, None


def _require_rotation_member_write(member_id):
    member, error = _get_rotation_member_or_404(member_id)
    if error:
        return None, error

    error = require_team_write(member.rotation.team.id)
    if error:
        return None, error

    return member, None


def _get_rotation_override_or_404(override_id):
    try:
        override = rotations_repo.get_rotation_override(override_id)
    except (DoesNotExist, TypeError, ValueError):
        return None, _not_found("Rotation override")

    if not override:
        return None, _not_found("Rotation override")

    return override, None


def _require_rotation_override_write(override_id):
    override, error = _get_rotation_override_or_404(override_id)
    if error:
        return None, error

    error = require_team_write(override.rotation.team_id)
    if error:
        return None, error

    return override, None


def _get_rotation_layer_or_404(layer_id):
    try:
        layer = rotations_repo.get_rotation_layer(layer_id)
    except (DoesNotExist, TypeError, ValueError):
        return None, _not_found("Rotation layer")

    if not layer:
        return None, _not_found("Rotation layer")

    return layer, None


def _require_rotation_layer_read(layer_id):
    layer, error = _get_rotation_layer_or_404(layer_id)
    if error:
        return None, error

    error = require_team_read(layer.rotation.team_id)
    if error:
        return None, error

    return layer, None


def _require_rotation_layer_write(layer_id):
    layer, error = _get_rotation_layer_or_404(layer_id)
    if error:
        return None, error

    error = require_team_write(layer.rotation.team_id)
    if error:
        return None, error

    return layer, None


def _get_rotation_layer_member_or_404(member_id):
    try:
        member = rotations_repo.get_rotation_layer_member(member_id)
    except (DoesNotExist, TypeError, ValueError):
        return None, _not_found("Rotation layer member")

    if not member:
        return None, _not_found("Rotation layer member")

    return member, None


def _require_rotation_layer_member_write(member_id):
    member, error = _get_rotation_layer_member_or_404(member_id)
    if error:
        return None, error

    error = require_team_write(member.layer.rotation.team_id)
    if error:
        return None, error

    return member, None


@rotations_bp.route("", methods=["GET"])
def list_rotations():
    """Return rotations."""
    team_id = request.args.get("team_id", type=int)

    if team_id:
        error = require_team_read(team_id)
        if error:
            return error
        rotations = rotations_repo.list_rotations(team_id=team_id)
    else:
        rotations = rotations_repo.list_rotations(team_ids=get_allowed_team_ids())

    return jsonify([
        serialize_rotation(
            rotation,
            get_current_oncall_user(rotation),
            request.current_user,
        )
        for rotation in rotations
    ])


@rotations_bp.route("/<int:rotation_id>", methods=["GET"])
def get_rotation(rotation_id):
    """Return a single rotation."""
    rotation, error = _require_rotation_read(rotation_id)
    if error:
        return error

    return jsonify(serialize_rotation(
        rotation,
        get_current_oncall_user(rotation),
        request.current_user,
    ))


@rotations_bp.route("", methods=["POST"])
def create_rotation():
    """Create a rotation."""
    payload, error = validate_body(RotationCreateSchema)
    if error:
        return error

    try:
        rotation = rotation_management.create_rotation(payload)
    except Team.DoesNotExist:
        return _not_found("Team")
    except rotation_management.UnknownOnCallRole:
        return _unknown_role()
    except ValueError as exc:
        return safe_exception_response(
            exc,
            error="rotation_conflict",
            message="Rotation conflicts with an existing rotation.",
            status_code=400,
        )

    return jsonify(serialize_rotation(
        rotation,
        get_current_oncall_user(rotation),
        request.current_user,
    )), 201


@rotations_bp.route("/<int:rotation_id>", methods=["PUT"])
def update_rotation(rotation_id):
    """Update a rotation."""
    payload, error = validate_body(RotationUpdateSchema)
    if error:
        return error

    try:
        rotation = rotation_management.update_rotation(rotation_id, payload)
    except Rotation.DoesNotExist:
        return _not_found("Rotation")
    except Team.DoesNotExist:
        return _not_found("Team")
    except rotation_management.UnknownOnCallRole:
        return _unknown_role()

    reconcile_rotation_services(
        rotation.id,
        trigger="rotation_updated",
        actor_user=request.current_user,
    )

    return jsonify(serialize_rotation(
        rotation,
        get_current_oncall_user(rotation),
        request.current_user,
    ))


@rotations_bp.route("/<int:rotation_id>/enabled", methods=["PUT"])
def set_rotation_enabled(rotation_id):
    """Enable or disable a rotation without deleting its schedule data."""
    payload, error = validate_body(RotationEnabledUpdateSchema)
    if error:
        return error

    current_rotation, error = _require_rotation_write(rotation_id)
    if error:
        return error

    rotation = rotations_repo.set_rotation_enabled(current_rotation.id, payload.enabled)

    write_audit(
        "rotation.enable" if payload.enabled else "rotation.disable",
        object_type="rotation",
        object_id=rotation.id,
        team_id=rotation.team.id,
        data={"enabled": payload.enabled},
    )

    trigger = "rotation_enabled" if payload.enabled else "rotation_disabled"

    reconcile_rotation_services(
        rotation.id,
        trigger=trigger,
        actor_user=request.current_user,
    )

    return jsonify(serialize_rotation(
        rotation,
        get_current_oncall_user(rotation),
        request.current_user,
    ))


@rotations_bp.route("/<int:rotation_id>", methods=["DELETE"])
def delete_rotation(rotation_id):
    """Remove a rotation and detach related route references."""
    current_rotation, error = _require_rotation_write(rotation_id)
    if error:
        return error

    rotation = rotations_repo.soft_delete_rotation(current_rotation.id)

    write_audit(
        "rotation.delete",
        object_type="rotation",
        object_id=rotation.id,
        team_id=rotation.team.id,
    )

    reconcile_rotation_services(
        rotation.id,
        trigger="rotation_deleted",
        actor_user=request.current_user,
    )

    return jsonify(serialize_rotation(
        rotation,
        get_current_oncall_user(rotation),
        request.current_user,
    ))


@rotations_bp.route("/<int:rotation_id>/members", methods=["GET"])
def list_rotation_members(rotation_id):
    """Return rotation members."""
    rotation, error = _require_rotation_read(rotation_id)
    if error:
        return error

    return jsonify([
        {
            "id": member.id,
            "user_id": member.user.id,
            "username": member.user.username,
            "display_name": member.user.display_name,
            "color": user_color(member.user),
            "position": member.position,
            "active": member.active,
        }
        for member in rotations_repo.list_rotation_members(rotation.id)
    ])


@rotations_bp.route("/<int:rotation_id>/members", methods=["POST"])
def add_rotation_member(rotation_id):
    """Add a user to a rotation."""
    payload, error = validate_body(RotationMemberAddSchema)
    if error:
        return error

    rotation, error = _require_rotation_write(rotation_id)
    if error:
        return error

    try:
        rotations_repo.ensure_user_in_rotation_team(rotation.id, payload.user_id)
    except ValueError as exc:
        return safe_exception_response(
            exc,
            error="validation_error",
            message="User cannot be added to this rotation.",
            status_code=400,
        )

    member = rotations_repo.add_rotation_member(
        rotation.id,
        payload.user_id,
        payload.position,
    )

    write_audit(
        "rotation.member.add",
        object_type="rotation",
        object_id=rotation.id,
        team_id=member.rotation.team.id,
        data=payload.model_dump(),
    )

    return jsonify({"id": member.id}), 201


@rotations_bp.route("/<int:rotation_id>/eligible-users", methods=["GET"])
def list_rotation_eligible_users(rotation_id):
    """
    Return active users from the team of this rotation.

    These users can be added as rotation members or selected for overrides.
    """
    rotation, error = _require_rotation_read(rotation_id)
    if error:
        return error

    memberships = rotations_repo.list_rotation_team_users(rotation.id, active_only=True)

    return jsonify([
        {
            "user_id": membership.user.id,
            "username": membership.user.username,
            "display_name": membership.user.display_name,
            "color": user_color(membership.user),
            "team_member_id": membership.id,
            "role": membership.role,
            "active": membership.active,
        }
        for membership in memberships
    ])


@rotations_bp.route("/members/<int:member_id>", methods=["PUT"])
def update_rotation_member(member_id):
    """Update a rotation member."""
    member_before, error = _require_rotation_member_write(member_id)
    if error:
        return error

    payload, error = validate_body(RotationMemberUpdateSchema)
    if error:
        return error

    member = rotations_repo.update_rotation_member(
        member_id=member_before.id,
        position=payload.position,
        active=payload.active,
    )

    write_audit(
        "rotation.member.update",
        object_type="rotation",
        object_id=member.rotation.id,
        team_id=member.rotation.team.id,
        data={"member_id": member.id, **payload.model_dump()},
    )

    return jsonify({
        "id": member.id,
        "user_id": member.user.id,
        "username": member.user.username,
        "display_name": member.user.display_name,
        "color": user_color(member.user),
        "position": member.position,
        "active": member.active,
    })


@rotations_bp.route("/members/<int:member_id>", methods=["DELETE"])
def delete_rotation_member(member_id):
    """Remove a user from a rotation."""
    member, error = _require_rotation_member_write(member_id)
    if error:
        return error

    data = rotations_repo.delete_rotation_member(member.id)

    write_audit(
        "rotation.member.remove",
        object_type="rotation",
        object_id=data["rotation_id"],
        team_id=data["team_id"],
        data=data,
    )

    return jsonify({"deleted": True, "id": member_id})


@rotations_bp.route("/<int:rotation_id>/overrides", methods=["GET"])
def list_rotation_overrides(rotation_id):
    """
    Return active and upcoming rotation overrides.

    Expired overrides are hidden by default. Pass include_expired=1 to show
    historical overrides.
    """
    rotation, error = _require_rotation_read(rotation_id)
    if error:
        return error

    include_expired = request.args.get("include_expired") in ("1", "true", "yes")

    return jsonify([
        {
            "id": override.id,
            "rotation_id": override.rotation.id,
            "user_id": override.user.id,
            "username": override.user.username,
            "display_name": override.user.display_name,
            "color": user_color(override.user),
            "starts_at": _utc_naive_to_rotation_local(
                override.starts_at,
                rotation,
            ).isoformat(timespec="minutes"),
            "ends_at": _utc_naive_to_rotation_local(
                override.ends_at,
                rotation,
            ).isoformat(timespec="minutes"),
            "reason": override.reason,
            "expired": override.ends_at <= utc_now(),
        }
        for override in rotations_repo.list_rotation_overrides(
            rotation.id,
            include_expired=include_expired,
        )
    ])


@rotations_bp.route("/<int:rotation_id>/overrides", methods=["POST"])
def create_rotation_override(rotation_id):
    """Create a temporary rotation override."""
    payload, error = validate_body(RotationOverrideCreateSchema)
    if error:
        return error

    rotation, error = _require_rotation_write(rotation_id)
    if error:
        return error

    try:
        rotations_repo.ensure_user_in_rotation_team(rotation.id, payload.user_id)
    except ValueError as exc:
        return safe_exception_response(
            exc,
            error="validation_error",
            message="User cannot be used for this rotation override.",
            status_code=400,
        )

    starts_at = _rotation_local_to_utc_naive(payload.starts_at, rotation)
    ends_at = _rotation_local_to_utc_naive(payload.ends_at, rotation)

    if ends_at <= starts_at:
        return make_error_response(
            error="validation_error",
            message="ends_at must be greater than starts_at.",
            status_code=400,
        )

    override = rotations_repo.create_rotation_override(
        rotation_id=rotation.id,
        user_id=payload.user_id,
        starts_at=starts_at,
        ends_at=ends_at,
        reason=payload.reason,
    )

    write_audit(
        "rotation.override.create",
        object_type="rotation",
        object_id=rotation.id,
        team_id=override.rotation.team.id,
        data=payload.model_dump(mode="json"),
    )

    return jsonify({"id": override.id}), 201


@rotations_bp.route("/overrides/<int:override_id>", methods=["DELETE"])
def delete_rotation_override(override_id):
    """Delete a rotation override."""
    override, error = _require_rotation_override_write(override_id)
    if error:
        return error

    rotation_id = override.rotation.id
    team_id = override.rotation.team.id
    rotations_repo.delete_rotation_override(override.id)

    write_audit(
        "rotation.override.delete",
        object_type="rotation",
        object_id=rotation_id,
        team_id=team_id,
        data={"override_id": override_id},
    )

    return jsonify({"deleted": True})


@rotations_bp.route("/<int:rotation_id>/layers", methods=["GET"])
def list_rotation_layers(rotation_id):
    rotation, error = _require_rotation_read(rotation_id)
    if error:
        return error

    return jsonify([
        serialize_rotation_layer(layer)
        for layer in rotations_repo.list_rotation_layers(rotation.id)
    ])


@rotations_bp.route("/<int:rotation_id>/layers", methods=["POST"])
def create_rotation_layer(rotation_id):
    rotation, error = _require_rotation_write(rotation_id)
    if error:
        return error

    payload, error = validate_body(RotationLayerCreateSchema)
    if error:
        return error

    layer = rotations_repo.create_rotation_layer(
        rotation_id=rotation.id,
        name=payload.name,
        description=payload.description,
        priority=payload.priority,
        start_at=payload.start_at,
        duration_seconds=payload.duration_seconds,
        rotation_type=payload.rotation_type,
        interval_value=payload.interval_value,
        interval_unit=payload.interval_unit,
        handoff_time=payload.handoff_time,
        handoff_weekday=payload.handoff_weekday,
        timezone=payload.timezone,
        enabled=payload.enabled,
    )

    write_audit(
        "rotation.layer.create",
        object_type="rotation",
        object_id=rotation.id,
        team_id=rotation.team.id,
        data=payload.model_dump(mode="json"),
    )

    return jsonify(serialize_rotation_layer(layer)), 201


@rotations_bp.route("/layers/<int:layer_id>", methods=["PUT"])
def update_rotation_layer(layer_id):
    layer_before, error = _require_rotation_layer_write(layer_id)
    if error:
        return error

    payload, error = validate_body(RotationLayerUpdateSchema)
    if error:
        return error

    layer = rotations_repo.update_rotation_layer(
        layer_before.id,
        {
            "name": payload.name,
            "description": payload.description,
            "priority": payload.priority,
            "start_at": payload.start_at,
            "duration_seconds": payload.duration_seconds,
            "rotation_type": payload.rotation_type,
            "interval_value": payload.interval_value,
            "interval_unit": payload.interval_unit,
            "handoff_time": payload.handoff_time,
            "handoff_weekday": payload.handoff_weekday,
            "timezone": payload.timezone,
            "enabled": payload.enabled,
        },
    )

    write_audit(
        "rotation.layer.update",
        object_type="rotation",
        object_id=layer.rotation.id,
        team_id=layer.rotation.team.id,
        data=payload.model_dump(mode="json"),
    )

    return jsonify(serialize_rotation_layer(layer))


@rotations_bp.route("/layers/<int:layer_id>", methods=["DELETE"])
def delete_rotation_layer(layer_id):
    layer_before, error = _require_rotation_layer_write(layer_id)
    if error:
        return error

    layer = rotations_repo.soft_delete_rotation_layer(layer_before.id)

    write_audit(
        "rotation.layer.delete",
        object_type="rotation",
        object_id=layer.rotation.id,
        team_id=layer.rotation.team.id,
        data={"layer_id": layer.id},
    )

    return jsonify({"deleted": True, "id": layer.id})


@rotations_bp.route("/layers/<int:layer_id>/members", methods=["GET"])
def list_rotation_layer_members(layer_id):
    layer, error = _require_rotation_layer_read(layer_id)
    if error:
        return error

    return jsonify([
        serialize_rotation_layer_member(member)
        for member in rotations_repo.list_rotation_layer_members(
            layer.id,
            active_only=True,
            at=None,
            include_inactive_users=False,
        )
    ])


@rotations_bp.route("/layers/<int:layer_id>/members", methods=["POST"])
def add_rotation_layer_member(layer_id):
    layer, error = _require_rotation_layer_write(layer_id)
    if error:
        return error

    payload, error = validate_body(RotationLayerMemberAddSchema)
    if error:
        return error

    try:
        rotations_repo.ensure_user_in_rotation_team(layer.rotation.id, payload.user_id)
    except ValueError as exc:
        return safe_exception_response(
            exc,
            error="validation_error",
            message="User cannot be added to this rotation layer.",
            status_code=400,
        )

    starts_at = _layer_local_to_utc_naive(payload.starts_at, layer)

    try:
        member = rotations_repo.add_rotation_layer_member(
            layer_id=layer.id,
            user_id=payload.user_id,
            position=payload.position,
            starts_at=starts_at,
        )
    except ValueError as exc:
        return safe_exception_response(
            exc,
            error="rotation_layer_member_conflict",
            message="Rotation layer member conflicts with an existing member.",
            status_code=400,
        )

    write_audit(
        "rotation.layer.member.add",
        object_type="rotation",
        object_id=layer.rotation.id,
        team_id=layer.rotation.team.id,
        data=payload.model_dump(mode="json"),
    )

    return jsonify(serialize_rotation_layer_member(member)), 201


@rotations_bp.route("/layers/members/<int:member_id>", methods=["PUT"])
def update_rotation_layer_member(member_id):
    member_before, error = _require_rotation_layer_member_write(member_id)
    if error:
        return error

    payload, error = validate_body(RotationLayerMemberUpdateSchema)
    if error:
        return error

    try:
        member = rotations_repo.update_rotation_layer_member(
            member_id=member_before.id,
            position=payload.position,
            active=payload.active,
        )
    except ValueError as exc:
        return safe_exception_response(
            exc,
            error="validation_error",
            message="Invalid rotation layer member update request.",
            status_code=400,
        )

    write_audit(
        "rotation.layer.member.update",
        object_type="rotation",
        object_id=member.layer.rotation.id,
        team_id=member.layer.rotation.team.id,
        data={"member_id": member.id, **payload.model_dump()},
    )

    return jsonify(serialize_rotation_layer_member(member))


@rotations_bp.route("/layers/members/<int:member_id>", methods=["DELETE"])
def delete_rotation_layer_member(member_id):
    member, error = _require_rotation_layer_member_write(member_id)
    if error:
        return error

    data = rotations_repo.delete_rotation_layer_member(member.id)

    write_audit(
        "rotation.layer.member.remove",
        object_type="rotation",
        object_id=data["rotation_id"],
        team_id=data["team_id"],
        data=data,
    )

    return jsonify({"deleted": True, "id": member_id})


@rotations_bp.route("/layers/<int:layer_id>/restrictions", methods=["GET"])
def list_rotation_layer_restrictions(layer_id):
    layer, error = _require_rotation_layer_read(layer_id)
    if error:
        return error

    return jsonify([
        serialize_rotation_layer_restriction(item)
        for item in rotations_repo.list_rotation_layer_restrictions(layer.id)
    ])


@rotations_bp.route("/layers/<int:layer_id>/restrictions", methods=["PUT"])
def replace_rotation_layer_restrictions(layer_id):
    layer, error = _require_rotation_layer_write(layer_id)
    if error:
        return error

    payload, error = validate_body(RotationLayerRestrictionsReplaceSchema)
    if error:
        return error

    restrictions = rotations_repo.replace_rotation_layer_restrictions(
        layer.id,
        [item.model_dump() for item in payload.restrictions],
    )

    write_audit(
        "rotation.layer.restrictions.replace",
        object_type="rotation",
        object_id=layer.rotation.id,
        team_id=layer.rotation.team.id,
        data=payload.model_dump(),
    )

    return jsonify([
        serialize_rotation_layer_restriction(item)
        for item in restrictions
    ])

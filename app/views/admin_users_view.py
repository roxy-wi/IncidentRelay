from flask import Blueprint, jsonify, request
from peewee import DoesNotExist, IntegrityError

from app.api.schemas.roles import GROUP_VIEWER_ROLE
from app.api.schemas.users import UserCreateSchema, UserUpdateSchema
from app.db import database_proxy as db
from app.login import hash_password
from app.modules.db import groups_repo, teams_repo, users_repo
from app.services.authorization import filter_team_ids
from app.services.audit import write_audit
from app.services.rbac import (
    is_admin_user,
    get_allowed_group_ids,
    require_admin_user,
    require_user_management_access,
)
from app.services.serializers.users import serialize_user, serialize_user_team
from app.services.validation import (
    make_error_response,
    safe_exception_response,
    validate_body,
)


admin_users_bp = Blueprint("admin_users_api", __name__)


def serialize_admin_user(user, teams=None):
    """Serialize a user with group metadata and caller-visible team memberships."""
    memberships = groups_repo.list_user_groups(user.id)
    data = serialize_user(user, groups=memberships)
    if teams is None:
        teams = teams_repo.list_user_team_memberships([user.id])
        allowed_team_ids = set(filter_team_ids([item.team_id for item in teams]))
        teams = [item for item in teams if item.team_id in allowed_team_ids]
    data["teams"] = [serialize_user_team(item) for item in teams]
    current_user = getattr(request, "current_user", None)

    data["is_current_user"] = bool(current_user and current_user.id == user.id)

    active_group_id = data.get("active_group_id")
    active_membership = None

    if active_group_id:
        for membership in memberships:
            if membership.group.id == active_group_id:
                active_membership = membership
                break
    elif memberships:
        active_membership = memberships[0]

    if active_membership:
        data["active_group_id"] = active_membership.group.id
        data["active_group_slug"] = active_membership.group.slug

    data["active_group_role"] = active_membership.role if active_membership else None

    return data


def _request_wants_paginated_users():
    """Return true when caller requests paginated users response."""
    return any(
        name in request.args
        for name in ("page", "page_size", "search", "q", "paginated")
    )


def _request_page():
    return request.args.get("page", 1, type=int)


def _request_page_size():
    return request.args.get("page_size", 25, type=int)


def _request_search():
    return (request.args.get("search") or request.args.get("q") or "").strip()


def _empty_users_response(page_size=None):
    result = users_repo.paginate_user_query(
        None,
        page=1,
        page_size=page_size or _request_page_size(),
    )

    return jsonify(result)


def _serialize_admin_users(users, group_ids):
    """Fetch team memberships once per page, within the caller's group scope."""
    users = list(users)
    teams_by_user = {user.id: [] for user in users}
    memberships = teams_repo.list_user_team_memberships(list(teams_by_user), group_ids=group_ids)
    allowed_team_ids = set(filter_team_ids([item.team_id for item in memberships]))
    for item in memberships:
        if item.team_id in allowed_team_ids:
            teams_by_user[item.user_id].append(item)
    return [serialize_admin_user(user, teams=teams_by_user[user.id]) for user in users]


def _paginated_users_response(query, group_ids):
    result = users_repo.paginate_user_query(
        query,
        page=_request_page(),
        page_size=_request_page_size(),
        search=_request_search(),
    )

    return jsonify(
        {
            "items": _serialize_admin_users(result["items"], group_ids),
            "pagination": result["pagination"],
            "summary": result["summary"],
            "search": _request_search(),
        }
    )


@admin_users_bp.route("", methods=["GET"])
def admin_list_users():
    """Return users for the admin workspace."""
    access_error = require_user_management_access()

    if access_error:
        return access_error

    user = request.current_user

    if is_admin_user(user):
        group_ids = None
        query = users_repo.build_all_users_query()
    else:
        group_ids = get_allowed_group_ids(
            user=user,
            manage_users_required=True,
            use_active_group=True,
        )
        query = users_repo.build_users_by_group_ids_query(group_ids)

    if _request_wants_paginated_users():
        if query is None:
            return _empty_users_response()

        return _paginated_users_response(query, group_ids)

    if query is None:
        return jsonify([])

    return jsonify(_serialize_admin_users(query, group_ids))


@admin_users_bp.route("", methods=["POST"])
def admin_create_user():
    """Create a user and optionally add it to a group.

    Global admin only.
    """
    admin_error = require_admin_user()

    if admin_error:
        return admin_error

    payload, error = validate_body(UserCreateSchema)

    if error:
        return error

    data = payload.model_dump()
    group_id = data.pop("group_id", None)
    group_role = data.pop("group_role", GROUP_VIEWER_ROLE)
    password = data.pop("password", None)

    if password:
        data["password_hash"] = hash_password(password)

    group = None

    if group_id:
        try:
            group = groups_repo.get_group(group_id)
        except DoesNotExist:
            return jsonify(
                {
                    "error": "group_not_found",
                    "message": "Selected group was not found",
                }
            ), 404

        if not group.active:
            return jsonify(
                {
                    "error": "group_inactive",
                    "message": "Selected group is inactive",
                }
            ), 400

    try:
        with db.atomic():
            user = users_repo.create_user(**data, max_user_verified=True if data.get("max_user_id") else None)

            if group_id:
                groups_repo.add_user_to_group(
                    user_id=user.id,
                    group_id=group_id,
                    role=group_role,
                )
                users_repo.set_active_group(user.id, group_id)
                user = users_repo.get_user(user.id)
    except IntegrityError:
        return jsonify(
            {
                "error": "user_conflict",
                "message": "User with this username or unique field already exists",
            }
        ), 409

    audit_data = {
        **data,
        "password_hash": "***" if password else None,
        "group_id": group_id,
        "group_role": group_role if group_id else None,
    }

    write_audit(
        "user.create",
        object_type="user",
        object_id=user.id,
        group_id=group.id if group else None,
        data=audit_data,
    )

    return jsonify(serialize_admin_user(user)), 201


@admin_users_bp.route("/<int:user_id>", methods=["GET"])
def admin_get_user(user_id):
    """Return one user for the admin workspace."""
    admin_error = require_admin_user()

    if admin_error:
        return admin_error

    return jsonify(serialize_admin_user(users_repo.get_user(user_id)))


@admin_users_bp.route("/<int:user_id>/max-link", methods=["POST", "DELETE"])
def admin_max_user_link(user_id):
    """Issue a link code or unlink the selected user, never the acting admin."""
    admin_error = require_admin_user()
    if admin_error:
        return admin_error
    user = users_repo.get_user(user_id)
    if request.method == "DELETE":
        with db.atomic():
            users_repo.clear_max_identity(user.id)
            write_audit("user.max.unlink", object_type="user", object_id=user.id)
        return jsonify({"status": "unlinked"})
    if not user.active:
        return make_error_response(
            error="user_inactive",
            message="Activate the user before linking a MAX account.",
            status_code=400,
        )
    from app.notifiers.max.updates import create_link_token

    with db.atomic():
        command = f"/link {create_link_token(user)}"
        write_audit("user.max.link_code.create", object_type="user", object_id=user.id)
    response = jsonify({"command": command, "expires_in": 600})
    response.headers["Cache-Control"] = "no-store"
    return response


@admin_users_bp.route("/<int:user_id>", methods=["PUT"])
def admin_update_user(user_id):
    """Update a user from the admin workspace."""
    admin_error = require_admin_user()

    if admin_error:
        return admin_error

    payload, error = validate_body(UserUpdateSchema)

    if error:
        return error

    data = payload.model_dump()
    # Older clients do not send the MAX contact in their full user updates.
    if "max_user_id" not in payload.model_fields_set:
        data.pop("max_user_id")
    group_update_requested = "group_id" in payload.model_fields_set
    group_id = data.pop("group_id", None)
    group_role = data.pop("group_role", GROUP_VIEWER_ROLE)

    if request.current_user and request.current_user.id == user_id and data.get("active") is False:
        return jsonify(
            {
                "error": "self_deactivation_denied",
                "message": "You cannot disable your own user account",
            }
        ), 400

    group = None

    if group_update_requested and group_id:
        try:
            group = groups_repo.get_group(group_id)
        except DoesNotExist:
            return jsonify(
                {
                    "error": "group_not_found",
                    "message": "Selected group was not found",
                }
            ), 404

        if not group.active:
            return jsonify(
                {
                    "error": "group_inactive",
                    "message": "Selected group is inactive",
                }
            ), 400

    password = data.pop("password", None)

    if password:
        data["password_hash"] = hash_password(password)

    try:
        with db.atomic():
            user = users_repo.update_user(user_id, data, verify_max=True)

            if group_update_requested:
                if group_id:
                    groups_repo.add_user_to_group(
                        user_id=user.id,
                        group_id=group_id,
                        role=group_role,
                    )
                    users_repo.set_active_group(user.id, group_id)
                else:
                    users_repo.set_active_group(user.id, None)

                user = users_repo.get_user(user.id)
    except IntegrityError:
        return jsonify(
            {
                "error": "user_conflict",
                "message": "User with this username or unique field already exists",
            }
        ), 409

    audit_payload = {**data, "password_hash": "***" if password else None}

    if group_update_requested:
        audit_payload["group_id"] = group_id
        audit_payload["group_role"] = group_role if group_id else None

    write_audit(
        "admin.user.update",
        object_type="user",
        object_id=user.id,
        group_id=group.id if group else None,
        data=audit_payload,
    )

    return jsonify(serialize_admin_user(user))


@admin_users_bp.route("/<int:user_id>", methods=["DELETE"])
def admin_delete_user(user_id):
    """Remove a user from the admin workspace."""
    admin_error = require_admin_user()

    if admin_error:
        return admin_error

    if request.current_user and request.current_user.id == user_id:
        return make_error_response(
            error="self_delete_denied",
            message="You cannot remove your own user account.",
            status_code=400,
        )

    try:
        user = users_repo.soft_delete_user(user_id)
    except ValueError as exc:
        return safe_exception_response(
            exc,
            error="user_delete_conflict",
            message="User cannot be removed.",
            status_code=409,
        )

    if not user:
        return make_error_response(
            error="not_found",
            message="User not found.",
            status_code=404,
        )

    write_audit(
        "admin.user.remove",
        object_type="user",
        object_id=user.id,
        data={
            "username": user.username,
            "historical_alerts_preserved": True,
            "api_tokens_revoked": True,
            "memberships_removed": True,
        },
    )

    return jsonify(
        {
            "deleted": True,
            "id": user.id,
            "username": user.username,
        }
    )

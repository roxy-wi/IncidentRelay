from peewee import DatabaseError, DoesNotExist
from flask import Blueprint, current_app, jsonify, request

from app.api.schemas.alerts import (
    AlertActivityQuerySchema,
    AlertClassificationUpdate,
    AlertReviewVersion,
    AlertAnalyticsQuerySchema,
    AlertAnalyticsSelectionQuerySchema,
    AlertDetailQuerySchema,
    AlertEventListQuerySchema,
    AlertGroupCreateSchema,
    AlertLabelSuggestionsQuerySchema,
    AlertListQuerySchema,
    AlertShelveSchema,
)
from app.modules.db import alerts_repo, incident_core_repo, incidents_repo, notifications_repo
from app.services.alerts.actions import acknowledge_alert, resolve_alert
from app.services.alerts.review_policy import ClassificationRequired
from app.services.alerts.analytics import build_alert_analytics_v1, select_analytics_groups
from app.services.alerts.assignment import set_alert_group_assignee
from app.services.alerts.classification import can_classify, review_data, update_review
from app.services.alerts.shelving import shelve_alert_group, unshelve_alert_group
from app.services.audit import current_api_token_id, write_audit
from app.services.rbac import (
    can_access_team_or_group_resource,
    can_read_team_object,
    can_respond_team,
    get_allowed_team_ids,
    is_admin_user,
    require_team_read,
    require_team_respond,
)
from app.services.serializers.alerts import (
    alert_page_context,
    serialize_alert_activity_event,
    serialize_alert_event,
    serialize_alert_comment,
    serialize_alert_group,
    serialize_incident_priority,
    serialize_alert_explain_trace,
)
from app.services.serializers.incidents import (
    serialize_alert_group_incident_link,
    serialize_incident,
)
from app.services.alerts.alert_comments import (
    create_group_comment,
    create_child_alert_comment,
    update_group_comment,
    delete_group_comment,
)
from app.services.incidents import drafts
from app.services.incidents.manual import create_manual_alert_group
from app.services.incidents.core import (
    IncidentConflictError,
    IncidentValidationError,
    create_incident_from_alert_group,
)
from app.api.schemas.incidents import (
    IncidentFromAlertGroupSchema,
)
from app.services.incidents.priorities import reset_incident_priority, set_incident_priority
from app.services.validation import (
    make_error_response,
    safe_exception_response,
    validate_body,
    validate_query,
)
from app.services.alerts import group_state, inbox

alerts_bp = Blueprint("alerts_api", __name__)


ALERT_GROUP_ACTIVITY_EVENT_TYPES = frozenset({
    "created",
    "manual_created",
    "acknowledged",
    "resolved",
    "reopened",
    "alert_group_shelved",
    "alert_group_unshelved",
    "alert_group_shelve_expired",
    "assignee_changed",
    "alert_classification_set",
    "alert_classification_changed",
    "alert_classification_cleared",
    "incident_draft_created",
    "incident_draft_confirmed",
    "incident_draft_dismissed",
    "priority_changed",
    "priority_auto_updated",
    "priority_auto_recalculated",
    "silenced",
    "unsilenced",
    "maintenance_applied",
    "maintenance_released",
    "escalated",
    "escalation_stopped",
    "merged",
    "merge_target_updated",
    "commented",
    "comment_updated",
    "comment_deleted",
    "correlation_detected",
    "correlation_deactivated",
    "routing_error",
})


def _request_user():
    return getattr(request, "current_user", None)


def _request_user_id():
    return getattr(_request_user(), "id", None)


def _can_create_manual_alert_group(user, team_id):
    if not user:
        return False
    if is_admin_user(user):
        return True
    return can_respond_team(user, team_id) or can_access_team_or_group_resource(
        user, team_id, write_required=True
    )


def _not_found(message="Alert group not found."):
    return make_error_response(
        error="not_found",
        message=message,
        status_code=404,
    )


def _get_alert_group_or_404(group_id):
    try:
        group = alerts_repo.get_alert_group(group_id)
    except (DoesNotExist, TypeError, ValueError):
        return None, _not_found()

    if not group:
        return None, _not_found()

    return group, None


def _require_alert_group_read(group_id):
    group, error = _get_alert_group_or_404(group_id)
    if error:
        return None, error

    if group.team_id:
        error = require_team_read(group.team_id)
        if error:
            return None, error

    return group, None


def _require_alert_group_respond(group_id):
    group, error = _get_alert_group_or_404(group_id)
    if error:
        return None, error

    if group.team_id:
        error = require_team_respond(group.team_id)
        if error:
            return None, error

    return group, None


@alerts_bp.route("", methods=["GET"])
def list_alerts():
    """Return alert groups with backend pagination, filters and sorting."""
    payload, error = validate_query(AlertListQuerySchema, include_input="search_mode" not in request.args)
    if error:
        return error
    if payload.incident_draft and not drafts.can_read_drafts():
        return make_error_response("forbidden", "Incident read permission is required", 403)

    team_ids, error = inbox.readable_team_ids(payload.team_id)
    if error:
        return error

    current_user = _request_user()
    assigned_to_user_id = (
        getattr(current_user, "id", None)
        if payload.assigned_to_me
        else None
    )

    page = alerts_repo.paginate_alert_groups(
        team_id=payload.team_id,
        team_ids=team_ids,
        status=payload.status,
        source=payload.source,
        severity=payload.severity,
        priority=payload.priority,
        classification=payload.classification,
        incident_draft=payload.incident_draft,
        service_id=payload.service_id,
        service_slug=payload.service_slug,
        service_status=payload.service_status,
        service_criticality=payload.service_criticality,
        search=payload.search,
        label_query=payload.label_query,
        assigned_to_user_id=assigned_to_user_id,
        involvement=payload.involvement or ("assigned" if payload.assigned_to_me else None),
        involvement_user_id=getattr(current_user, "id", None),
        shelved=payload.shelved,
        page=payload.page,
        page_size=payload.page_size,
        sort=payload.sort,
        order=payload.order,
        include_merged=payload.include_merged,
    )

    items = []
    pending = drafts.pending_group_ids(page["items"])
    context = alert_page_context(page["items"])
    for group in page["items"]:
        item = serialize_alert_group(group, current_user=current_user, page_context=context[group.id])
        item["has_incident_draft"] = group.id in pending
        review = getattr(group, "list_review", None)
        item["classification"] = review.classification if review else None
        item["review_required"] = bool(group.review_required)
        items.append(item)
    return jsonify({
        "items": items,
        "pagination": page["pagination"],
        "summary": page["summary"],
        "sort": page["sort"],
    })


@alerts_bp.route("/label-suggestions", methods=["GET"])
def alert_label_suggestions():
    """Suggest searchable label names or values from recent visible alerts."""
    payload, error = validate_query(AlertLabelSuggestionsQuerySchema, include_input=False)
    if error:
        return error

    try:
        items = inbox.label_suggestions(
            team_id=payload.team_id, service_ids=payload.service_id, key=payload.key, prefix=payload.prefix,
        )
    except DatabaseError as exc:
        current_app.logger.error("Alert label suggestions unavailable (%s)", type(exc).__name__)
        return make_error_response("suggestions_unavailable", "Label suggestions temporarily unavailable.", 503)
    response = jsonify(items=items)
    response.cache_control.no_store = True
    return response


@alerts_bp.route("/analytics", methods=["GET"])
def get_alert_analytics():
    """Return Alert Analytics v1 for visible alert groups."""
    payload, error = validate_query(AlertAnalyticsQuerySchema)
    if error:
        return error

    if payload.team_id:
        error = require_team_read(payload.team_id)
        if error:
            return error
        team_ids = [payload.team_id]
    else:
        team_ids = get_allowed_team_ids()

    return jsonify(build_alert_analytics_v1(payload, team_ids=team_ids))


@alerts_bp.route("/analytics/selection", methods=["GET"])
def get_alert_analytics_selection():
    """List the readable groups contributing to an analytics value."""
    payload, error = validate_query(AlertAnalyticsSelectionQuerySchema)
    if error:
        return error
    if payload.team_id:
        error = require_team_read(payload.team_id)
        if error:
            return error
        team_ids = [payload.team_id]
    else:
        team_ids = get_allowed_team_ids()
    return jsonify(select_analytics_groups(payload, team_ids=team_ids))


@alerts_bp.route("", methods=["POST"])
def create_alert_group():
    """Create one explicit manual AlertGroup and one child Alert atomically."""
    payload, error = validate_body(AlertGroupCreateSchema)
    if error:
        return error
    if not _can_create_manual_alert_group(_request_user(), payload.team_id):
        return make_error_response(
            "forbidden",
            "AlertGroup create permission is required for this team",
            403,
        )
    try:
        group = create_manual_alert_group(payload.model_dump(), user_id=_request_user_id())
    except LookupError as exc:
        return safe_exception_response(exc, error="not_found", message="Manual AlertGroup target not found.", status_code=404)
    except ValueError as exc:
        return safe_exception_response(exc, error="validation_error", message="Invalid manual AlertGroup request.", status_code=400)

    write_audit(
        "alert_group.manual.create",
        object_type="alert_group",
        object_id=group.id,
        team_id=group.team_id,
        user_id=_request_user_id(),
        data={"team_id": group.team_id, "service_id": group.service_id, "title": group.title},
    )
    return jsonify(serialize_alert_group(group, current_user=_request_user(), include_details=True)), 201


@alerts_bp.route("/activity", methods=["GET"])
def list_alert_group_activity():
    """Return recent meaningful activity across visible AlertGroups."""

    query, error = validate_query(AlertActivityQuerySchema)
    if error:
        return error

    if query.team_id:
        error = require_team_read(query.team_id)
        if error:
            return error
        team_ids = [query.team_id]
    else:
        team_ids = get_allowed_team_ids()

    activity = alerts_repo.list_recent_alert_group_activity(
        team_ids=team_ids,
        limit=query.limit,
        event_types=ALERT_GROUP_ACTIVITY_EVENT_TYPES,
    )

    return jsonify({
        "items": [
            serialize_alert_activity_event(
                item["event"],
                item["group"],
                item["user"],
            )
            for item in activity
        ]
    })


@alerts_bp.route("/priorities", methods=["GET"])
def list_alert_group_priorities():
    include_disabled = request.args.get("include_disabled") == "1"
    return jsonify([
        serialize_incident_priority(priority)
        for priority in incidents_repo.list_priorities(include_disabled=include_disabled)
    ])


@alerts_bp.route("/<int:alert_id>", methods=["GET"])
def get_alert(alert_id):
    """Return a single alert group with child alerts, events and delivery records."""
    group, error = _require_alert_group_read(alert_id)
    if error:
        return error

    query, error = validate_query(AlertDetailQuerySchema)
    if error:
        return error

    alerts = alerts_repo.list_alerts_for_group(group.id)
    notifications = notifications_repo.list_notifications_for_group(group.id)
    events_page = None

    if query.events_page is not None or query.events_page_size is not None:
        events_page = alerts_repo.paginate_group_events(
            group.id,
            page=query.events_page or 1,
            page_size=query.events_page_size or 50,
        )
        events = events_page["items"]
    else:
        events = alerts_repo.list_group_events(group.id)

    payload = serialize_alert_group(
        group,
        include_payload=True,
        include_details=True,
        alerts=alerts,
        events=events,
        notifications=notifications,
        current_user=_request_user(),
    )
    payload["incident_draft"] = drafts.pending_details(group)
    if events_page is not None:
        payload["events_pagination"] = events_page["pagination"]
    return jsonify(payload)


@alerts_bp.route("/<int:alert_id>/acknowledge", methods=["POST"])
def ack_alert(alert_id):
    """Acknowledge an alert group."""
    group_before, error = _require_alert_group_respond(alert_id)
    if error:
        return error

    user_id = getattr(_request_user(), "id", None)
    group = acknowledge_alert(
        alert_id, user_id=user_id, source="api",
        api_token_id=current_api_token_id(),
    )

    return jsonify(
        serialize_alert_group(
            group,
            current_user=_request_user(),
        )
    )


@alerts_bp.route("/<int:alert_id>/resolve", methods=["POST"])
def resolve_alert_view(alert_id):
    """Resolve an alert group."""
    group_before, error = _require_alert_group_respond(alert_id)
    if error:
        return error

    user_id = getattr(_request_user(), "id", None)
    try:
        group = resolve_alert(
            alert_id, user_id=user_id, source="api", api_token_id=current_api_token_id(),
        )
    except ClassificationRequired:
        return make_error_response("classification_required", ClassificationRequired.user_message, 409)

    return jsonify(
        serialize_alert_group(
            group,
            current_user=_request_user(),
        )
    )


@alerts_bp.route("/<int:alert_id>/classification", methods=["GET", "PUT", "DELETE"])
def alert_group_classification(alert_id):
    """Read, replace or clear the operator's assessment of an AlertGroup."""
    if request.method in ("GET", "HEAD"):
        group, error = _get_alert_group_or_404(alert_id)
        if error:
            return error
        user = _request_user()
        if not can_classify(user, group.team_id):
            if not group.team_id:
                return make_error_response("forbidden", "AlertGroup has no team scope", 403)
            error = require_team_read(group.team_id)
            if error:
                return error
        return jsonify(review_data(group, user))

    if request.method == "DELETE":
        payload, error = validate_query(AlertReviewVersion)
        update = None
    else:
        payload, error = validate_body(AlertClassificationUpdate)
        update = payload
    if error:
        return error
    try:
        return jsonify(update_review(alert_id, expected_version=payload.version, update=update))
    except PermissionError as exc:
        return make_error_response("forbidden", str(exc), 403)
    except LookupError as exc:
        return _not_found(str(exc))
    except IncidentConflictError as exc:
        return make_error_response("conflict", str(exc), 409, reason=getattr(exc, "reason", "conflict"))
    except ValueError as exc:
        return make_error_response("validation_error", str(exc), 400, reason=getattr(exc, "reason", "invalid"))


@alerts_bp.route("/<int:alert_id>/assignee", methods=["PUT"])
def update_alert_group_assignee(alert_id):
    group, error = _require_alert_group_respond(alert_id)
    if error:
        return error
    data = request.get_json(silent=True) or {}
    try:
        group = set_alert_group_assignee(
            group,
            data.get("assignee_id"),
            actor_user_id=_request_user_id(),
            source="api",
            api_token_id=current_api_token_id(),
        )
    except ValueError as exc:
        return safe_exception_response(exc, error="validation_error", message="Invalid AlertGroup assignee.", status_code=400)
    return jsonify(serialize_alert_group(group, current_user=_request_user()))


@alerts_bp.route("/<int:alert_id>/assignee/me", methods=["PUT"])
def assign_alert_group_to_me(alert_id):
    group, error = _require_alert_group_respond(alert_id)
    if error:
        return error
    if not _request_user_id():
        return make_error_response("forbidden", "Authenticated user is required", 403)
    try:
        group = set_alert_group_assignee(
            group,
            _request_user_id(),
            actor_user_id=_request_user_id(),
            source="api",
            api_token_id=current_api_token_id(),
        )
    except ValueError as exc:
        return safe_exception_response(exc, error="validation_error", message="Invalid AlertGroup assignee.", status_code=400)
    return jsonify(serialize_alert_group(group, current_user=_request_user()))


@alerts_bp.route("/<int:alert_id>/incident", methods=["GET"])
def get_alert_group_active_incident(alert_id):
    """Return the active operational Incident linked to this AlertGroup."""
    group, error = _require_alert_group_read(alert_id)
    if error:
        return error

    user = _request_user()
    if group.team_id is None and not is_admin_user(user):
        return make_error_response("forbidden", "AlertGroup has no team scope", 403)
    link = incident_core_repo.active_link_for_group(group.id)
    if link and not can_read_team_object(user, link.incident):
        link = None
    return jsonify(
        serialize_alert_group_incident_link(
            link,
            current_user=user,
        )
    )


@alerts_bp.post("/<int:alert_id>/incident-drafts/<uuid:draft_id>/confirm")
def confirm_incident_draft(alert_id, draft_id):
    payload, error = validate_body(IncidentFromAlertGroupSchema, allow_empty=True)
    if error:
        return error
    return _decide_incident_draft(alert_id, draft_id, payload)


@alerts_bp.post("/<int:alert_id>/incident-drafts/<uuid:draft_id>/dismiss")
def dismiss_incident_draft(alert_id, draft_id):
    return _decide_incident_draft(alert_id, draft_id, None)


def _decide_incident_draft(alert_id, draft_id, confirmation):
    group, error = _require_alert_group_respond(alert_id)
    if error:
        return error
    try:
        draft = drafts.decide(group.id, draft_id, confirmation=confirmation)
    except LookupError:
        return make_error_response("not_found", "Incident draft not found", 404)
    except PermissionError as exc:
        return make_error_response("forbidden", str(exc), 403)
    except IncidentConflictError as exc:
        return make_error_response("conflict", str(exc), 409)
    except IncidentValidationError as exc:
        return make_error_response("validation_error", str(exc), 400)
    return jsonify({"id": str(draft.id), "state": draft.state, "incident_id": draft.incident_id})


@alerts_bp.route("/<int:alert_id>/create-incident", methods=["POST"])
def create_incident_from_alert_group_view(alert_id):
    group, error = _require_alert_group_respond(alert_id)
    if error:
        return error
    payload, error = validate_body(IncidentFromAlertGroupSchema)
    if error:
        return error
    try:
        incident = create_incident_from_alert_group(
            group.id,
            user=_request_user(),
            user_id=_request_user_id(),
            api_token_id=current_api_token_id(),
            source="api",
            title=payload.title,
            description=payload.description,
            priority_slug=payload.priority,
            assignee_id=payload.assignee_id,
        )
    except PermissionError as exc:
        return make_error_response("forbidden", str(exc), 403)
    except IncidentConflictError as exc:
        return make_error_response("conflict", str(exc), 409)
    except IncidentValidationError as exc:
        return make_error_response("validation_error", str(exc), 400)
    return jsonify(serialize_incident(incident, current_user=_request_user(), include_details=True)), 201


@alerts_bp.route("/<int:alert_id>/shelve", methods=["POST"])
def shelve_alert_view(alert_id):
    """Temporarily shelve one AlertGroup without changing technical status."""
    group_before, error = _require_alert_group_respond(alert_id)
    if error:
        return error

    payload, error = validate_body(AlertShelveSchema)
    if error:
        return error

    user_id = getattr(_request_user(), "id", None)
    try:
        group, _shelf = shelve_alert_group(
            alert_id,
            user_id=user_id,
            duration_seconds=payload.duration_seconds,
            reason=payload.reason,
            source="api",
            api_token_id=current_api_token_id(),
        )
    except ValueError as exc:
        return safe_exception_response(
            exc,
            error="validation_error",
            message="Alert group could not be shelved.",
            status_code=400,
        )

    return jsonify(serialize_alert_group(group, current_user=_request_user()))


@alerts_bp.route("/<int:alert_id>/unshelve", methods=["POST"])
def unshelve_alert_view(alert_id):
    """End the current AlertGroup shelf and restart current-state delivery."""
    _group_before, error = _require_alert_group_respond(alert_id)
    if error:
        return error

    user_id = getattr(_request_user(), "id", None)
    group, _shelf = unshelve_alert_group(
        alert_id,
        user_id=user_id,
        source="api",
        api_token_id=current_api_token_id(),
    )
    return jsonify(serialize_alert_group(group, current_user=_request_user()))


@alerts_bp.route("/<int:alert_id>/events", methods=["GET"])
def list_alert_events(alert_id):
    """Return alert group events."""
    group, error = _require_alert_group_read(alert_id)
    if error:
        return error

    # Preserve the pre-2.2 array response for API clients that do not request
    # pagination explicitly. The web UI uses paginated mode.
    if "page" not in request.args and "page_size" not in request.args:
        return jsonify([
            serialize_alert_event(event)
            for event in alerts_repo.list_group_events(group.id)
        ])

    query, error = validate_query(AlertEventListQuerySchema)
    if error:
        return error

    page = alerts_repo.paginate_group_events(
        group.id,
        page=query.page,
        page_size=query.page_size,
    )
    return jsonify({
        "items": [serialize_alert_event(event) for event in page["items"]],
        "pagination": page["pagination"],
    })


@alerts_bp.route("/<int:target_group_id>/merge", methods=["POST"])
def merge_alert_groups_view(target_group_id):
    """Merge selected alert groups into one group."""
    data = request.get_json(silent=True) or {}
    source_group_ids = data.get("source_group_ids") or []
    reason = data.get("reason")

    if not source_group_ids:
        return make_error_response(
            error="validation_error",
            message="source_group_ids is required.",
            status_code=400,
        )

    target, error = _require_alert_group_respond(target_group_id)
    if error:
        return error

    for source_id in source_group_ids:
        source, error = _require_alert_group_respond(source_id)
        if error:
            return error

        if target.team_id != source.team_id:
            return make_error_response(
                error="validation_error",
                message="Alert groups from different teams cannot be merged.",
                status_code=400,
            )

    user = _request_user()
    user_id = getattr(user, "id", None)

    try:
        group = group_state.merge_alert_groups(
            target_group_id=target_group_id, source_group_ids=source_group_ids, user_id=user_id, reason=reason,
        )
    except PermissionError as exc:
        return make_error_response("forbidden", str(exc), 403)
    except (alerts_repo.AlertGroupMergeConflict, IncidentConflictError) as exc:
        return make_error_response(
            error="conflict",
            message=str(exc),
            status_code=409,
        )

    return jsonify(
        serialize_alert_group(
            group,
            current_user=user,
        )
    )


@alerts_bp.route("/<int:alert_id>/comments", methods=["GET"])
def list_alert_group_comments(alert_id):
    group, error = _require_alert_group_read(alert_id)
    if error:
        return error

    comments = alerts_repo.list_group_comments(group.id)
    return jsonify([serialize_alert_comment(comment) for comment in comments])


@alerts_bp.route("/<int:alert_id>/comments", methods=["POST"])
def add_alert_group_comment(alert_id):
    group, error = _require_alert_group_respond(alert_id)
    if error:
        return error

    payload = request.get_json(silent=True) or {}
    user = _request_user()

    try:
        comment = create_group_comment(
            group_id=group.id,
            body=payload.get("body"),
            user_id=getattr(user, "id", None),
        )
    except ValueError as exc:
        return safe_exception_response(
            exc,
            error="validation_error",
            message="Invalid alert group comment request.",
            status_code=400,
        )
    except LookupError as exc:
        return safe_exception_response(
            exc,
            error="not_found",
            message="Alert group comment target not found.",
            status_code=404,
        )

    write_audit(
        "alert_group.comment",
        object_type="alert_group",
        object_id=group.id,
        team_id=group.team.id if group.team else None,
        user_id=getattr(user, "id", None),
        data={"comment_id": comment.id},
    )

    return jsonify(serialize_alert_comment(comment)), 201


@alerts_bp.route("/<int:group_id>/alerts/<int:child_alert_id>/comments", methods=["GET"])
def list_child_alert_comments(group_id, child_alert_id):
    group, error = _require_alert_group_read(group_id)
    if error:
        return error

    alert = alerts_repo.get_alert(child_alert_id)
    if not alert or alert.group_id != group.id:
        return make_error_response(
            error="not_found",
            message="Alert not found in this group.",
            status_code=404,
        )

    comments = alerts_repo.list_alert_comments(alert.id)
    return jsonify([serialize_alert_comment(comment) for comment in comments])


@alerts_bp.route("/<int:group_id>/alerts/<int:child_alert_id>/comments", methods=["POST"])
def add_child_alert_comment(group_id, child_alert_id):
    group, error = _require_alert_group_respond(group_id)
    if error:
        return error

    payload = request.get_json(silent=True) or {}
    user = _request_user()

    try:
        comment = create_child_alert_comment(
            group_id=group.id,
            alert_id=child_alert_id,
            body=payload.get("body"),
            user_id=getattr(user, "id", None),
        )
    except ValueError as exc:
        return safe_exception_response(
            exc,
            error="validation_error",
            message="Invalid child alert comment request.",
            status_code=400,
        )
    except LookupError as exc:
        return safe_exception_response(
            exc,
            error="not_found",
            message="Child alert comment target not found.",
            status_code=404,
        )

    write_audit(
        "alert.comment",
        object_type="alert",
        object_id=child_alert_id,
        team_id=group.team.id if group.team else None,
        user_id=getattr(user, "id", None),
        data={
            "comment_id": comment.id,
            "group_id": group.id,
        },
    )

    return jsonify(serialize_alert_comment(comment)), 201


@alerts_bp.route("/<int:alert_id>/comments/<int:comment_id>", methods=["PUT"])
def update_alert_group_comment(alert_id, comment_id):
    group, error = _require_alert_group_respond(alert_id)
    if error:
        return error

    payload = request.get_json(silent=True) or {}
    user = _request_user()
    user_id = getattr(user, "id", None)

    try:
        comment = update_group_comment(
            group_id=group.id,
            comment_id=comment_id,
            body=payload.get("body"),
            user_id=user_id,
        )
    except ValueError as exc:
        return safe_exception_response(
            exc,
            error="validation_error",
            message="Invalid alert group comment update request.",
            status_code=400,
        )
    except LookupError as exc:
        return safe_exception_response(
            exc,
            error="not_found",
            message="Alert group comment not found.",
            status_code=404,
        )

    write_audit(
        "alert_group.comment.update",
        object_type="alert_group",
        object_id=group.id,
        team_id=group.team.id if group.team else None,
        user_id=user_id,
        data={"comment_id": comment.id},
    )

    return jsonify(serialize_alert_comment(comment))


@alerts_bp.route("/<int:alert_id>/comments/<int:comment_id>", methods=["DELETE"])
def delete_alert_group_comment(alert_id, comment_id):
    group, error = _require_alert_group_respond(alert_id)
    if error:
        return error

    user = _request_user()
    user_id = getattr(user, "id", None)

    try:
        comment = delete_group_comment(
            group_id=group.id,
            comment_id=comment_id,
            user_id=user_id,
        )
    except LookupError as exc:
        return safe_exception_response(
            exc,
            error="not_found",
            message="Alert group comment not found.",
            status_code=404,
        )

    write_audit(
        "alert_group.comment.delete",
        object_type="alert_group",
        object_id=group.id,
        team_id=group.team.id if group.team else None,
        user_id=user_id,
        data={"comment_id": comment.id},
    )

    return jsonify({
        "deleted": True,
        "id": comment.id,
    })


@alerts_bp.route("/<int:alert_id>/priority", methods=["PUT"])
def update_incident_priority(alert_id):
    group, error = _require_alert_group_respond(alert_id)
    if error:
        return error

    payload = request.get_json(silent=True) or {}
    user = _request_user()

    try:
        group = set_incident_priority(
            group_id=group.id,
            priority=payload.get("priority"),
            user_id=getattr(user, "id", None),
            source="api",
            api_token_id=current_api_token_id(),
        )
    except ValueError as exc:
        return safe_exception_response(
            exc,
            error="validation_error",
            message="Invalid incident priority request.",
            status_code=400,
        )

    return jsonify(serialize_alert_group(group, current_user=user))


@alerts_bp.route("/<int:alert_id>/priority", methods=["DELETE"])
def reset_alert_group_priority(alert_id):
    group, error = _require_alert_group_respond(alert_id)
    if error:
        return error
    try:
        group = reset_incident_priority(
            group_id=group.id, user_id=_request_user_id(), source="api",
            api_token_id=current_api_token_id(),
        )
    except (ValueError, LookupError) as exc:
        return safe_exception_response(
            exc,
            error="validation_error",
            message="AlertGroup priority could not be returned to automatic mode.",
            status_code=400,
        )
    return jsonify(serialize_alert_group(group, current_user=_request_user()))


@alerts_bp.route("/<int:alert_id>/explain", methods=["GET"])
def list_alert_group_explain_traces(alert_id):
    group, error = _require_alert_group_read(alert_id)
    if error:
        return error

    traces = alerts_repo.list_alert_explain_traces_for_group(group.id)
    return jsonify([
        serialize_alert_explain_trace(trace)
        for trace in traces
    ])


@alerts_bp.route("/explain/<trace_id>", methods=["GET"])
def get_alert_explain_trace(trace_id):
    trace = alerts_repo.get_alert_explain_trace(trace_id)
    if not trace:
        return make_error_response(
            error="not_found",
            message="Alert explain trace not found.",
            status_code=404,
        )

    if trace.group_id:
        group, error = _require_alert_group_read(trace.group_id)
        if error:
            return error
    else:
        current_user = _request_user()
        if not getattr(current_user, "is_admin", False):
            return make_error_response(
                error="forbidden",
                message="Only administrators can read orphan explain traces.",
                status_code=403,
            )

    steps = alerts_repo.list_alert_explain_steps(trace)
    return jsonify(
        serialize_alert_explain_trace(
            trace,
            steps=steps,
        )
    )

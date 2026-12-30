from functools import reduce
from operator import or_
from math import ceil
import hashlib

from peewee import Case, JOIN, PostgresqlDatabase, fn

from app.db import database_proxy
from app.modules.db import compiled_select
from app.modules.db.alert_search import json_text_contains, label_equals, label_predicate, parse_label_search

from app.modules.db.models import (
    Alert,
    AlertEvent,
    AlertGroup,
    AlertGroupCorrelation,
    AlertGroupReview,
    AlertGroupShelve,
    AlertRoute,
    AlertComment,
    Group,
    IncidentAlertGroupLink,
    IncidentDraft,
    IncidentResponder,
    IncidentStakeholder,
    Rotation,
    Service,
    Team,
    User,
    AlertExplainStep,
    AlertExplainTrace,
)
from app.modules.db.query_filters import (
    apply_field_values_filter,
    normalize_filter_values,
)
from app.modules.common import utc_now


MAX_ALERTS_PAGE_SIZE = 100
SUMMARY_STATUSES = ("firing", "acknowledged", "resolved", "silenced", "merged")

ALERT_GROUP_STATUS_SORT = Case(
    AlertGroup.status,
    (
        ("firing", 1),
        ("acknowledged", 2),
        ("silenced", 3),
        ("resolved", 4),
        ("merged", 5),
    ),
    9,
)

ALERT_GROUP_SEVERITY_SORT = Case(
    AlertGroup.severity,
    (
        ("critical", 4),
        ("high", 3),
        ("medium", 2),
        ("low", 1),
    ),
    0,
)

ALERT_GROUP_PRIORITY_SORT = fn.COALESCE(AlertGroup.priority_order, 3)

ALERT_GROUP_SORT_FIELDS = {
    "id": AlertGroup.id,
    "status": ALERT_GROUP_STATUS_SORT,
    "title": AlertGroup.title,
    "severity": ALERT_GROUP_SEVERITY_SORT,
    "priority": ALERT_GROUP_PRIORITY_SORT,
    "team": Team.slug,
    "assignee": User.username,
    "created": AlertGroup.first_seen_at,
    "last_seen": AlertGroup.last_seen_at,
    "activity": AlertGroup.last_seen_at,
    "reminders": AlertGroup.reminder_count,
}


def normalize_alert_group_sort(sort):
    """Return a whitelisted alert group sort field."""

    if sort in ALERT_GROUP_SORT_FIELDS:
        return sort

    return "activity"


def apply_alert_group_priority_filter(query, values):
    """Apply incident priority filter by priority slug.

    Old groups can have NULL priority_slug if they were created before
    incident priorities were introduced. Treat NULL as the default P3
    priority when filtering by p3.
    """
    priorities = []
    seen = set()

    for value in normalize_filter_values(values):
        value = str(value).strip().lower()

        if not value or value in seen:
            continue

        seen.add(value)
        priorities.append(value)

    if not priorities:
        return query

    conditions = [AlertGroup.priority_slug.in_(priorities)]

    if "p3" in priorities:
        conditions.append(AlertGroup.priority_slug.is_null(True))

    return query.where(reduce(or_, conditions))


def alert_group_involvement_condition(involvement, user_id):
    """Match personal involvement without duplicating groups linked to incidents.

    Assignment belongs to the alert group. Responders and stakeholders belong
    to Incidents; only links that have not been removed contribute membership.
    Closed incidents remain searchable in the historical alert inbox.
    """
    assigned = AlertGroup.assignee == user_id
    responder_incidents = IncidentResponder.select(IncidentResponder.incident).where(
        (
            (IncidentResponder.target_user == user_id)
            | (IncidentResponder.accepted_by == user_id)
        )
        & IncidentResponder.status.in_(("requested", "accepted", "resolved"))
    )
    stakeholder_incidents = IncidentStakeholder.select(IncidentStakeholder.incident).where(
        (IncidentStakeholder.user == user_id)
        & (IncidentStakeholder.active == True)  # noqa: E712
    )

    def linked_groups(incidents):
        return AlertGroup.id.in_(
            IncidentAlertGroupLink.select(IncidentAlertGroupLink.alert_group).where(
                IncidentAlertGroupLink.incident.in_(incidents),
                IncidentAlertGroupLink.removed_at.is_null(True),
            )
        )

    conditions = {
        "assigned": assigned,
        "responder": linked_groups(responder_incidents),
        "stakeholder": linked_groups(stakeholder_incidents),
    }
    if involvement == "any":
        return reduce(or_, conditions.values())
    if involvement not in conditions:
        raise ValueError(f"Unsupported involvement: {involvement}")
    return conditions[involvement]


def pending_incident_drafts():
    """Select actionable proposals for the current episode and its original owner."""
    return (
        IncidentDraft.select()
        .join(AlertGroup)
        .join(Team, on=(Team.id == AlertGroup.team))
        .join(Group, on=(Group.id == Team.group))
        .join_from(IncidentDraft, Service, JOIN.LEFT_OUTER, on=(Service.id == IncidentDraft.service))
        .where(
            IncidentDraft.state == "pending",
            IncidentDraft.episode_id == fn.COALESCE(AlertGroup.current_episode, 0),
            IncidentDraft.team == AlertGroup.team,
            IncidentDraft.owner_group == Team.group,
            Team.active, ~Team.deleted, Group.active, ~Group.deleted,
            (IncidentDraft.service.is_null() & AlertGroup.service.is_null())
            | (
                (IncidentDraft.service == AlertGroup.service)
                & Service.enabled & ~Service.deleted
                & (Service.team == Team.id)
                & (Service.group.is_null() | (Service.group == Team.group))
            ),
            AlertGroup.status.in_(("firing", "acknowledged")),
            AlertGroup.merged_into.is_null(),
            ~fn.EXISTS(IncidentAlertGroupLink.select(IncidentAlertGroupLink.id).where(
                IncidentAlertGroupLink.alert_group == AlertGroup.id,
            )),
        )
    )


def _filter_inbox_scope(query, team_id, team_ids, include_merged):
    """Apply the same ownership and merge filters to rows and label samples."""
    if not include_merged:
        query = query.where(AlertGroup.merged_into.is_null(True))
        query = query.where(AlertGroup.status != "merged")

    if team_id:
        query = query.where(AlertGroup.team == team_id)
    elif team_ids is not None:
        if not team_ids:
            return None

        query = query.where(AlertGroup.team.in_(team_ids))

    return query


def recent_alert_labels(*, team_ids, service_ids, active_group_id, limit):
    """Read only label documents for the most recently seen eligible children."""
    groups = _filter_inbox_scope(
        AlertGroup.select(AlertGroup.id, AlertGroup.team), None, team_ids, False,
    )
    if groups is None:
        return []
    if active_group_id is not None:
        groups = groups.join(Team).where(Team.group == active_group_id)
    groups = apply_field_values_filter(groups, AlertGroup.service, service_ids, value_type=int)

    # A quiet service may have fewer than 200 children in the entire history.
    # Probe at most one sample of group IDs to choose the access path only.
    # Both paths reapply the complete access scope in the actual sample query.
    ordered = (
        isinstance(database_proxy.obj, PostgresqlDatabase)
        and groups.offset(limit - 1).limit(1).scalar() is not None
    )
    eligible = groups.alias("eligible")
    if ordered:
        # Stream narrow index entries in recency order, with no early limit.
        candidates = (
            Alert.select(Alert.id, Alert.group, Alert.team, Alert.last_seen_at)
            .order_by(Alert.last_seen_at.desc(), Alert.id.desc())
            .alias("candidates")
        )
        query = candidates.select_from(candidates.c.id.alias("alert_id"))
        fields = candidates.c
    else:
        query = Alert.select(Alert.id.alias("alert_id"))
        fields = Alert

    recent = (
        query.join(eligible, on=(
            (fields.group_id == eligible.c.id) & (fields.team_id == eligible.c.team_id)
        ))
        .order_by(fields.last_seen_at.desc(), fields.id.desc())
        .limit(limit)
        .alias("recent")
    )
    return Alert.select(Alert.labels).join(recent, on=(Alert.id == recent.c.alert_id)).scalars()


def _review_required():
    """Match the review filter and its list indicator."""
    return (
        (Team.classification_policy == "required_before_manual_close")
        & (AlertGroup.status == "resolved")
        & AlertGroupReview.classification.is_null()
    )


def _alert_group_rows(review_required):
    """Load list fields only after selection when joining a ranked page."""
    return (
        AlertGroup
        .select(AlertGroup, Team, AlertRoute, Rotation, User, Service, AlertGroupReview.classification,
                review_required.alias("review_required"))
        .join(Team, JOIN.LEFT_OUTER)
        .switch(AlertGroup)
        .join(AlertRoute, JOIN.LEFT_OUTER)
        .switch(AlertGroup)
        .join(Rotation, JOIN.LEFT_OUTER)
        .switch(AlertGroup)
        .join(User, JOIN.LEFT_OUTER, on=(AlertGroup.assignee == User.id))
        .join_from(AlertGroup, Service, JOIN.LEFT_OUTER)
        .join_from(AlertGroup, AlertGroupReview, JOIN.LEFT_OUTER,
                   on=(AlertGroupReview.group == AlertGroup.id), attr="list_review")
    )


def build_alert_groups_query(
    team_id=None,
    team_ids=None,
    status=None,
    source=None,
    severity=None,
    priority=None,
    service_id=None,
    service_slug=None,
    service_status=None,
    service_criticality=None,
    search=None,
    assigned_to_user_id=None,
    shelved=False,
    include_merged=False,
    involvement=None,
    involvement_user_id=None,
    classification=None,
    incident_draft=False,
    label_query=None,
):
    """Build the base alert groups query with filters."""

    review_required = _review_required()
    query = _alert_group_rows(review_required)

    query = _filter_inbox_scope(query, team_id, team_ids, include_merged)
    if query is None:
        return None

    if assigned_to_user_id:
        query = query.where(AlertGroup.assignee == assigned_to_user_id)

    if incident_draft:
        query = query.where(AlertGroup.id.in_(pending_incident_drafts().select(IncidentDraft.alert_group)))

    outcomes = normalize_filter_values(classification)
    if outcomes:
        matches = AlertGroupReview.classification.in_(outcomes)
        if "none" in outcomes:
            matches |= AlertGroupReview.classification.is_null()
        if "review_required" in outcomes:
            matches |= review_required
        query = query.where(matches)

    if involvement:
        if not involvement_user_id:
            return None
        query = query.where(alert_group_involvement_condition(involvement, involvement_user_id))

    if shelved:
        now = utc_now()
        active_shelved_group_ids = (
            AlertGroupShelve
            .select(AlertGroupShelve.alert_group)
            .where(
                (AlertGroupShelve.active == True)  # noqa: E712
                & (
                    AlertGroupShelve.ends_at.is_null(True)
                    | (AlertGroupShelve.ends_at > now)
                )
            )
        )
        query = query.where(AlertGroup.id.in_(active_shelved_group_ids))

    query = apply_field_values_filter(
        query,
        AlertGroup.status,
        status,
    )

    query = apply_field_values_filter(
        query,
        AlertGroup.source,
        source,
    )

    query = apply_field_values_filter(
        query,
        AlertGroup.severity,
        severity,
    )
    query = apply_alert_group_priority_filter(
        query,
        priority,
    )
    query = apply_field_values_filter(
        query,
        AlertGroup.service,
        service_id,
        value_type=int,
    )

    if service_slug:
        service_ids = (
            Service
            .select(Service.id)
            .where(
                (Service.slug == service_slug)
                & (Service.deleted == False)
            )
        )
        query = query.where(AlertGroup.service.in_(service_ids))

    if service_status:
        service_ids = (
            Service
            .select(Service.id)
            .where(
                (Service.status == service_status)
                & (Service.deleted == False)
            )
        )
        query = query.where(AlertGroup.service.in_(service_ids))

    if service_criticality:
        service_ids = (
            Service
            .select(Service.id)
            .where(
                (Service.criticality == service_criticality)
                & (Service.deleted == False)
            )
        )
        query = query.where(AlertGroup.service.in_(service_ids))

    if label_query is not None:
        matching_child = Alert.select(Alert.id).where(
            Alert.group == AlertGroup.id,
            label_predicate(Alert.labels, label_query),
        )
        return query.where(fn.EXISTS(matching_child))

    if search:
        search = str(search).strip()

        if search:
            label = parse_label_search(search)
            if label is not None:
                key, value = label
                child_match = label_equals(Alert.labels, key, value)
                if isinstance(database_proxy.obj, PostgresqlDatabase):
                    # An uncorrelated IN under OR scans unrelated teams even
                    # when the user has narrowed the inbox to one service.
                    child = Alert.select(Alert.id).where(Alert.group == AlertGroup.id, child_match)
                    has_child = fn.EXISTS(child.offset(0))
                else:
                    children = Alert.select(Alert.group).where(Alert.group.is_null(False), child_match)
                    has_child = AlertGroup.id.in_(children)
                return query.where(label_equals(AlertGroup.common_labels, key, value) | has_child)

            group_conditions = [
                AlertGroup.title.contains(search),
                AlertGroup.message.contains(search),
                AlertGroup.source.contains(search),
                AlertGroup.group_key.contains(search),
                AlertGroup.severity.contains(search),
                AlertGroup.status.contains(search),
                json_text_contains(AlertGroup.common_labels, search),
                json_text_contains(AlertGroup.label_values, search),
                json_text_contains(AlertGroup.payload_summary, search),
                Team.slug.contains(search),
                Team.name.contains(search),
                AlertRoute.name.contains(search),
                Rotation.name.contains(search),
                User.username.contains(search),
                User.display_name.contains(search),
            ]

            child_conditions = [
                Alert.title.contains(search),
                Alert.message.contains(search),
                Alert.source.contains(search),
                Alert.external_id.contains(search),
                Alert.dedup_key.contains(search),
                Alert.group_key.contains(search),
                Alert.severity.contains(search),
                Alert.status.contains(search),
                json_text_contains(Alert.labels, search),
                json_text_contains(Alert.payload, search),
            ]

            if search.isdigit():
                search_id = int(search)
                group_conditions.append(AlertGroup.id == search_id)
                child_conditions.append(Alert.id == search_id)

            child_group_ids = (
                Alert
                .select(Alert.group)
                .where(
                    (Alert.group.is_null(False))
                    & reduce(or_, child_conditions)
                )
            )

            group_conditions.append(AlertGroup.id.in_(child_group_ids))

            query = query.where(reduce(or_, group_conditions))

    return query


def _group_order(sort, order, source=None):
    """Use the same stable ordering for pagination and window functions."""

    sort = normalize_alert_group_sort(sort)
    order = normalize_alert_order(order)

    expression = ALERT_GROUP_SORT_FIELDS[sort] if source is None else source.c.sort_key
    group_id = AlertGroup.id if source is None else source.c.id
    ordered_expression = expression.asc() if order == "asc" else expression.desc()

    if sort == "id":
        return (ordered_expression,)

    return ordered_expression, group_id.desc()


def apply_alert_group_sort(query, sort, order):
    """Apply whitelisted sorting to alert groups query."""
    return query.order_by(*_group_order(sort, order))


def _postgres_label_page(query, page, page_size, sort, order):
    """Rank narrow matches and compute counters in one snapshot and one JSON scan."""
    counters = {
        "total": fn.COUNT(AlertGroup.id),
        "alerts": fn.SUM(AlertGroup.alert_count),
        "reminders": fn.SUM(AlertGroup.reminder_count),
    }
    for status in SUMMARY_STATUSES:
        counters[status] = fn.COUNT(AlertGroup.id).filter(AlertGroup.status == status)

    # Compute totals before ranking so the planner can filter children in
    # parallel instead of sorting every group before testing its labels.
    matches = query.select(
        AlertGroup.id, ALERT_GROUP_SORT_FIELDS[sort].alias("sort_key"),
        *(aggregate.over().alias(name) for name, aggregate in counters.items()),
    ).alias("matches")
    ranked = matches.select_from(
        matches.c.id,
        fn.ROW_NUMBER().over(order_by=_group_order(sort, order, matches)).alias("position"),
        *(getattr(matches.c, k) for k in counters),
    ).alias("ranked")

    # PostgreSQL integer division gives the zero-based last page.
    last_page_index = (ranked.c.total - 1) / page_size
    start = fn.LEAST(page - 1, last_page_index) * page_size
    selected = (
        ranked.select_from(ranked.c.id, ranked.c.position, *(getattr(ranked.c, k) for k in counters))
        .where(ranked.c.position.between(start + 1, start + page_size))
        .limit(page_size)
        .alias("selected")
    )
    items = list(
        _alert_group_rows(_review_required())
        .join_from(AlertGroup, selected, on=(selected.c.id == AlertGroup.id))
        .select_extend(*(
            getattr(selected.c, k).alias("summary_" + k).bind_to(AlertGroup)
            for k in counters
        ))
        .order_by(selected.c.position)
    )
    summary = {k: int(getattr(items[0], "summary_" + k) or 0) if items else 0 for k in counters}
    return items, summary


def summarize_alert_groups(query):
    """Build summary counters for the current filtered group selection."""

    summary = {
        **dict.fromkeys(SUMMARY_STATUSES, 0),
        "reminders": 0,
        "alerts": 0,
        "total": 0,
    }

    if query is None:
        return summary

    summary_query = (
        query
        .select(
            AlertGroup.status.alias("status"),
            fn.COUNT(AlertGroup.id).alias("count"),
            fn.COALESCE(fn.SUM(AlertGroup.reminder_count), 0).alias("reminders"),
            fn.COALESCE(fn.SUM(AlertGroup.alert_count), 0).alias("alerts"),
        )
        .group_by(AlertGroup.status)
    )

    for row in summary_query.dicts():
        status = row.get("status") or "unknown"
        count = row.get("count") or 0

        summary["total"] += count
        if status in SUMMARY_STATUSES:
            summary[status] = count

        # MySQL returns DECIMAL for SUM(integer), which Flask would serialize as a string.
        summary["reminders"] += int(row["reminders"])
        summary["alerts"] += int(row["alerts"])

    return summary


def empty_paginated_alert_groups(page=1, page_size=25, sort="activity", order="desc"):
    """Return an empty paginated alert group response."""

    page = normalize_alert_page(page)
    page_size = normalize_alert_page_size(page_size)

    return {
        "items": [],
        "pagination": {
            "page": page,
            "page_size": page_size,
            "total_items": 0,
            "total_pages": 1,
            "from": 0,
            "to": 0,
            "has_prev": False,
            "has_next": False,
        },
        "summary": summarize_alert_groups(None),
        "sort": {
            "field": normalize_alert_group_sort(sort),
            "order": normalize_alert_order(order),
        },
    }


def paginate_alert_groups(
    team_id=None,
    team_ids=None,
    status=None,
    source=None,
    severity=None,
    priority=None,
    service_id=None,
    service_slug=None,
    service_status=None,
    service_criticality=None,
    search=None,
    assigned_to_user_id=None,
    shelved=False,
    page=1,
    page_size=25,
    sort="activity",
    order="desc",
    include_merged=False,
    involvement=None,
    involvement_user_id=None,
    classification=None,
    incident_draft=False,
    label_query=None,
):
    """Return alert groups with backend pagination, filtering and sorting."""

    page = normalize_alert_page(page)
    page_size = normalize_alert_page_size(page_size)
    sort = normalize_alert_group_sort(sort)
    order = normalize_alert_order(order)

    query = build_alert_groups_query(
        team_id=team_id,
        team_ids=team_ids,
        classification=classification,
        incident_draft=incident_draft,
        status=status,
        source=source,
        severity=severity,
        priority=priority,
        service_id=service_id,
        service_slug=service_slug,
        service_status=service_status,
        service_criticality=service_criticality,
        search=search,
        label_query=label_query,
        assigned_to_user_id=assigned_to_user_id,
        involvement=involvement,
        involvement_user_id=involvement_user_id,
        shelved=shelved,
        include_merged=include_merged,
    )

    if query is None:
        return empty_paginated_alert_groups(
            page=page,
            page_size=page_size,
            sort=sort,
            order=order,
        )

    if isinstance(database_proxy.obj, PostgresqlDatabase) and (
        label_query is not None or (search and parse_label_search(search) is not None)
    ):
        items, summary = _postgres_label_page(query, page, page_size, sort, order)
    else:
        summary = summarize_alert_groups(query)
        items = None

    total_items = summary["total"]
    total_pages = max(1, int(ceil(total_items / float(page_size))))
    page = min(page, total_pages)
    if items is None:
        sorted_query = apply_alert_group_sort(query, sort, order)
        items = list(sorted_query.paginate(page, page_size)) if total_items else []

    start_index = (page - 1) * page_size
    end_index = start_index + len(items)

    return {
        "items": items,
        "pagination": {
            "page": page,
            "page_size": page_size,
            "total_items": total_items,
            "total_pages": total_pages,
            "from": start_index + 1 if total_items else 0,
            "to": end_index if total_items else 0,
            "has_prev": page > 1,
            "has_next": page < total_pages,
        },
        "summary": summary,
        "sort": {
            "field": sort,
            "order": order,
        },
    }


def get_alert(alert_id: int) -> Alert | None:
    return Alert.get_or_none(Alert.id == alert_id)


def page_correlations(group_ids):
    """Fetch both endpoint statuses without loading either group's payload."""
    root = AlertGroup.alias()
    related = AlertGroup.alias()
    link = AlertGroupCorrelation
    return (
        link.select(link.id, link.root_group, link.related_group, link.score,
                    root.id, root.status, related.id, related.status)
        .join_from(link, root, on=(link.root_group == root.id), attr="root_group")
        .join_from(link, related, on=(link.related_group == related.id), attr="related_group")
        .where(link.active, link.root_group.in_(group_ids) | link.related_group.in_(group_ids))
        .order_by(link.score.desc(), link.id.desc())
    )


def get_alert_group(group_id):
    """Return an alert group by id."""

    return AlertGroup.get_by_id(group_id)


def hash_group_key(group_key):
    """Return stable hash for potentially long group keys."""

    value = str(group_key or "")
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _open_group_query(parameters):
    query = AlertGroup.select().where(
        (AlertGroup.source == parameters["source"])
        & (AlertGroup.group_key_hash == parameters["group_key_hash"])
        & (AlertGroup.status.not_in(("resolved", "merged")))
        & (AlertGroup.merged_into.is_null(True))
    )
    for name in ("team", "route", "service"):
        if name in parameters:
            query = query.where(AlertGroup._meta.fields[name] == parameters[name])
    return query.order_by(AlertGroup.id.desc())


def find_open_alert_group(source, group_key, team_id=None, route_id=None, service_id=None):
    """Return open alert group by routing/grouping key, using fresh row data."""
    bindings = {
        "source": (AlertGroup.source, source),
        "group_key_hash": (AlertGroup.group_key_hash, hash_group_key(group_key)),
    }
    for name, value in (("team", team_id), ("route", route_id), ("service", service_id)):
        if value:
            bindings[name] = (AlertGroup._meta.fields[name], value)
    return compiled_select.first(AlertGroup, _open_group_query, bindings)


def list_alerts_for_group(group_id):
    """Return concrete alerts inside group."""

    return list(
        Alert.select()
        .where(Alert.group == group_id)
        .order_by(Alert.id.asc())
    )


def _collect_group_labels(alerts):
    """Build common labels and varying values for a group."""

    if not alerts:
        return {}, {}

    all_keys = set()
    for alert in alerts:
        all_keys.update((alert.labels or {}).keys())

    common = {}
    values = {}

    for key in sorted(all_keys):
        seen = []
        for alert in alerts:
            value = (alert.labels or {}).get(key)
            if value is not None and value not in seen:
                seen.append(value)

        if len(seen) == 1:
            common[key] = seen[0]
        elif seen:
            values[key] = seen

    return common, values


def list_firing_alert_groups():
    """Return firing groups whose owning team/group is still active."""
    return list(
        AlertGroup
        .select(AlertGroup)
        .join(Team, on=(AlertGroup.team == Team.id))
        .join(Group, on=(Team.group == Group.id))
        .where(
            (AlertGroup.status == "firing")
            & (AlertGroup.merged_into.is_null(True))
            & (Team.active == True)  # noqa: E712
            & (Team.deleted == False)  # noqa: E712
            & (Group.active == True)  # noqa: E712
            & (Group.deleted == False)  # noqa: E712
        )
    )


def record_group_notification_time(group, now):
    group.last_notification_at = now
    group.save(only=[AlertGroup.last_notification_at])
    return group


def increment_group_reminder(group, now):
    group.reminder_count += 1
    group.last_notification_at = now
    group.save(only=[AlertGroup.reminder_count, AlertGroup.last_notification_at])
    return group


def _group_events_query(group_id):
    """Build the query shared by full and paginated event history reads."""

    alert_ids = Alert.select(Alert.id).where(Alert.group == group_id)
    return AlertEvent.select().where(
        (AlertEvent.group == group_id)
        | (AlertEvent.alert.in_(alert_ids))
    )


def list_group_events(group_id):
    """Return group-level and child alert events in legacy chronological order."""

    return list(_group_events_query(group_id).order_by(AlertEvent.id.asc()))


def list_recent_alert_group_activity(
    *,
    team_ids=None,
    limit=6,
    event_types=None,
):
    """Return recent AlertGroup activity with groups and actors resolved in batches.

    Both group-level events and child-alert events are included. ``team_ids`` is
    always applied before the limit so activity from inaccessible teams cannot
    displace visible rows.
    """

    if team_ids is not None:
        team_ids = sorted({int(team_id) for team_id in team_ids if team_id})
        if not team_ids:
            return []

    group_ids = AlertGroup.select(AlertGroup.id)
    if team_ids is not None:
        group_ids = group_ids.where(AlertGroup.team.in_(team_ids))

    child_alert_ids = (
        Alert
        .select(Alert.id)
        .where(Alert.group.in_(group_ids))
    )

    query = AlertEvent.select().where(
        (AlertEvent.group.in_(group_ids))
        | (AlertEvent.alert.in_(child_alert_ids))
    )

    if event_types:
        query = query.where(AlertEvent.event_type.in_(tuple(event_types)))

    events = list(
        query
        .order_by(AlertEvent.created_at.desc(), AlertEvent.id.desc())
        .limit(max(1, int(limit or 1)))
    )
    if not events:
        return []

    child_event_alert_ids = {event.alert_id for event in events if event.alert_id}
    group_by_alert_id = {}
    if child_event_alert_ids:
        group_by_alert_id = {
            alert.id: alert.group_id
            for alert in (
                Alert
                .select(Alert.id, Alert.group)
                .where(Alert.id.in_(child_event_alert_ids))
            )
        }

    group_id_by_event_id = {}
    group_ids_to_load = set()
    for event in events:
        group_id = event.group_id or group_by_alert_id.get(event.alert_id)
        if not group_id:
            continue
        group_id_by_event_id[event.id] = group_id
        group_ids_to_load.add(group_id)

    groups = {}
    if group_ids_to_load:
        groups = {
            group.id: group
            for group in (
                AlertGroup
                .select(AlertGroup, Team)
                .join(Team, JOIN.LEFT_OUTER)
                .where(AlertGroup.id.in_(group_ids_to_load))
            )
        }

    user_ids = {event.user_id for event in events if event.user_id}
    users = {}
    if user_ids:
        users = {
            user.id: user
            for user in User.select().where(User.id.in_(user_ids))
        }

    result = []
    for event in events:
        group = groups.get(group_id_by_event_id.get(event.id))
        if not group:
            continue
        result.append({
            "event": event,
            "group": group,
            "user": users.get(event.user_id),
        })

    return result


def paginate_group_events(group_id, page=1, page_size=50):
    """Return one newest-first page of group and child alert events."""

    page = normalize_alert_page(page)
    page_size = normalize_alert_page_size(page_size)
    query = _group_events_query(group_id)
    total_items = query.count()
    total_pages = max(1, int(ceil(total_items / float(page_size))))

    if page > total_pages:
        page = total_pages

    items = list(
        query
        .order_by(AlertEvent.id.desc())
        .paginate(page, page_size)
    )
    start_index = (page - 1) * page_size
    end_index = start_index + len(items)

    return {
        "items": items,
        "pagination": {
            "page": page,
            "page_size": page_size,
            "total_items": total_items,
            "total_pages": total_pages,
            "from": start_index + 1 if total_items else 0,
            "to": end_index if total_items else 0,
            "has_prev": page > 1,
            "has_next": page < total_pages,
        },
    }


class AlertGroupMergeConflict(ValueError):
    """The requested merge target is no longer available."""


def normalize_alert_page(page):
    """
    Return a safe page number.
    """
    try:
        page = int(page)
    except (TypeError, ValueError):
        return 1

    return max(page, 1)


def normalize_alert_page_size(page_size):
    """
    Return a safe page size.

    The upper limit protects the API from loading too many rows at once.
    """
    try:
        page_size = int(page_size)
    except (TypeError, ValueError):
        return 25

    page_size = max(page_size, 1)

    return min(page_size, MAX_ALERTS_PAGE_SIZE)


def normalize_alert_order(order):
    """
    Return a safe sort order.
    """
    if order == "asc":
        return "asc"

    return "desc"


def find_existing_alert(
    source,
    dedup_key,
    window_seconds=None,
    route_id=None,
):
    """
    Return an existing non-resolved alert by source and dedup key.

    Resolved alerts are final occurrences. If the same fingerprint fires again
    after resolve, a new alert must be created with a new id and first_seen_at.

    route_id can scope lifecycle actions submitted with a route intake token.
    This prevents a PagerDuty-compatible routing key from acknowledging or
    resolving an alert owned by another webhook route that reused a dedup key.
    """
    bindings = {"source": (Alert.source, source), "dedup_key": (Alert.dedup_key, dedup_key)}
    if route_id is not None:
        bindings["route"] = (Alert.route, route_id)
    return compiled_select.first(Alert, _existing_alert_query, bindings)


def _existing_alert_query(parameters):
    query = Alert.select().where(
        (Alert.source == parameters["source"])
        & (Alert.dedup_key == parameters["dedup_key"])
        & (Alert.status != "resolved")
    )
    if "route" in parameters:
        query = query.where(Alert.route == parameters["route"])
    return query.order_by(Alert.id.desc())


def create_alert(**kwargs):
    """
    Create an alert.
    """

    return Alert.create(**kwargs)


def update_alert_from_payload(alert, alert_data, status, group_key):
    """
    Update an alert from normalized payload data.
    """
    now = utc_now()

    alert.last_seen_at = now
    previous_status = alert.status
    alert.previous_status = previous_status
    alert.last_seen_at = utc_now()
    alert.payload = alert_data.get("payload")
    alert.labels = alert_data.get("labels")
    alert.message = alert_data.get("message")
    alert.severity = alert_data.get("severity")
    alert.group_key = group_key
    if previous_status in ("acknowledged", "silenced") and status == "firing":
        alert.status = previous_status
    else:
        alert.status = status
    if status == "resolved" and not alert.resolved_at:
        alert.resolved_at = now
    alert.save()
    return alert, previous_status


def create_alert_event(alert_id=None, event_type=None, message=None, user_id=None, group_id=None):
    """Create alert/group event."""

    return AlertEvent.create(
        alert=alert_id,
        group=group_id,
        event_type=event_type,
        message=message,
        user=user_id,
    )


def schedule_alert_group_notification(group, due_at, reason="notification"):
    """Schedule a pending notification for an alert group."""

    if (
        group.notification_pending
        and group.notification_due_at
        and group.notification_due_at <= due_at
    ):
        return group

    group.notification_pending = True
    group.notification_due_at = due_at
    group.notification_reason = reason
    group.updated_at = utc_now()
    group.save(
        only=[
            AlertGroup.notification_pending,
            AlertGroup.notification_due_at,
            AlertGroup.notification_reason,
            AlertGroup.updated_at,
        ]
    )

    return group


def clear_alert_group_notification(group):
    """Clear pending group notification."""

    group.notification_pending = False
    group.notification_due_at = None
    group.notification_reason = None
    group.updated_at = utc_now()
    group.save(
        only=[
            AlertGroup.notification_pending,
            AlertGroup.notification_due_at,
            AlertGroup.notification_reason,
            AlertGroup.updated_at,
        ]
    )

    return group


def mark_alert_group_notification_sent(group, now=None):
    """Mark group notification as sent."""

    now = now or utc_now()

    group.notification_pending = False
    group.notification_due_at = None
    group.notification_reason = None
    group.last_notification_at = now
    group.updated_at = now
    group.save(
        only=[
            AlertGroup.notification_pending,
            AlertGroup.notification_due_at,
            AlertGroup.notification_reason,
            AlertGroup.last_notification_at,
            AlertGroup.updated_at,
        ]
    )

    return group


def list_due_alert_group_notifications(now=None, limit=100):
    """Return groups with due pending notifications."""

    now = now or utc_now()

    return list(
        AlertGroup
        .select()
        .where(
            (AlertGroup.notification_pending == True)
            & (AlertGroup.notification_due_at.is_null(False))
            & (AlertGroup.notification_due_at <= now)
            & (AlertGroup.merged_into.is_null(True))
            & (AlertGroup.status != "merged")
        )
        .order_by(AlertGroup.notification_due_at.asc(), AlertGroup.id.asc())
        .limit(limit)
    )


def create_alert_comment(
    *,
    group_id: int | None = None,
    alert_id: int | None = None,
    user_id: int | None = None,
    body: str,
    source: str = "web",
    author_is_fallback: bool = False,
) -> AlertComment:
    if not group_id and not alert_id:
        raise ValueError("group_id or alert_id is required")

    return AlertComment.create(
        group=group_id,
        alert=alert_id,
        user=user_id,
        body=body,
        source=source,
        author_is_fallback=author_is_fallback,
        created_at=utc_now(),
        updated_at=utc_now(),
    )


def list_group_comments(
    group_id: int,
    *,
    include_deleted: bool = False,
) -> list[AlertComment]:
    query = (
        AlertComment
        .select(AlertComment, User)
        .join(User, JOIN.LEFT_OUTER)
        .switch(AlertComment)
        .where(AlertComment.group == group_id)
        .order_by(AlertComment.created_at.asc(), AlertComment.id.asc())
    )

    if not include_deleted:
        query = query.where(AlertComment.deleted == False)  # noqa: E712

    return list(query)


def list_alert_comments(
    alert_id: int,
    *,
    include_deleted: bool = False,
) -> list[AlertComment]:
    query = (
        AlertComment
        .select(AlertComment, User)
        .join(User, JOIN.LEFT_OUTER)
        .switch(AlertComment)
        .where(AlertComment.alert == alert_id)
        .order_by(AlertComment.created_at.asc(), AlertComment.id.asc())
    )

    if not include_deleted:
        query = query.where(AlertComment.deleted == False)  # noqa: E712

    return list(query)


def get_alert_comment(comment_id: int) -> AlertComment | None:
    return AlertComment.get_or_none(AlertComment.id == comment_id)


def soft_delete_alert_comment(comment_id: int) -> bool:
    updated = (
        AlertComment
        .update(
            deleted=True,
            deleted_at=utc_now(),
            updated_at=utc_now(),
        )
        .where(
            AlertComment.id == comment_id,
            AlertComment.deleted == False,  # noqa: E712
        )
        .execute()
    )

    return bool(updated)


def update_alert_comment(
    comment_id: int,
    *,
    body: str,
) -> AlertComment | None:
    comment = AlertComment.get_or_none(
        AlertComment.id == comment_id,
        AlertComment.deleted == False,  # noqa: E712
    )

    if not comment:
        return None

    comment.body = body
    comment.updated_at = utc_now()
    comment.save(only=[
        AlertComment.body,
        AlertComment.updated_at,
    ])

    return comment


def create_alert_explain_trace(
    *,
    trace_id,
    mode="live",
    source=None,
    dedup_key=None,
    trace_level="full",
    input_summary=None,
    started_at=None,
):
    values = {
        "trace_id": trace_id,
        "mode": mode,
        "trace_level": trace_level,
        "source": source,
        "dedup_key": dedup_key,
        "input_summary": input_summary or {},
    }
    if started_at is not None:
        values["started_at"] = started_at
    return AlertExplainTrace.create(**values)


def create_alert_explain_step(
    *,
    trace,
    position,
    stage,
    code,
    status,
    title,
    message=None,
    data=None,
    created_at=None,
):
    values = {
        "trace": trace,
        "position": position,
        "stage": stage,
        "code": code,
        "status": status,
        "title": title,
        "message": message,
        "data": data or {},
    }
    if created_at is not None:
        values["created_at"] = created_at
    with AlertExplainStep._meta.database.atomic():
        return AlertExplainStep.create(**values)


def create_alert_explain_steps(trace, steps):
    """Persist ordered trace steps in bounded batches, including on SQLite.

    A savepoint protects the caller's transaction if a diagnostic row fails.
    The caller can then fall back to individual rows without an aborted PG
    transaction. Fifty rows stay below older SQLite parameter limits.
    """
    database = AlertExplainStep._meta.database
    with database.atomic():
        for offset in range(0, len(steps), 50):
            rows = [dict(item, trace=trace.id) for item in steps[offset:offset + 50]]
            AlertExplainStep.insert_many(rows).execute()


def attach_alert_explain_trace(trace, *, group=None, alert=None):
    changed = False

    if group and trace.group_id != group.id:
        trace.group = group
        changed = True

    if alert and trace.alert_id != alert.id:
        trace.alert = alert
        changed = True

    if changed:
        trace.save(
            only=[
                AlertExplainTrace.group,
                AlertExplainTrace.alert,
            ]
        )

    return trace


def finish_alert_explain_trace(
    trace,
    *,
    status="completed",
    outcome=None,
    reason=None,
    result=None,
    finished_at=None,
):
    trace.status = status
    trace.outcome = outcome
    trace.reason = reason
    trace.result = result or {}
    trace.finished_at = finished_at or utc_now()

    trace.save(
        only=[
            AlertExplainTrace.status,
            AlertExplainTrace.outcome,
            AlertExplainTrace.reason,
            AlertExplainTrace.result,
            AlertExplainTrace.finished_at,
        ]
    )

    return trace


def get_alert_explain_trace(trace_id):
    return AlertExplainTrace.get_or_none(
        AlertExplainTrace.trace_id == trace_id
    )


def list_alert_explain_traces_for_group(group_id):
    return list(
        AlertExplainTrace
        .select()
        .where(AlertExplainTrace.group == group_id)
        .order_by(AlertExplainTrace.id.desc())
    )


def list_alert_explain_steps(trace):
    return list(
        AlertExplainStep
        .select()
        .where(AlertExplainStep.trace == trace)
        .order_by(AlertExplainStep.position.asc(), AlertExplainStep.id.asc())
    )


def delete_alert_explain_traces_older_than(cutoff):
    stale_trace_ids = (
        AlertExplainTrace
        .select(AlertExplainTrace.id)
        .where(AlertExplainTrace.started_at < cutoff)
    )

    steps_deleted = (
        AlertExplainStep
        .delete()
        .where(AlertExplainStep.trace.in_(stale_trace_ids))
        .execute()
    )

    traces_deleted = (
        AlertExplainTrace
        .delete()
        .where(AlertExplainTrace.id.in_(stale_trace_ids))
        .execute()
    )

    return {
        "traces_deleted": traces_deleted,
        "steps_deleted": steps_deleted,
        "cutoff": cutoff,
    }

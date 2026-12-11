import hashlib
import json
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta

from peewee import fn

from app.modules.db.models import (
    Service,
    ServiceImpactCaptureHead,
    ServiceImpactObservation,
    ServiceImpactSnapshot,
    ServiceImpactSnapshotItem,
)
from app.modules.db.transactions import lock_row, write_transaction
from app.services.serializers.services import serialize_utc_datetime
from app.services.service_catalog.impact import build_service_impact_v2
from app.modules.common import utc_now

IMPACTFUL_STATUSES = {"degraded", "partial_outage", "major_outage", "maintenance", "unknown"}
STATUS_RANK = {
    "disabled": -1,
    "operational": 0,
    "unknown": 1,
    "maintenance": 2,
    "degraded": 3,
    "partial_outage": 4,
    "major_outage": 5,
}


@dataclass(frozen=True)
class SnapshotImpactQuery:
    """Query object used by scheduler-created impact snapshots."""

    team_id: int | None = None
    service_id: int | None = None
    include_disabled: bool = True
    include_operational: bool = True
    include_explanation: bool = True
    include_root_causes: bool = True
    include_blast_radius: bool = True
    include_paths: bool = True
    max_depth: int = 5
    limit: int = 100000
    sort: str = "effective_status"
    order: str = "desc"


def _digest(value):
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(encoded.encode()).hexdigest()


def capture_service_impact_snapshot(query=None, *, team_ids=None, source="manual"):
    """Capture a transition or confirm the current state in the same visibility scope."""
    query = _normalize_snapshot_query(query)
    team_ids = None if team_ids is None else sorted(set(team_ids))
    key = _digest([source, team_ids, asdict(query)])
    while True:
        # Calculate outside the write transaction. If a concurrent capture advanced
        # this stream, read the live state again rather than publishing an older result.
        prior = ServiceImpactCaptureHead.get_or_none(scope_key=key)
        payload = build_service_impact_v2(query, team_ids=team_ids)
        items = sorted(payload["items"], key=lambda item: item["service_id"])
        services = _load_services(item["service_id"] for item in items)
        groups = [(service.id, service.group_id) for service in sorted(services.values(), key=lambda s: s.id)]
        digest = _digest([{**payload, "items": items}, groups])
        with write_transaction():
            if prior is None:
                ServiceImpactCaptureHead.insert(scope_key=key).on_conflict_ignore().execute()
            head = lock_row(ServiceImpactCaptureHead.select().where(ServiceImpactCaptureHead.scope_key == key))
            if head is None or (prior is None and head.snapshot_id is not None):
                continue
            if prior and (head.snapshot_id, head.digest) != (prior.snapshot_id, prior.digest):
                continue
            now = utc_now()
            created = head.snapshot_id is None or head.digest != digest
            if created:
                snapshot = _store_snapshot(query, team_ids, source, payload, items, services, now)
                ServiceImpactCaptureHead.update(snapshot=snapshot, digest=digest).where(
                    ServiceImpactCaptureHead.scope_key == key
                ).execute()
            else:
                snapshot = head.snapshot
            ServiceImpactObservation.insert(snapshot=snapshot, observed_at=now).on_conflict_ignore().execute()
            result = serialize_service_impact_snapshot(snapshot, include_items=True)
            return {**result, "created": created}


def _store_snapshot(query, team_ids, source, payload, items, services, captured_at):
    summary = _build_snapshot_summary(items, payload.get("summary") or {})
    scope = _snapshot_scope(query, team_ids=team_ids)
    snapshot = ServiceImpactSnapshot.create(
        group_id=_single_group_id(services),
        team_id=getattr(query, "team_id", None),
        service_id=getattr(query, "service_id", None),
        source=source,
        scope=scope,
        captured_at=captured_at,
        max_depth=int(getattr(query, "max_depth", 5) or 5),
        include_disabled=bool(getattr(query, "include_disabled", False)),
        include_operational=bool(getattr(query, "include_operational", True)),
        services_count=summary["services"],
        affected_services=summary["affected_services"],
        critical_services=summary["critical_services"],
        major_outage_services=summary["major_outage_services"],
        partial_outage_services=summary["partial_outage_services"],
        degraded_services=summary["degraded_services"],
        maintenance_services=summary["maintenance_services"],
        unknown_services=summary["unknown_services"],
        alert_group_impacted_services=summary["alert_group_impacted_services"],
        dependency_impacted_services=summary["dependency_impacted_services"],
        own_status_impacted_services=summary["own_status_impacted_services"],
        open_alert_groups_total=summary["open_alert_groups_total"],
        critical_open_alert_groups_total=summary["critical_open_alert_groups_total"],
        upstream_issues_total=summary["upstream_issues_total"],
        cycle_detected_count=summary["cycle_detected_count"],
        depth_limited_count=summary["depth_limited_count"],
        summary=summary,
        filters=payload.get("filters") or {},
        payload={key: value for key, value in payload.items() if key not in {"items", "summary", "filters"}},
    )
    for item in items:
        _create_snapshot_item(snapshot, item, services, captured_at)
    return snapshot


def capture_scheduled_service_impact_snapshot(*, retention_days=None):
    """Capture the global scheduler snapshot and optionally prune old snapshots."""
    snapshot = capture_service_impact_snapshot(
        SnapshotImpactQuery(),
        team_ids=None,
        source="scheduler",
    )

    deleted = 0

    if retention_days:
        deleted = cleanup_service_impact_snapshots(retention_days=retention_days)

    return {
        "snapshot": snapshot,
        "items": snapshot["services_count"] if snapshot["created"] else 0,
        "deleted_old_snapshots": deleted,
    }


def list_service_impact_snapshots(query, *, team_ids=None):
    """Return recent snapshots visible in the requested scope."""
    days = int(getattr(query, "days", 7) or 7)
    limit = int(getattr(query, "limit", 50) or 50)
    since = utc_now() - timedelta(days=days)

    snapshots = _snapshot_query(
        since=since,
        team_ids=team_ids,
        requested_team_id=getattr(query, "team_id", None),
        requested_service_id=getattr(query, "service_id", None),
    ).order_by(ServiceImpactSnapshot.captured_at.desc()).limit(limit)

    return {
        "version": 1,
        "items": [serialize_service_impact_snapshot(snapshot) for snapshot in snapshots],
        "window": {
            "days": days,
            "since": serialize_utc_datetime(since),
            "until": serialize_utc_datetime(utc_now()),
        },
        "filters": {
            "team_id": getattr(query, "team_id", None),
            "service_id": getattr(query, "service_id", None),
            "limit": limit,
        },
    }


def build_service_impact_history(query, *, team_ids=None):
    """Build historical impact analytics from persisted snapshot rows."""
    days = int(getattr(query, "days", 30) or 30)
    limit = int(getattr(query, "limit", 25) or 25)
    bucket = getattr(query, "bucket", "day") or "day"
    until = utc_now()
    since = until - timedelta(days=days)

    query_snapshots = _snapshot_query(
        since=since,
        team_ids=team_ids,
        requested_team_id=getattr(query, "team_id", None),
        requested_service_id=getattr(query, "service_id", None),
    ).where(ServiceImpactSnapshot.captured_at <= until)
    observations = ServiceImpactObservation.select(ServiceImpactObservation.id).where(
        ServiceImpactObservation.snapshot == ServiceImpactSnapshot.id
    )
    snapshots = {
        row.id: row for row in query_snapshots.select_extend(fn.EXISTS(observations).alias("has_observations"))
    }
    ranges = {}
    buckets = defaultdict(Counter)

    def observe(snapshot_id, at):
        if snapshot_id not in snapshots:
            return
        span = ranges.setdefault(snapshot_id, _SampleRange(0, at, at))
        span.count += 1
        span.first = min(span.first, at)
        span.last = max(span.last, at)
        buckets[_bucket(at, bucket)][snapshot_id] += 1

    for snapshot in snapshots.values():
        # Older releases stored sampling times only on the snapshot itself.
        if not snapshot.has_observations and snapshot.captured_at >= since:
            observe(snapshot.id, snapshot.captured_at)
    snapshot_ids = query_snapshots.select(ServiceImpactSnapshot.id)
    repeats = ServiceImpactObservation.select(
        ServiceImpactObservation.snapshot, ServiceImpactObservation.observed_at,
    ).where(
        ServiceImpactObservation.snapshot.in_(snapshot_ids),
        ServiceImpactObservation.observed_at.between(since, until),
    )
    for snapshot_id, at in repeats.tuples().iterator():
        observe(snapshot_id, at)
    items = _load_snapshot_items(
        snapshot_ids,
        team_ids=team_ids,
        requested_team_id=getattr(query, "team_id", None),
        requested_service_id=getattr(query, "service_id", None),
    )

    latest_snapshot = snapshots[max(ranges, key=lambda sid: (ranges[sid].last, sid))] if ranges else None
    items = [item for item in items if item.snapshot_id in ranges]
    series = _sample_series(snapshots, items, buckets)

    return {
        "version": 1,
        "window": {
            "days": days,
            "since": serialize_utc_datetime(since),
            "until": serialize_utc_datetime(until),
            "bucket": bucket,
        },
        "summary": _history_summary(snapshots, items, ranges, latest_snapshot),
        "series": series,
        "top_services": _top_historically_affected_services(items, ranges, limit=limit),
        "latest_snapshot": serialize_service_impact_snapshot(latest_snapshot) if latest_snapshot else None,
        "filters": {
            "team_id": getattr(query, "team_id", None),
            "service_id": getattr(query, "service_id", None),
            "days": days,
            "bucket": bucket,
            "limit": limit,
        },
    }


def cleanup_service_impact_snapshots(*, retention_days):
    """Expire bounded batches; keep a state as long as it has a recent observation."""
    if int(retention_days) <= 0:
        return 0
    cutoff = utc_now() - timedelta(days=int(retention_days))
    recent = ServiceImpactObservation.select(ServiceImpactObservation.id).where(
        ServiceImpactObservation.snapshot == ServiceImpactSnapshot.id,
        ServiceImpactObservation.observed_at >= cutoff,
    )
    expired = (ServiceImpactSnapshot.captured_at < cutoff) & ~fn.EXISTS(recent)
    deleted = 0
    while True:
        with write_transaction():
            ids = [row.id for row in ServiceImpactSnapshot.select(ServiceImpactSnapshot.id)
                   .where(expired).order_by(ServiceImpactSnapshot.id).limit(32)]
            if not ids:
                break
            heads = ServiceImpactCaptureHead.select().where(ServiceImpactCaptureHead.snapshot.in_(ids))
            for head in heads.order_by(ServiceImpactCaptureHead.scope_key):
                lock_row(ServiceImpactCaptureHead.select().where(ServiceImpactCaptureHead.scope_key == head.scope_key))
            # Recheck after locking so a concurrent confirmation survives cleanup.
            deleted += ServiceImpactSnapshot.delete().where(ServiceImpactSnapshot.id.in_(ids), expired).execute()

    while True:
        with write_transaction():
            old = ServiceImpactObservation.select(ServiceImpactObservation.id).where(
                ServiceImpactObservation.observed_at < cutoff
            ).limit(500)
            ids = [row.id for row in old]
            if not ids:
                break
            ServiceImpactObservation.delete().where(ServiceImpactObservation.id.in_(ids)).execute()
    return deleted


def serialize_service_impact_snapshot(snapshot, *, include_items=False):
    if not snapshot:
        return None

    data = {
        "id": snapshot.id,
        "uid": str(snapshot.uid),
        "group_id": snapshot.group_id,
        "team_id": snapshot.team_id,
        "service_id": snapshot.service_id,
        "source": snapshot.source,
        "scope": snapshot.scope,
        "captured_at": serialize_utc_datetime(snapshot.captured_at),
        "max_depth": snapshot.max_depth,
        "include_disabled": snapshot.include_disabled,
        "include_operational": snapshot.include_operational,
        "services_count": snapshot.services_count,
        "affected_services": snapshot.affected_services,
        "critical_services": snapshot.critical_services,
        "major_outage_services": snapshot.major_outage_services,
        "partial_outage_services": snapshot.partial_outage_services,
        "degraded_services": snapshot.degraded_services,
        "maintenance_services": snapshot.maintenance_services,
        "unknown_services": snapshot.unknown_services,
        "alert_group_impacted_services": snapshot.alert_group_impacted_services,
        "dependency_impacted_services": snapshot.dependency_impacted_services,
        "own_status_impacted_services": snapshot.own_status_impacted_services,
        "open_alert_groups_total": snapshot.open_alert_groups_total,
        "critical_open_alert_groups_total": snapshot.critical_open_alert_groups_total,
        "upstream_issues_total": snapshot.upstream_issues_total,
        "cycle_detected_count": snapshot.cycle_detected_count,
        "depth_limited_count": snapshot.depth_limited_count,
        "summary": snapshot.summary or {},
        "filters": snapshot.filters or {},
    }

    if include_items:
        data["items"] = [
            serialize_service_impact_snapshot_item(item)
            for item in snapshot.items.order_by(ServiceImpactSnapshotItem.service_name.asc())
        ]

    return data


def serialize_service_impact_snapshot_item(item):
    return {
        "id": item.id,
        "snapshot_id": item.snapshot_id,
        "group_id": item.group_id,
        "team_id": item.team_id,
        "service_id": item.service_id,
        "captured_at": serialize_utc_datetime(item.captured_at),
        "service_slug": item.service_slug,
        "service_name": item.service_name,
        "team_slug": item.team_slug,
        "team_name": item.team_name,
        "criticality": item.criticality,
        "tier": item.tier,
        "own_status": item.own_status,
        "alert_impact_status": item.alert_impact_status,
        "dependency_impact_status": item.dependency_impact_status,
        "effective_status": item.effective_status,
        "primary_reason": item.primary_reason,
        "open_alert_groups": item.open_alert_groups,
        "critical_open_alert_groups": item.critical_open_alert_groups,
        "upstream_issues_count": item.upstream_issues_count,
        "blast_radius_direct": item.blast_radius_direct,
        "blast_radius_total": item.blast_radius_total,
        "blast_radius_critical": item.blast_radius_critical,
        "blast_radius_tier_1": item.blast_radius_tier_1,
        "cycle_detected": item.cycle_detected,
        "depth_limited": item.depth_limited,
        "root_causes": item.root_causes or [],
        "explanation": item.explanation,
        "blast_radius": item.blast_radius,
        "payload": _original_item(item),
    }


_ITEM_COLUMNS = (
    "service_slug", "service_name", "team_slug", "team_name", "criticality", "tier",
    "own_status", "alert_impact_status", "dependency_impact_status", "effective_status",
    "primary_reason", "open_alert_groups", "critical_open_alert_groups", "upstream_issues_count",
    "cycle_detected", "depth_limited", "root_causes", "explanation", "blast_radius",
)


def _same_json(left, right):
    """Compare JSON values without treating true, 1 and 1.0 as interchangeable."""
    if left is right:
        return True
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return left.keys() == right.keys() and all(_same_json(left[k], right[k]) for k in left)
    if isinstance(left, list):
        return len(left) == len(right) and all(_same_json(a, b) for a, b in zip(left, right, strict=True))
    return left == right


def _pack_item(row, original):
    """Keep only values not already stored in immutable snapshot columns.

    The historical team and service IDs stay in the payload because the FK
    columns may be set to NULL later. Preserve missing keys and legacy overrides.
    """
    columns = [key for key in _ITEM_COLUMNS if key in original and _same_json(original[key], getattr(row, key))]
    return {"_impact_columns": columns, "extra": {k: v for k, v in original.items() if k not in columns}}


def _is_packed_item(stored):
    return (
        isinstance(stored, dict) and stored.keys() == {"_impact_columns", "extra"}
        and isinstance(stored["extra"], dict) and isinstance(stored["_impact_columns"], list)
        and all(key in _ITEM_COLUMNS for key in stored["_impact_columns"])
    )


def _original_item(row):
    stored = row.payload or {}
    if not _is_packed_item(stored):
        return stored
    return {**{key: getattr(row, key) for key in stored["_impact_columns"]}, **stored["extra"]}


def _normalize_snapshot_query(query):
    if query is None:
        return SnapshotImpactQuery()
    if isinstance(query, SnapshotImpactQuery):
        return query
    defaults = asdict(SnapshotImpactQuery(include_disabled=False, limit=100))
    if isinstance(query, dict):
        return SnapshotImpactQuery(**{name: query.get(name, value) for name, value in defaults.items()})
    return SnapshotImpactQuery(**{name: getattr(query, name, value) for name, value in defaults.items()})


def _snapshot_scope(query, *, team_ids=None):
    if getattr(query, "service_id", None):
        return "service"
    if getattr(query, "team_id", None):
        return "team"
    if team_ids is not None:
        return "allowed_teams"
    return "all"


def _load_services(service_ids):
    service_ids = [service_id for service_id in service_ids if service_id]

    services = {}
    for start in range(0, len(service_ids), 500):
        query = Service.select(Service.id, Service.group, Service.team).where(
            Service.id.in_(service_ids[start:start + 500])
        )
        services.update((service.id, service) for service in query)
    return services


def _single_group_id(services):
    group_ids = {service.group_id for service in services.values() if service.group_id}
    return next(iter(group_ids)) if len(group_ids) == 1 else None


def _create_snapshot_item(snapshot, item, services, captured_at):
    service_id = item.get("service_id")
    service = services.get(service_id)
    blast_radius = item.get("blast_radius") or {}

    row = ServiceImpactSnapshotItem(
        snapshot=snapshot,
        group_id=service.group_id if service else None,
        team_id=item.get("team_id") or (service.team_id if service else None),
        service_id=service_id,
        captured_at=captured_at,
        service_slug=item.get("service_slug"),
        service_name=item.get("service_name"),
        team_slug=item.get("team_slug"),
        team_name=item.get("team_name"),
        criticality=item.get("criticality"),
        tier=item.get("tier"),
        own_status=item.get("own_status") or "unknown",
        alert_impact_status=item.get("alert_impact_status") or "operational",
        dependency_impact_status=item.get("dependency_impact_status") or "operational",
        effective_status=item.get("effective_status") or "unknown",
        primary_reason=item.get("primary_reason") or "unknown",
        open_alert_groups=int(item.get("open_alert_groups") or 0),
        critical_open_alert_groups=int(item.get("critical_open_alert_groups") or 0),
        upstream_issues_count=int(item.get("upstream_issues_count") or 0),
        blast_radius_direct=int(blast_radius.get("direct_downstream") or 0),
        blast_radius_total=int(blast_radius.get("transitive_downstream") or 0),
        blast_radius_critical=int(blast_radius.get("critical_downstream") or 0),
        blast_radius_tier_1=int(blast_radius.get("tier_1_downstream") or 0),
        cycle_detected=bool(item.get("cycle_detected")),
        depth_limited=bool(item.get("depth_limited")),
        root_causes=item.get("root_causes") or [],
        explanation=item.get("explanation"),
        blast_radius=blast_radius,
    )
    row.payload = _pack_item(row, item)
    row.save(force_insert=True)


def _build_snapshot_summary(items, impact_summary):
    status_counter = Counter(item.get("effective_status") or "unknown" for item in items)
    reason_counter = Counter(item.get("primary_reason") or "unknown" for item in items)

    return {
        "services": len(items),
        "affected_services": sum(1 for item in items if _is_affected(item.get("effective_status"))),
        "critical_services": status_counter.get("major_outage", 0),
        "major_outage_services": status_counter.get("major_outage", 0),
        "partial_outage_services": status_counter.get("partial_outage", 0),
        "degraded_services": status_counter.get("degraded", 0),
        "maintenance_services": status_counter.get("maintenance", 0),
        "unknown_services": status_counter.get("unknown", 0),
        "alert_group_impacted_services": reason_counter.get("alert_group", 0),
        "dependency_impacted_services": reason_counter.get("upstream_dependency", 0),
        "own_status_impacted_services": reason_counter.get("own_status", 0),
        "open_alert_groups_total": sum(int(item.get("open_alert_groups") or 0) for item in items),
        "critical_open_alert_groups_total": sum(int(item.get("critical_open_alert_groups") or 0) for item in items),
        "upstream_issues_total": sum(int(item.get("upstream_issues_count") or 0) for item in items),
        "cycle_detected_count": sum(1 for item in items if item.get("cycle_detected")),
        "depth_limited_count": sum(1 for item in items if item.get("depth_limited")),
        "by_effective_status": dict(status_counter),
        "by_primary_reason": dict(reason_counter),
        "impact_summary": impact_summary,
    }


def _snapshot_query(*, since, team_ids=None, requested_team_id=None, requested_service_id=None):
    recent = ServiceImpactObservation.select(ServiceImpactObservation.snapshot).where(
        ServiceImpactObservation.observed_at >= since
    )
    # Legacy headers can contain the entire graph, which list/history never return.
    fields = [f for f in ServiceImpactSnapshot._meta.sorted_fields if f.name != "payload"]
    query = ServiceImpactSnapshot.select(*fields).where(
        (ServiceImpactSnapshot.captured_at >= since) | ServiceImpactSnapshot.id.in_(recent)
    )

    if requested_service_id:
        matching_snapshot_ids = ServiceImpactSnapshotItem.select(ServiceImpactSnapshotItem.snapshot_id).where(
            ServiceImpactSnapshotItem.service == requested_service_id
        )
        query = query.where(ServiceImpactSnapshot.id.in_(matching_snapshot_ids))
    elif requested_team_id:
        matching_snapshot_ids = ServiceImpactSnapshotItem.select(ServiceImpactSnapshotItem.snapshot_id).where(
            ServiceImpactSnapshotItem.team == requested_team_id
        )
        query = query.where(ServiceImpactSnapshot.id.in_(matching_snapshot_ids))
    elif team_ids is not None:
        team_ids = list(team_ids)
        if not team_ids:
            return ServiceImpactSnapshot.select().where(False)
        matching_snapshot_ids = ServiceImpactSnapshotItem.select(ServiceImpactSnapshotItem.snapshot_id).where(
            ServiceImpactSnapshotItem.team.in_(team_ids)
        )
        query = query.where(ServiceImpactSnapshot.id.in_(matching_snapshot_ids))

    return query


def _load_snapshot_items(snapshot_ids, *, team_ids=None, requested_team_id=None, requested_service_id=None):
    model = ServiceImpactSnapshotItem
    query = model.select(
        model.snapshot, model.team, model.service, model.service_slug, model.service_name,
        model.team_slug, model.team_name, model.effective_status, model.primary_reason,
        model.open_alert_groups, model.critical_open_alert_groups, model.upstream_issues_count, model.blast_radius_total,
    ).where(model.snapshot.in_(snapshot_ids))

    if requested_service_id:
        query = query.where(ServiceImpactSnapshotItem.service == requested_service_id)
    elif requested_team_id:
        query = query.where(ServiceImpactSnapshotItem.team == requested_team_id)
    elif team_ids is not None:
        team_ids = list(team_ids)
        if not team_ids:
            return []
        query = query.where(ServiceImpactSnapshotItem.team.in_(team_ids))

    return list(query.order_by(ServiceImpactSnapshotItem.captured_at.asc()))


@dataclass
class _SampleRange:
    count: int
    first: datetime
    last: datetime


def _history_summary(snapshots, items, ranges, latest):
    total = sum(span.count for span in ranges.values())
    service_samples = sum(ranges[item.snapshot_id].count for item in items)
    affected = sum(ranges[item.snapshot_id].count for item in items if _is_affected(item.effective_status))
    states = [snapshots[sid] for sid in ranges]
    return {
        "snapshots": total,
        "services_observed": len({item.service_id for item in items if item.service_id}),
        "affected_service_samples": affected,
        "affected_sample_ratio": round(affected / service_samples, 4) if service_samples else 0,
        "latest_snapshot_at": serialize_utc_datetime(ranges[latest.id].last) if latest else None,
        "latest_services": latest.services_count if latest else 0,
        "latest_affected_services": latest.affected_services if latest else 0,
        "latest_critical_services": latest.critical_services if latest else 0,
        "max_affected_services": max((row.affected_services for row in states), default=0),
        "max_critical_services": max((row.critical_services for row in states), default=0),
        "avg_affected_services": round(sum(row.affected_services * ranges[row.id].count for row in states) / total, 2) if total else 0,
        "latest_by_effective_status": (latest.summary or {}).get("by_effective_status", {}) if latest else {},
        "latest_by_primary_reason": (latest.summary or {}).get("by_primary_reason", {}) if latest else {},
    }


def _sample_series(snapshots, items, buckets):
    """Weight each state by actual observations, including across day/hour boundaries."""
    statuses = defaultdict(Counter)
    reasons = defaultdict(Counter)
    for item in items:
        statuses[item.snapshot_id][item.effective_status or "unknown"] += 1
        reasons[item.snapshot_id][item.primary_reason or "unknown"] += 1

    impact_series, status_series, reason_series = [], [], []
    for when, counts in sorted(buckets.items()):
        total = sum(counts.values())
        impact = {"bucket": when, "snapshots": total}
        for key, field in (
            ("services_avg", "services_count"), ("affected_avg", "affected_services"),
            ("alert_group_avg", "alert_group_impacted_services"),
            ("dependency_avg", "dependency_impacted_services"), ("own_status_avg", "own_status_impacted_services"),
        ):
            impact[key] = round(sum(getattr(snapshots[sid], field) * n for sid, n in counts.items()) / total, 2)
        for key, field in (("affected_max", "affected_services"), ("critical_max", "critical_services"),
                           ("open_alert_groups_max", "open_alert_groups_total")):
            impact[key] = max(getattr(snapshots[sid], field) for sid in counts)
        impact_series.append(impact)
        for source, keys, result in (
            (statuses, STATUS_RANK, status_series),
            (reasons, ("alert_group", "upstream_dependency", "own_status", "maintenance", "unknown"), reason_series),
        ):
            # Empty or entirely inaccessible snapshots have no service samples.
            visible = [(sid, n) for sid, n in counts.items() if sid in source]
            if visible:
                result.append({"bucket": when, **{
                    key: sum(source[sid][key] * n for sid, n in visible) for key in keys
                }})
    return {"impact_by_bucket": impact_series, "status_by_bucket": status_series, "reason_by_bucket": reason_series}


def _top_historically_affected_services(items, ranges, *, limit):
    grouped = defaultdict(list)

    for item in items:
        if item.service_id:
            grouped[item.service_id].append(item)

    rows = []

    for service_id, service_items in grouped.items():
        service_items.sort(key=lambda item: ranges[item.snapshot_id].last)
        affected_items = [item for item in service_items if _is_affected(item.effective_status)]
        last = service_items[-1]
        worst = max(service_items, key=lambda item: _status_rank(item.effective_status))
        reason_counts = Counter()
        for item in affected_items:
            reason_counts[item.primary_reason or "unknown"] += ranges[item.snapshot_id].count
        samples = sum(ranges[item.snapshot_id].count for item in service_items)
        affected = sum(reason_counts.values())

        rows.append({
            "service_id": service_id,
            "service_slug": last.service_slug,
            "service_name": last.service_name,
            "team_id": last.team_id,
            "team_slug": last.team_slug,
            "team_name": last.team_name,
            "samples": samples,
            "affected_samples": affected,
            "affected_percent": round(affected / samples * 100, 2),
            "first_affected_at": serialize_utc_datetime(min(ranges[i.snapshot_id].first for i in affected_items)) if affected_items else None,
            "last_affected_at": serialize_utc_datetime(ranges[affected_items[-1].snapshot_id].last) if affected_items else None,
            "last_seen_at": serialize_utc_datetime(ranges[last.snapshot_id].last),
            "last_effective_status": last.effective_status,
            "last_primary_reason": last.primary_reason,
            "worst_effective_status": worst.effective_status,
            "max_open_alert_groups": max(item.open_alert_groups for item in service_items),
            "max_critical_open_alert_groups": max(item.critical_open_alert_groups for item in service_items),
            "max_upstream_issues": max(item.upstream_issues_count for item in service_items),
            "max_blast_radius_total": max(item.blast_radius_total for item in service_items),
            "primary_reasons": dict(reason_counts),
        })

    rows.sort(
        key=lambda row: (
            row["affected_samples"],
            _status_rank(row["worst_effective_status"]),
            row["max_open_alert_groups"],
            row["max_upstream_issues"],
        ),
        reverse=True,
    )

    return rows[:limit]


def _bucket(value, bucket):
    if bucket == "hour":
        return value.strftime("%Y-%m-%dT%H:00:00Z")
    return value.strftime("%Y-%m-%d")


def _is_affected(status):
    return status in IMPACTFUL_STATUSES


def _status_rank(status):
    return STATUS_RANK.get(status or "unknown", 0)

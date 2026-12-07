from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from threading import Barrier, Event, Lock
from types import SimpleNamespace

import pytest

from app.modules.db.models import (
    ServiceImpactCaptureHead,
    ServiceImpactObservation,
    ServiceImpactSnapshot,
    ServiceImpactSnapshotItem,
)
from app.services.service_catalog import impact_compaction, impact_snapshots
from tests.factories import (
    create_group,
    create_impact_alert_group,
    create_service,
    create_service_dependency,
    create_team,
)
from app.modules.common import utc_now


def _impact_query(**overrides):
    values = {
        "team_id": None,
        "service_id": None,
        "include_disabled": False,
        "include_operational": True,
        "include_explanation": True,
        "include_root_causes": True,
        "include_blast_radius": True,
        "include_paths": True,
        "max_depth": 5,
        "limit": 100,
        "sort": "effective_status",
        "order": "desc",
        "bucket": "day",
        "days": 30,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def _create_cloud_catalog():
    group = create_group(name="Operations", slug="ops")
    team = create_team(group, name="Cloud OPS", slug="cloud")
    postgres = create_service(
        team,
        name="Cloud Postgres",
        slug="cloud-pgsql",
        service_type="database",
        criticality="critical",
        tier="tier_1",
        status="major_outage",
    )
    api = create_service(
        team,
        name="Cloud API",
        slug="cloud-api",
        service_type="api",
        criticality="high",
        tier="tier_2",
        status="operational",
    )
    create_service_dependency(
        service=api,
        depends_on_service=postgres,
        dependency_type="hard",
        criticality="required",
    )
    create_impact_alert_group(
        team=team,
        service=postgres,
        status="firing",
        severity="critical",
        alertname="PostgresDown",
        summary="Postgres is unavailable",
    )
    return SimpleNamespace(group=group, team=team, postgres=postgres, api=api)


def _create_snapshot(*, team, captured_at, services_count=1, affected_services=1, **fields):
    values = {
        "team": team,
        "source": "scheduler",
        "captured_at": captured_at,
        "services_count": services_count,
        "affected_services": affected_services,
        "summary": {},
        "filters": {},
        "payload": {},
    }
    values.update(fields)
    return ServiceImpactSnapshot.create(**values)


def _create_snapshot_item(snapshot, service, *, effective_status, primary_reason, **fields):
    values = {
        "snapshot": snapshot,
        "group": service.group,
        "team": service.team,
        "service": service,
        "captured_at": snapshot.captured_at,
        "service_slug": service.slug,
        "service_name": service.name,
        "team_slug": service.team.slug,
        "team_name": service.team.name,
        "effective_status": effective_status,
        "primary_reason": primary_reason,
    }
    values.update(fields)
    return ServiceImpactSnapshotItem.create(**values)


def test_capture_service_impact_snapshot_uses_current_impact_data(db):
    catalog = _create_cloud_catalog()

    snapshot = impact_snapshots.capture_service_impact_snapshot(
        _impact_query(team_id=catalog.team.id),
        team_ids=[catalog.team.id],
        source="manual",
    )

    assert snapshot["source"] == "manual"
    assert snapshot["scope"] == "team"
    assert snapshot["team_id"] == catalog.team.id
    assert snapshot["services_count"] == 2
    assert snapshot["affected_services"] == 2
    assert snapshot["major_outage_services"] == 2
    assert snapshot["own_status_impacted_services"] == 1
    assert snapshot["dependency_impacted_services"] == 1
    assert snapshot["open_alert_groups_total"] == 1
    assert snapshot["critical_open_alert_groups_total"] == 1
    assert len(snapshot["items"]) == 2

    api_item = ServiceImpactSnapshotItem.get(
        ServiceImpactSnapshotItem.service == catalog.api.id
    )
    assert api_item.effective_status == "major_outage"
    assert api_item.primary_reason == "upstream_dependency"
    assert api_item.upstream_issues_count == 1
    assert api_item.root_causes[0]["service_id"] == catalog.postgres.id
    assert "items" not in api_item.snapshot.payload
    assert "explanation" not in api_item.payload["extra"]
    original = next(row["payload"] for row in snapshot["items"] if row["service_id"] == catalog.api.id)
    assert original["service_slug"] == "cloud-api"
    assert original["explanation"] == api_item.explanation


def test_list_service_impact_snapshots_filters_by_readable_items(db):
    catalog = _create_cloud_catalog()

    other_group = create_group(name="Other", slug="other")
    other_team = create_team(other_group, name="Other Team", slug="other-team")
    other_service = create_service(other_team, name="Other API", slug="other-api")

    visible_snapshot = _create_snapshot(
        team=catalog.team,
        captured_at=utc_now(),
    )
    _create_snapshot_item(
        visible_snapshot,
        catalog.api,
        effective_status="major_outage",
        primary_reason="upstream_dependency",
    )

    hidden_snapshot = _create_snapshot(
        team=other_team,
        captured_at=utc_now(),
    )
    _create_snapshot_item(
        hidden_snapshot,
        other_service,
        effective_status="degraded",
        primary_reason="own_status",
    )

    result = impact_snapshots.list_service_impact_snapshots(
        _impact_query(days=7, limit=50),
        team_ids=[catalog.team.id],
    )

    assert [item["id"] for item in result["items"]] == [visible_snapshot.id]


def test_build_service_impact_history_aggregates_snapshots_and_top_services(db):
    catalog = _create_cloud_catalog()
    first_captured_at = utc_now() - timedelta(hours=2)
    second_captured_at = utc_now() - timedelta(hours=1)

    first = _create_snapshot(
        team=catalog.team,
        captured_at=first_captured_at,
        services_count=2,
        affected_services=1,
        dependency_impacted_services=1,
        open_alert_groups_total=1,
        summary={
            "by_effective_status": {"major_outage": 1, "operational": 1},
            "by_primary_reason": {"upstream_dependency": 1},
        },
    )
    second = _create_snapshot(
        team=catalog.team,
        captured_at=second_captured_at,
        services_count=2,
        affected_services=2,
        critical_services=1,
        major_outage_services=1,
        own_status_impacted_services=1,
        dependency_impacted_services=1,
        open_alert_groups_total=3,
        summary={
            "by_effective_status": {"major_outage": 1, "degraded": 1},
            "by_primary_reason": {"own_status": 1, "upstream_dependency": 1},
        },
    )

    _create_snapshot_item(
        first,
        catalog.api,
        effective_status="major_outage",
        primary_reason="upstream_dependency",
        open_alert_groups=1,
    )
    _create_snapshot_item(
        second,
        catalog.api,
        effective_status="degraded",
        primary_reason="upstream_dependency",
        open_alert_groups=1,
        upstream_issues_count=1,
    )
    _create_snapshot_item(
        second,
        catalog.postgres,
        effective_status="major_outage",
        primary_reason="own_status",
        open_alert_groups=2,
        critical_open_alert_groups=1,
    )

    result = impact_snapshots.build_service_impact_history(
        _impact_query(days=7, bucket="hour", limit=10),
        team_ids=[catalog.team.id],
    )

    assert result["summary"]["snapshots"] == 2
    assert result["summary"]["latest_affected_services"] == 2
    assert result["summary"]["max_affected_services"] == 2
    assert len(result["series"]["impact_by_bucket"]) == 2
    assert result["series"]["impact_by_bucket"][-1]["affected_max"] == 2
    assert result["series"]["reason_by_bucket"][-1]["own_status"] == 1
    assert result["top_services"][0]["service_id"] == catalog.api.id
    assert result["top_services"][0]["affected_samples"] == 2
    assert result["latest_snapshot"]["id"] == second.id


def test_cleanup_service_impact_snapshots_deletes_old_rows(db):
    catalog = _create_cloud_catalog()

    old_snapshot = _create_snapshot(
        team=catalog.team,
        captured_at=utc_now() - timedelta(days=40),
    )
    _create_snapshot_item(
        old_snapshot,
        catalog.api,
        effective_status="degraded",
        primary_reason="upstream_dependency",
    )

    fresh_snapshot = _create_snapshot(
        team=catalog.team,
        captured_at=utc_now(),
        affected_services=0,
    )
    _create_snapshot_item(
        fresh_snapshot,
        catalog.postgres,
        effective_status="operational",
        primary_reason="none",
    )

    deleted = impact_snapshots.cleanup_service_impact_snapshots(retention_days=30)

    assert deleted == 1
    assert ServiceImpactSnapshot.select().where(ServiceImpactSnapshot.id == old_snapshot.id).count() == 0
    assert ServiceImpactSnapshotItem.select().where(ServiceImpactSnapshotItem.snapshot == old_snapshot).count() == 0
    assert ServiceImpactSnapshot.select().where(ServiceImpactSnapshot.id == fresh_snapshot.id).count() == 1


def test_create_service_impact_snapshot_api_returns_created_snapshot(
    client,
    auth_headers,
    db,
):
    catalog = _create_cloud_catalog()

    response = client.post(
        "/api/services/impact/snapshots",
        json={"team_id": catalog.team.id, "include_operational": True},
        headers=auth_headers,
    )

    assert response.status_code == 201
    payload = response.get_json()
    assert payload["source"] == "manual"
    assert payload["scope"] == "team"
    assert payload["team_id"] == catalog.team.id
    assert payload["services_count"] == 2
    assert payload["affected_services"] == 2
    assert len(payload["items"]) == 2
    repeat = client.post(
        "/api/services/impact/snapshots",
        json={"team_id": catalog.team.id, "include_operational": True},
        headers=auth_headers,
    )
    assert repeat.status_code == 200
    assert repeat.get_json() == {**payload, "created": False}


def test_only_consecutive_equal_states_within_same_scope_share_a_snapshot(db, monkeypatch):
    catalog = _create_cloud_catalog()
    query = _impact_query()
    capture = impact_snapshots.capture_service_impact_snapshot
    first = capture(query, team_ids=[catalog.team.id])
    builder = impact_snapshots.build_service_impact_v2

    def reverse_items(*args, **kwargs):
        payload = builder(*args, **kwargs)
        payload["items"].reverse()
        return payload

    monkeypatch.setattr(impact_snapshots, "build_service_impact_v2", reverse_items)
    repeat = capture(query, team_ids=[catalog.team.id, catalog.team.id])
    assert repeat == {**first, "created": False}
    assert ServiceImpactSnapshotItem.select().count() == 2
    assert capture(query, team_ids=None)["id"] != first["id"]
    assert capture(query, team_ids=[catalog.team.id], source="scheduler")["id"] != first["id"]
    assert capture(_impact_query(max_depth=2), team_ids=[catalog.team.id])["id"] != first["id"]

    catalog.api.name = "Renamed API"
    catalog.api.save()
    changed = capture(query, team_ids=[catalog.team.id])
    assert changed["created"] and changed["id"] != first["id"]
    catalog.api.name = "Cloud API"
    catalog.api.save()
    restored = capture(query, team_ids=[catalog.team.id])
    assert restored["created"] and restored["id"] not in (first["id"], changed["id"])


def test_history_and_retention_use_actual_observations_across_a_gap(db, monkeypatch):
    catalog = _create_cloud_catalog()
    start = datetime(2026, 8, 1, 23, 55)
    now = start
    monkeypatch.setattr(impact_snapshots, "utc_now", lambda: now)
    first = impact_snapshots.capture_scheduled_service_impact_snapshot()
    assert first["items"] == 2
    for now in [start + timedelta(days=4), start + timedelta(days=4, minutes=10)]:
        repeat = impact_snapshots.capture_scheduled_service_impact_snapshot()
        assert repeat["snapshot"]["id"] == first["snapshot"]["id"] and repeat["items"] == 0
        assert ServiceImpactObservation.get(observed_at=now).snapshot_id == first["snapshot"]["id"]
    impact_snapshots.capture_scheduled_service_impact_snapshot()
    assert ServiceImpactObservation.select().count() == 3
    assert impact_snapshots.cleanup_service_impact_snapshots(retention_days=2) == 0
    assert ServiceImpactObservation.select().count() == 2
    history = impact_snapshots.build_service_impact_history(_impact_query(days=7), team_ids=[catalog.team.id])
    assert history["summary"]["snapshots"] == 2
    assert history["summary"]["affected_service_samples"] == 4
    assert history["top_services"][0]["affected_samples"] == 2
    assert max(row["max_critical_open_alert_groups"] for row in history["top_services"]) == 1
    assert [(row["bucket"], row["snapshots"]) for row in history["series"]["impact_by_bucket"]] == [
        ("2026-08-05", 1), ("2026-08-06", 1),
    ]
    assert history["latest_snapshot"]["id"] == first["snapshot"]["id"]
    now += timedelta(days=5)
    assert impact_snapshots.cleanup_service_impact_snapshots(retention_days=2) == 1
    assert ServiceImpactObservation.select().count() == 0
    assert impact_snapshots.capture_scheduled_service_impact_snapshot()["snapshot"]["created"]


def test_concurrent_first_capture_writes_one_graph(db, monkeypatch):
    _create_cloud_catalog()
    barrier = Barrier(2)
    lock = Lock()
    builds = 0
    builder = impact_snapshots.build_service_impact_v2

    def overlapping_build(*args, **kwargs):
        nonlocal builds
        payload = builder(*args, **kwargs)
        with lock:
            builds += 1
            wait = builds <= 2
        if wait:
            barrier.wait(timeout=10)
        return payload

    monkeypatch.setattr(impact_snapshots, "build_service_impact_v2", overlapping_build)

    def capture():
        with db.connection_context():
            return impact_snapshots.capture_service_impact_snapshot()

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(capture) for _ in range(2)]
        results = [future.result(timeout=20) for future in futures]
    assert len({result["id"] for result in results}) == 1
    assert sum(result["created"] for result in results) == 1
    assert ServiceImpactSnapshotItem.select().count() == 2


def test_slow_capture_cannot_publish_stale_state_after_a_transition(db, monkeypatch):
    catalog = _create_cloud_catalog()
    capture = impact_snapshots.capture_service_impact_snapshot
    first = capture()
    built, resume = Event(), Event()
    builder = impact_snapshots.build_service_impact_v2

    def delayed_builder(*args, **kwargs):
        result = builder(*args, **kwargs)
        if not built.is_set():
            built.set()
            assert resume.wait(timeout=10)
        return result

    monkeypatch.setattr(impact_snapshots, "build_service_impact_v2", delayed_builder)

    def slow_capture():
        with db.connection_context():
            return capture()

    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(slow_capture)
        try:
            assert built.wait(timeout=10)
            catalog.api.name = "Changed while sampling"
            catalog.api.save()
            newer = capture()
        finally:
            resume.set()
        retried = future.result(timeout=10)
    assert newer["id"] != first["id"]
    assert retried == {**newer, "created": False}
    assert ServiceImpactSnapshot.select().count() == 2


def test_failed_capture_rolls_back_items_and_state_before_retry(db, monkeypatch):
    _create_cloud_catalog()
    create_item = impact_snapshots._create_snapshot_item

    def fail_after_write(*args):
        create_item(*args)
        raise RuntimeError("interrupted capture")

    with monkeypatch.context() as patch:
        patch.setattr(impact_snapshots, "_create_snapshot_item", fail_after_write)
        with pytest.raises(RuntimeError, match="interrupted capture"):
            impact_snapshots.capture_service_impact_snapshot()
    assert ServiceImpactSnapshot.select().count() == ServiceImpactSnapshotItem.select().count() == 0
    assert not ServiceImpactCaptureHead.select().exists()
    assert impact_snapshots.capture_service_impact_snapshot()["created"]


def test_compaction_estimate_apply_and_retry_preserve_legacy_history(db, monkeypatch):
    catalog = _create_cloud_catalog()
    snapshots = []
    originals = []
    for distinct_header in [False, True]:
        snapshot = _create_snapshot(team=catalog.team, captured_at=utc_now(), summary={"impact_summary": {}})
        explanation = {"path": ["Cloud API"] * 100}
        row = _create_snapshot_item(snapshot, catalog.api, effective_status="degraded",
                                    primary_reason="upstream_dependency", explanation=explanation)
        raw = {"service_id": catalog.api.id, "service_name": "historical override", "future_field": True,
               "explanation": explanation, "cycle_detected": 0}
        row.payload = raw
        row.save()
        snapshot.payload = {"version": 2, "items": [{**raw, "future_field": 1} if distinct_header else raw],
                            "filters": {}, "summary": {}, "unknown": ["keep"]}
        snapshot.save()
        snapshots.append(snapshot)
        originals.append(impact_snapshots.serialize_service_impact_snapshot(snapshot, include_items=True))

    compact = impact_compaction.compact_service_impact_history
    estimate = compact(limit=1)
    assert estimate["examined"] == estimate["rewritten_items"] == estimate["rewritten_snapshots"] == 1
    assert estimate["json_bytes_saved"] > 0
    assert ServiceImpactSnapshot.get_by_id(snapshots[0].id).payload == snapshots[0].payload
    with monkeypatch.context() as patch:
        def fail_header_update(*args, **kwargs):
            raise RuntimeError("interrupted rewrite")

        patch.setattr(ServiceImpactSnapshot, "save", fail_header_update)
        with pytest.raises(RuntimeError, match="interrupted rewrite"):
            compact(apply=True, limit=1)
    assert compact(limit=1) == estimate
    report = compact(apply=True, limit=1)
    assert report == {**estimate, "applied": True}
    assert compact(apply=True, after_id=report["last_id"])["rewritten_items"] == 1
    assert compact(apply=True)["json_bytes_saved"] == 0
    first, second = [ServiceImpactSnapshot.get_by_id(snapshot.id) for snapshot in snapshots]
    assert first.payload == {"version": 2, "unknown": ["keep"]}
    assert second.payload["items"] == snapshots[1].payload["items"]
    for snapshot, original in zip([first, second], originals, strict=True):
        assert impact_snapshots.serialize_service_impact_snapshot(snapshot, include_items=True) == original
        assert type(snapshot.items.get().payload["extra"]["cycle_detected"]) is int

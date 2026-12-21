"""Published classification actions share the versioned AlertGroup review."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier

import pytest

from app.modules.common import utc_now
from app.modules.db.models import (
    AlertEvent, AlertGroup, AlertGroupReview, AuditLog, EventOrchestration, Incident,
    IncidentAlertGroupLink, OrchestrationExecution, Team,
)
from app.modules.db.orchestrations_repo import OrchestrationValidationError
from app.services.alerts.lifecycle import upsert_alert
from app.services.incidents import core
from app.services.orchestration.pending import process_due_pending_events
from app.services.orchestration.simulator import simulate_event
from tests.factories import create_group, create_route, create_service, create_team
from tests.orchestration.test_orchestration_runtime import _always, _incident_signal, _publish


def _classify(value):
    return {"type": "set_alert_group_classification", "classification": value}


def _result():
    return OrchestrationExecution.select().order_by(
        OrchestrationExecution.id.desc(),
    ).get().trace_json["classification_automation"]


def _preview(rule, event):
    return simulate_event(rule.id, event, version_id=rule.active_version_id)["selected"]["classification_automation"]


@pytest.mark.parametrize("value", [
    "false_positive", "known_issue", "no_action_required", "planned_activity", "test_alert", "other",
])
def test_classification_is_versioned_audited_and_idempotent(db, value):
    team = create_team(create_group())
    event = _incident_signal(create_route(team))
    rule = _publish(team.group, _always([_classify(value)]))
    assert _preview(rule, event) == {"classification": value, "outcome": "would_classify"}
    assert not AlertGroupReview.select().exists() and not AlertGroup.select().exists()
    initial = upsert_alert(dict(event))
    assert initial.group.status == initial.alert.status == "firing"
    assert _result() == {"classification": value, "outcome": "classified"}
    execution = OrchestrationExecution.get()
    assert execution.trace_json["result"]["rules"][0]["actions"][0]["code"] == "action_planned"
    assert upsert_alert(dict(event)).group_id == initial.group_id
    assert _result()["outcome"] == "reviewed"
    review = AlertGroupReview.get_by_id(initial.group_id)
    assert review.classification == value and review.version == 1
    assert review.classified_by_id is None and review.classified_at
    assert not Incident.select().exists() and not IncidentAlertGroupLink.select().exists()
    timeline = AlertEvent.select().where(AlertEvent.event_type == "alert_classification_set")
    assert timeline.count() == 1 and timeline.get().user_id is None
    entries = AuditLog.select().where(AuditLog.action == "alert_group.classification.set")
    assert entries.count() == 1
    audit = entries.get()
    assert audit.user_id is None and audit.team_id == team.id
    assert audit.data["source"] == "orchestration" and audit.data["to"] == value
    assert audit.data["execution_id"] == execution.id and audit.data["rule_path"] == "rules[0]"
    assert audit.data["version_id"] == rule.active_version_id


def test_operator_can_change_or_clear_automatic_review_permanently(client, admin_headers):
    team = create_team(create_group())
    team.classification_policy = "required_before_manual_close"
    team.save()
    signal = _incident_signal(create_route(team))
    _publish(team.group, _always([_classify("test_alert")]))
    group_id = upsert_alert(dict(signal)).group_id
    url = f"/api/alert-groups/{group_id}/classification"
    data = {"classification": "known_issue", "note": "operator note", "version": 0}
    assert client.put(url, headers=admin_headers, json=data).status_code == 409
    changed = client.put(url, headers=admin_headers, json={**data, "version": 1})
    assert changed.status_code == 200 and changed.json["classified_by_id"]
    upsert_alert(dict(signal))
    assert client.get(url, headers=admin_headers).json == changed.json
    cleared = client.delete(url + "?version=2", headers=admin_headers)
    assert cleared.status_code == 200 and cleared.json["classification"] is None
    upsert_alert(dict(signal))
    assert client.get(url, headers=admin_headers).json == cleared.json
    assert _result()["outcome"] == "reviewed"


def test_automatic_assessment_satisfies_required_policy(client, admin_headers):
    team = create_team(create_group())
    team.classification_policy = "required_before_manual_close"
    team.save()
    _publish(team.group, _always([_classify("known_issue")]))
    group_id = upsert_alert(_incident_signal(create_route(team))).group_id
    response = client.post(f"/api/alert-groups/{group_id}/resolve", headers=admin_headers)
    assert response.status_code == 200 and response.json["status"] == "resolved"
    assert AlertGroupReview.get().classification == "known_issue"


def test_service_rule_overrides_global_and_coexists_with_suppression(db):
    team = create_team(create_group())
    service = create_service(team)
    signal = _incident_signal(create_route(team, service=service))
    _publish(team.group, _always([_classify("other")]))
    actions = [_classify("test_alert"), _classify("planned_activity"), {"type": "suppress"}]
    rule = _publish(team.group, _always(actions), scope="service", service=service)
    assert _preview(rule, signal)["outcome"] == "would_classify"
    result = upsert_alert(signal)
    assert result.group.orchestration_suppressed
    assert AlertGroupReview.get().classification == "planned_activity"
    audit = AuditLog.get(AuditLog.action == "alert_group.classification.set")
    assert audit.data["orchestration_id"] == rule.id
    assert _result()["outcome"] == "classified"


@pytest.mark.parametrize("value", ["incident", "duplicate"])
@pytest.mark.parametrize("link", ["declare_incident", "attach_to_open_incident", None])
def test_assessments_requiring_an_incident_use_only_real_links(db, value, link):
    team = create_team(create_group())
    signal = _incident_signal(create_route(team))
    actions = [_classify(value)]
    if link:
        actions.append({"type": link})
    if link != "declare_incident":
        core.create_incident(team_id=team.id, title=signal["title"])
    rule = _publish(team.group, _always(actions))
    assert _preview(rule, signal)["outcome"] == ("would_classify" if link else "link_required")
    assert not AlertGroupReview.select().exists()
    result = upsert_alert(signal)
    assert Incident.select().count() == 1
    if not link:
        assert _result()["outcome"] == "link_required"
        assert not AlertGroupReview.select().exists() and not IncidentAlertGroupLink.select().exists()
        return
    assert _result()["outcome"] == "classified"
    assert OrchestrationExecution.get().trace_json["incident_automation"]["incident_id"] == Incident.get().id
    review = AlertGroupReview.get_by_id(result.group_id)
    assert review.classification == value and review.incident_id == IncidentAlertGroupLink.get().incident_id


def test_classification_rejects_a_link_outside_the_owning_team(db):
    team = create_team(create_group())
    signal = _incident_signal(create_route(team))
    initial = upsert_alert(dict(signal))
    foreign = core.create_incident(team_id=create_team(create_group()).id, title=signal["title"])
    IncidentAlertGroupLink.create(incident=foreign, alert_group=initial.group_id)
    _publish(team.group, _always([_classify("incident")]))
    upsert_alert(dict(signal))
    assert _result() == {"outcome": "link_required", "classification": "incident"}
    assert not AlertGroupReview.select().exists()


def test_canonical_group_cannot_be_automatically_reclassified_as_duplicate(db):
    team = create_team(create_group())
    route = create_route(team, group_by=["host"])
    first = upsert_alert(_incident_signal(route))
    other = upsert_alert(_incident_signal(route, "other"))
    core.create_incident_from_alert_group(first.group_id)
    AlertGroupReview.create(group=other.group_id, canonical_group=first.group_id, classification="duplicate")
    _publish(team.group, _always([_classify("duplicate")]))
    upsert_alert(_incident_signal(route))
    assert _result()["outcome"] == "canonical_in_use"
    assert not AlertGroupReview.get_or_none(AlertGroupReview.group == first.group_id)


@pytest.mark.parametrize("mode", ["shadow", "drop", "off", "resolve", "legacy"])
def test_classification_skipped_outside_active_processing(db, mode):
    team = create_team(create_group())
    if mode == "off":
        team.classification_policy = "off"
        team.save()
    signal = _incident_signal(create_route(team))
    actions = [_classify("known_issue")]
    if mode == "drop":
        actions.append({"type": "drop", "reason": "test"})
    elif mode == "resolve":
        upsert_alert(dict(signal))
        signal["status"] = "resolved"
    rule = _publish(team.group, _always(actions), mode="shadow" if mode == "shadow" else "active",
                    compatibility="legacy" if mode == "legacy" else "hybrid", confirm_catch_all_drop=mode == "drop")
    if mode in {"off", "resolve", "drop"}:
        assert _preview(rule, signal)["outcome"] == {"off": "disabled", "resolve": "inactive", "drop": "drop"}[mode]
    upsert_alert(signal)
    assert not AlertGroupReview.select().exists()
    if mode in {"off", "resolve"}:
        assert _result()["outcome"] == ("disabled" if mode == "off" else "inactive")
    if mode == "shadow":
        assert "classification_automation" not in OrchestrationExecution.get().trace_json


@pytest.mark.parametrize("change", ["none", "disable_rule", "disable_policy"])
def test_paused_classification_rechecks_policy_and_rule(db, change):
    team = create_team(create_group())
    rule = _publish(team.group, _always([_classify("known_issue"), {"type": "pause", "seconds": 30}]))
    upsert_alert(_incident_signal(create_route(team)))
    assert not AlertGroupReview.select().exists()
    if change == "disable_policy":
        Team.update(classification_policy="off").where(Team.id == team.id).execute()
    if change == "disable_rule":
        EventOrchestration.update(enabled=False).where(EventOrchestration.id == rule.id).execute()
    assert process_due_pending_events(now=utc_now() + timedelta(minutes=2))["activated"] == 1
    assert _result()["outcome"] == {
        "none": "classified", "disable_rule": "unavailable", "disable_policy": "disabled",
    }[change]
    assert AlertGroupReview.select().count() == int(change == "none")


@pytest.mark.parametrize("params", [
    {}, {"classification": "none"}, {"classification": []}, {"classification": "{{ labels.type }}"},
    {"classification": "duplicate", "canonical_group_id": 1}, {"classification": "incident", "incident_id": 1},
    {"classification": "incident", "create_incident": True},
])
def test_classification_rejects_invalid_values_and_arbitrary_targets(db, params):
    with pytest.raises(OrchestrationValidationError):
        _publish(create_group(), _always([{"type": "set_alert_group_classification", **params}]))


def test_incoming_payload_cannot_request_a_classification(db):
    team = create_team(create_group())
    _publish(team.group, _always([{"type": "set_severity", "value": "critical"}]))
    signal = _incident_signal(create_route(team))
    signal["result"] = {"alert_group_classification": "known_issue"}
    signal["classification_action"] = _classify("test_alert")
    assert upsert_alert(signal).group_id
    assert not AlertGroupReview.select().exists()


def test_review_failure_rolls_back_incident_and_alert_writes(db, monkeypatch):
    team = create_team(create_group())
    signal = _incident_signal(create_route(team))
    _publish(team.group, _always([_classify("incident"), {"type": "declare_incident"}]))

    def fail_audit(*args, **kwargs):
        raise RuntimeError("review audit failed")

    monkeypatch.setattr("app.services.alerts.classification.record_audit", fail_audit)
    with pytest.raises(RuntimeError, match="review audit failed"):
        upsert_alert(signal)
    assert not AlertGroup.select().exists()
    assert not AlertGroupReview.select().exists()
    assert not Incident.select().exists()
    assert not AlertEvent.select().exists()
    assert not AuditLog.select().where(AuditLog.action == "incident.declare").exists()


@pytest.mark.postgresql
def test_classification_defers_when_manual_editor_holds_incident(db):
    if "postgres" not in db.__class__.__name__.lower():
        pytest.skip("requires PostgreSQL")
    team = create_team(create_group())
    signal = _incident_signal(create_route(team))
    group_id = upsert_alert(dict(signal)).group_id
    incident = core.create_incident_from_alert_group(group_id)
    _publish(team.group, _always([_classify("incident")]))

    def ingest():
        with db.connection_context():
            return upsert_alert(dict(signal)).group_id

    with ThreadPoolExecutor(max_workers=1) as pool:
        with core.mutable_incident(incident.id):
            assert pool.submit(ingest).result(timeout=8) == group_id
    assert _result()["outcome"] == "busy"
    assert not AlertGroupReview.select().exists()
    assert upsert_alert(dict(signal)).group_id == group_id
    assert AlertGroupReview.get().incident_id == incident.id
    assert IncidentAlertGroupLink.select().count() == 1


@pytest.mark.postgresql
def test_concurrent_classification_of_same_group_writes_once(db):
    if "postgres" not in db.__class__.__name__.lower():
        pytest.skip("requires PostgreSQL")
    team = create_team(create_group())
    signal = _incident_signal(create_route(team))
    existing = upsert_alert(dict(signal))
    _publish(team.group, _always([_classify("known_issue")]))
    barrier = Barrier(2)

    def ingest():
        with db.connection_context():
            barrier.wait(timeout=10)
            return upsert_alert(dict(signal)).group_id

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(ingest) for _ in range(2)]
        assert [f.result(timeout=15) for f in futures] == [existing.group_id] * 2
    assert AlertGroupReview.get().version == 1
    assert AuditLog.select().where(AuditLog.action == "alert_group.classification.set").count() == 1
    assert sorted(e.trace_json["classification_automation"]["outcome"]
                  for e in OrchestrationExecution.select()) == ["classified", "reviewed"]

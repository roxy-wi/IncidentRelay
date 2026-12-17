import copy
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier

import pytest

from app.modules.common import utc_now
from app.modules.db import alerts_repo, incidents_repo
from app.modules.db.models import (
    AuditLog,
    Incident,
    IncidentAlertGroupLink,
    IncidentEvent,
    EventOrchestration,
    AlertEvent,
    Alert,
    AlertGroup,
    EventOrchestrationRule,
    EventOrchestrationVersion,
    AlertExplainStep,
    AlertExplainTrace,
    OnCallRole,
    OrchestrationExecution,
    OrchestrationIntakeToken,
    PendingOrchestratedEvent,
    ServiceMatchRule,
)
from app.modules.db.orchestrations_repo import (
    OrchestrationConflict,
    OrchestrationValidationError,
    create_orchestration,
    get_or_create_draft,
    replace_draft_rules,
    set_runtime_state,
)
from app.services.incidents.coordinator import alert_group_role_id, set_coordinator
from app.services.incidents import core
from app.services.incidents.core import create_incident_from_alert_group
from app.services.orchestration.pending import process_due_pending_events
from app.services.orchestration.cache import PublishedDefinitionCache
from app.services.orchestration.simulator import simulate_event
from app.services.orchestration.runtime import (
    attach_runtime_executions,
    run_event_orchestration,
    run_service_orchestration,
)
from app.services.alerts.lifecycle import upsert_alert
from app.services.alerts.shelving import shelve_alert_group
from app.services.notifications.policies.resolver import resolve_notification_channels
from app.services.routing.service_resolution import resolve_alert_service
from tests.factories import (
    create_channel,
    create_escalation_policy,
    create_escalation_policy_rule,
    create_group,
    create_notification_policy,
    create_notification_policy_rule,
    create_priority_policy,
    create_priority_policy_rule,
    create_route,
    create_service,
    create_team,
    create_user,
)
from app.services.orchestration.publication import publish_draft


@pytest.fixture(autouse=True)
def orchestration_tables(db):
    db.create_tables(
        [
            EventOrchestration,
            EventOrchestrationVersion,
            EventOrchestrationRule,
            OrchestrationIntakeToken,
            AlertExplainStep,
            AlertExplainTrace,
            OrchestrationExecution,
            PendingOrchestratedEvent,
        ],
        safe=True,
    )
    PendingOrchestratedEvent.delete().execute()
    OrchestrationExecution.delete().execute()
    EventOrchestrationRule.delete().execute()
    EventOrchestrationVersion.delete().execute()
    OrchestrationIntakeToken.delete().execute()
    EventOrchestration.delete().execute()
    yield


def _publish(group, rules, *, scope="global", service=None, mode="active", compatibility="hybrid",
             confirm_catch_all_drop=False):
    user = create_user(group=group)
    orchestration = create_orchestration(
        group_id=group.id,
        name=f"{scope}-{service.id if service else 'default'}",
        scope=scope,
        service_id=service.id if service else None,
        created_by_id=user.id,
    )
    draft = get_or_create_draft(orchestration.id, actor_id=user.id)
    replace_draft_rules(draft.id, rules)
    publish_draft(orchestration.id, actor_id=user.id, confirm_catch_all_drop=confirm_catch_all_drop)
    return set_runtime_state(
        orchestration.id,
        enabled=True,
        mode=mode,
        compatibility_mode=compatibility,
    )


def _always(actions):
    return [{
        "name": "always",
        "condition_tree": {},
        "actions": actions,
        "processing_mode": "continue",
    }]


def _incident_signal(route, key="first"):
    return {
        "source": route.source, "forced_route_id": route.id,
        "dedup_key": key, "title": "Payment failed", "labels": {"host": key},
    }


def _incident_result():
    return OrchestrationExecution.select().order_by(
        OrchestrationExecution.id.desc(),
    ).get().trace_json["incident_automation"]


def test_automated_declaration_and_link_are_atomic_and_idempotent(db):
    group = create_group()
    team = create_team(group)
    service = create_service(team)
    route = create_route(team, service=service, group_by=["host"])
    role = OnCallRole.get(team=create_team(group), slug="incident_commander")
    orchestration = _publish(group, _always([
        {"type": "set_coordinator", "coordinator_role_id": role.id},
        {"type": "declare_incident"}, {"type": "attach_to_open_incident"},
    ]))
    first = _incident_signal(route)
    second = _incident_signal(route, "second")

    def preview(event):
        return simulate_event(orchestration.id, event, version_id=orchestration.active_version_id)["selected"]

    assert preview(first)["incident_automation"] == "would_create"
    assert not Incident.select().exists()
    initial = upsert_alert(dict(first))
    incident = Incident.get()
    assert (incident.team_id, incident.service_id) == (team.id, service.id)
    assert incident.coordinator["role_id"] == role.id
    assert _incident_result() == {"outcome": "created", "incident_id": incident.id}
    assert preview(second)["incident_automation"] == "would_link"
    assert IncidentAlertGroupLink.select().count() == 1
    other = upsert_alert(dict(second))
    assert other.group_id != initial.group_id
    assert _incident_result() == {"outcome": "linked", "incident_id": incident.id}
    upsert_alert(dict(first))
    upsert_alert(dict(second))
    assert _incident_result()["outcome"] == "previous_link"
    assert Incident.select().count() == 1
    assert AlertGroup.select().count() == 2
    assert [(link.alert_group_id, link.relation_type) for link in
            IncidentAlertGroupLink.select().order_by(IncidentAlertGroupLink.id)] == [
        (initial.group_id, "primary"), (other.group_id, "related"),
    ]
    events = list(IncidentEvent.select().where(IncidentEvent.incident == incident))
    assert len(events) == 3
    for event in events:
        assert event.user_id is None and event.data["source"] == "orchestration"
        assert event.data["rule_path"] == "rules[0]"
        assert OrchestrationExecution.get_by_id(event.data["execution_id"]).version_id == orchestration.active_version_id
    audit = AuditLog.get(AuditLog.action == "incident.declare")
    assert audit.data["orchestration_id"] == orchestration.id
    assert audit.data["action"] == "declare_incident"
    assert audit.user_id is None


@pytest.mark.parametrize(("actions", "matches", "outcome"), [
    (["declare_incident"], 1, "similar_open"),
    (["attach_to_open_incident"], 0, "no_match"),
    (["declare_incident", "attach_to_open_incident"], 2, "ambiguous"),
])
def test_incident_automation_never_guesses_or_changes_technical_state(db, actions, matches, outcome):
    group = create_group()
    team = create_team(group)
    service = create_service(team)
    route = create_route(team, service=service)
    signal = _incident_signal(route)
    _publish(group, _always([{"type": name} for name in actions]))
    for _ in range(matches):
        core.create_incident(team_id=team.id, service_id=service.id, title=signal["title"])
    result = upsert_alert(signal)
    assert result.group.status == result.alert.status == "firing"
    assert _incident_result()["outcome"] == outcome
    assert Incident.select().count() == matches
    assert not IncidentAlertGroupLink.select().exists()


def test_incident_automation_is_scoped_and_respects_manual_unlink(db):
    group = create_group()
    team = create_team(group)
    route = create_route(team)
    signal = _incident_signal(route)
    _publish(group, _always([{"type": "attach_to_open_incident"}, {"type": "declare_incident"}]))
    for owner in (create_team(create_group()), create_team(group)):
        core.create_incident(team_id=owner.id, title=signal["title"])
    core.create_incident(team_id=team.id, service_id=create_service(team).id, title=signal["title"])
    result = upsert_alert(dict(signal))
    link = IncidentAlertGroupLink.get()
    assert link.incident.team_id == team.id and link.incident.service_id is None
    core.unlink_alert_group(link.incident_id, result.group_id)
    upsert_alert(dict(signal))
    assert _incident_result()["outcome"] == "previous_link"
    assert IncidentAlertGroupLink.select().count() == 1
    assert IncidentAlertGroupLink.get().removed_at


def test_link_ignores_resolved_incident_and_different_title_case(db):
    group = create_group()
    team = create_team(group)
    signal = _incident_signal(create_route(team))
    _publish(group, _always([{"type": "attach_to_open_incident"}]))
    core.create_incident(team_id=team.id, title=signal["title"].lower())
    old = core.create_incident(team_id=team.id, title=signal["title"])
    for status in ("investigating", "resolved"):
        old = core.transition_incident(old.id, status, expected_version=old.row_version)
    current = core.create_incident(team_id=team.id, title=signal["title"])
    upsert_alert(signal)
    assert _incident_result() == {"outcome": "linked", "incident_id": current.id}
    assert IncidentAlertGroupLink.get().incident_id == current.id


def test_repeat_after_manual_shelve_does_not_declare(db):
    group = create_group()
    signal = _incident_signal(create_route(create_team(group)))
    first = upsert_alert(dict(signal))
    shelve_alert_group(first.group_id, duration_seconds=3600, message_updater=lambda *args, **kwargs: None)
    _publish(group, _always([{"type": "declare_incident"}]))
    assert upsert_alert(dict(signal)).group_id == first.group_id
    assert _incident_result()["outcome"] == "suppress"
    assert not Incident.select().exists()


@pytest.mark.parametrize("mode", ["shadow", "drop", "suppress", "resolve"])
def test_non_actionable_events_never_declare(db, mode):
    group = create_group()
    route = create_route(create_team(group))
    actions = [{"type": "declare_incident"}]
    if mode in {"drop", "suppress"}:
        actions.append({"type": mode, "reason": "test"})
    elif mode == "resolve":
        actions.append({"type": "set_event_action", "value": "resolve"})
    _publish(group, _always(actions), mode="shadow" if mode == "shadow" else "active",
             confirm_catch_all_drop=mode == "drop")
    upsert_alert(_incident_signal(route))
    assert not Incident.select().exists()
    assert not IncidentAlertGroupLink.select().exists()
    if mode == "shadow":
        trace = OrchestrationExecution.get().trace_json
        assert not trace["applied"] and "incident_automation" not in trace
        assert trace["result"]["rules"][0]["actions"][0]["code"] == "action_planned"


@pytest.mark.parametrize("disable", [False, True])
def test_paused_declaration_checks_publication_at_activation(db, disable):
    group = create_group()
    route = create_route(create_team(group))
    orchestration = _publish(group, _always([{"type": "declare_incident"}, {"type": "pause", "seconds": 30}]))
    upsert_alert(_incident_signal(route))
    assert not Incident.select().exists()
    if disable:
        orchestration.enabled = False
        orchestration.save(only=[EventOrchestration.enabled])
    assert process_due_pending_events(now=utc_now() + timedelta(minutes=2))["activated"] == 1
    assert AlertGroup.select().count() == 1
    assert Incident.select().count() == (0 if disable else 1)
    assert _incident_result()["outcome"] == ("unavailable" if disable else "created")


def test_incident_automation_rolls_back_rejected_link(db, monkeypatch):
    group = create_group()
    route = create_route(create_team(group))
    _publish(group, _always([{"type": "declare_incident"}]))

    def reject(*args, **kwargs):
        raise core.IncidentConflictError("concurrent link")

    monkeypatch.setattr(core, "link_alert_group", reject)
    assert upsert_alert(_incident_signal(route)).group_id
    assert not Incident.select().exists()
    assert not IncidentEvent.select().exists()
    assert not AuditLog.select().where(AuditLog.action == "incident.declare").exists()
    assert _incident_result()["outcome"] == "rejected"


def test_automated_incident_activity_respects_execution_scope(client, admin_user, admin_headers):
    from tests.security.test_token_authorization import personal_token

    group = create_group()
    route = create_route(create_team(group))
    _publish(group, _always([{"type": "declare_incident"}]))
    upsert_alert(_incident_signal(route))
    url = f"/api/incidents/{Incident.get().id}"
    limited, _ = personal_token(admin_user, scopes=["incidents:read"])
    for headers, allowed in ((admin_headers, True), (limited, False)):
        for suffix in ("", "/activity", "/events"):
            response = client.get(url + suffix, headers=headers)
            assert response.status_code == 200
            events = response.json if suffix else response.json["events"]
            data = next(item["data"] for item in events if item["event_type"] == "incident_declared")
            assert data["source"] == "orchestration"
            for key in ("execution_id", "orchestration_id", "rule_path", "version_id"):
                assert (key in data) == allowed


def test_incident_action_rejects_unscoped_target(db):
    group = create_group()
    with pytest.raises(OrchestrationValidationError):
        _publish(group, _always([{"type": "attach_to_open_incident", "incident_id": 1}]))


@pytest.mark.postgresql
def test_busy_incident_defers_link_until_next_signal(db):
    if "postgres" not in db.__class__.__name__.lower():
        pytest.skip("requires PostgreSQL")
    group = create_group()
    team = create_team(group)
    _publish(group, _always([{"type": "declare_incident"}, {"type": "attach_to_open_incident"}]))
    signal = _incident_signal(create_route(team))
    incident = core.create_incident(team_id=team.id, title=signal["title"])

    def ingest():
        with db.connection_context():
            return upsert_alert(dict(signal)).group_id

    with ThreadPoolExecutor(max_workers=1) as pool:
        with core.mutable_incident(incident.id):
            group_id = pool.submit(ingest).result(timeout=8)
    assert _incident_result()["outcome"] == "busy"
    assert not IncidentAlertGroupLink.select().exists()
    assert Incident.select().count() == 1
    assert upsert_alert(dict(signal)).group_id == group_id
    assert _incident_result() == {"outcome": "linked", "incident_id": incident.id}
    assert IncidentAlertGroupLink.get().alert_group_id == group_id


@pytest.mark.postgresql
def test_concurrent_declarations_across_routes_share_one_incident(db):
    if "postgres" not in db.__class__.__name__.lower():
        pytest.skip("requires PostgreSQL")
    group = create_group()
    team = create_team(group)
    _publish(group, _always([{"type": "declare_incident"}, {"type": "attach_to_open_incident"}]))
    events = [_incident_signal(create_route(team), key) for key in ("east", "west")]
    barrier = Barrier(2)

    def ingest(event):
        with db.connection_context():
            barrier.wait(timeout=10)
            return upsert_alert(event).group_id

    with ThreadPoolExecutor(max_workers=2) as pool:
        groups = list(pool.map(ingest, events))
    assert len(set(groups)) == 2
    assert Incident.select().count() == 1
    links = list(IncidentAlertGroupLink.select())
    assert {link.alert_group_id for link in links} == set(groups)
    assert sorted(link.relation_type for link in links) == ["primary", "related"]


def test_coordinator_override_reaches_declaration_and_preserves_alert_ownership(db):
    group = create_group()
    owner, coordination = create_team(group), create_team(group)
    service = create_service(owner)
    route = create_route(owner, source="alertmanager")
    role = OnCallRole.get(team=coordination, slug="incident_commander")
    fallback = OnCallRole.get(team=owner, slug="secondary")
    set_coordinator(service, fallback.id)
    rules = _always([{"type": "set_service", "service_id": service.id},
                     {"type": "set_coordinator", "coordinator_role_id": role.id}])
    orchestration = _publish(group, rules)
    event = {"source": route.source, "forced_route_id": route.id,
             "dedup_key": "payments-down", "title": "Payment failures", "labels": {}}
    simulated = simulate_event(orchestration.id, event, version_id=orchestration.active_version_id)
    assert simulated["selected"]["coordinator"]["team_id"] == coordination.id
    first = upsert_alert(dict(event))
    repeated = upsert_alert(dict(event))
    assert repeated.group.id == first.group.id
    assert alert_group_role_id(first.group.id) == role.id
    assert first.alert.team_id == owner.id
    incident = create_incident_from_alert_group(first.group.id)
    assert incident.team_id == owner.id
    assert incident.coordinator["source"] == "orchestration"
    assert incident.coordinator["role_id"] == role.id

    coordination.active = False
    coordination.save()
    following = upsert_alert({**event, "dedup_key": "another", "title": "Another failure", "group_key": "another"})
    assert following.alert_id
    fallback_incident = create_incident_from_alert_group(following.group.id)
    assert fallback_incident.coordinator["role_id"] == fallback.id
    assert fallback_incident.coordinator["source"] == "service"


@pytest.mark.parametrize("foreign", [True, False], ids=["foreign", "inactive"])
def test_publish_rejects_unavailable_coordinator_team(db, foreign):
    group = create_group()
    team = create_team(create_group() if foreign else group)
    team.active = foreign
    team.save()
    role = OnCallRole.get(team=team, slug="primary")
    with pytest.raises(OrchestrationValidationError):
        _publish(group, _always([{"type": "set_coordinator", "coordinator_role_id": role.id}]))


def test_service_rule_overrides_global_coordinator_on_repeated_delivery(db):
    group = create_group()
    team = create_team(group)
    service = create_service(team)
    route = create_route(team, source="alertmanager")
    primary = OnCallRole.get(team=team, slug="primary")
    secondary = OnCallRole.get(team=team, slug="secondary")
    _publish(group, _always([{"type": "set_service", "service_id": service.id},
                             {"type": "set_coordinator", "coordinator_role_id": primary.id}]))
    event = {"source": route.source, "forced_route_id": route.id,
             "dedup_key": "service-handoff", "title": "Handoff", "labels": {}}
    first = upsert_alert(dict(event))
    assert alert_group_role_id(first.group_id) == primary.id
    _publish(group, _always([{"type": "set_coordinator", "coordinator_role_id": secondary.id}]),
             scope="service", service=service)
    repeated = upsert_alert(dict(event))
    assert repeated.alert_id == first.alert_id
    assert alert_group_role_id(first.group_id) == secondary.id


def test_hybrid_runtime_applies_event_routing_service_and_grouping(db):
    group = create_group()
    team = create_team(group)
    route = create_route(team, source="alertmanager")
    service = create_service(team, name="Database", slug="database")
    _publish(group, _always([
        {"type": "set_title", "value": "Orchestrated title"},
        {"type": "set_route", "route_id": route.id},
        {"type": "set_service", "service_id": service.id},
        {"type": "set_grouping", "group_key": "database-prod", "window_seconds": 120},
    ]))

    alert_data = {
        "source": "alertmanager",
        "forced_route_id": route.id,
        "dedup_key": "db-1",
        "title": "Original",
        "labels": {"environment": "prod"},
        "payload": {},
    }

    result = run_event_orchestration(alert_data)

    assert result.blocked is False
    assert result.compatibility_mode == "hybrid"
    assert result.route.id == route.id
    assert result.service.id == service.id
    assert result.group_key == "database-prod"
    assert result.grouping_window_seconds == 120
    assert result.grouping_reopen_window_seconds == 0
    assert alert_data["title"] == "Orchestrated title"
    assert alert_data["service_id"] == service.id
    assert alert_data["orchestration_group_key"] == "database-prod"
    execution = OrchestrationExecution.get_by_id(result.execution_ids[0])
    assert execution.matched_rule_count == 1
    assert execution.trace_json["applied"] is True


def test_label_routing_reuses_one_rule_for_multiple_teams_and_services(db):
    group = create_group()
    orchestration = _publish(group, _always([
        {"type": "set_team", "label_key": "owner.example/l3_team"},
        {"type": "set_service", "label_key": "tech.service"},
    ]))
    # These catalog entries did not exist at publication. Both teams own a compute service.
    for name, slug, label in [
        ("L3 Support", "jira-l3-support-12ab34cd56ef", "L3 Support"),
        ("Site Reliability", "sre", "sre"),
    ]:
        team = create_team(group, name=name, slug=slug)
        route = create_route(team, source="alertmanager")
        service = create_service(team, slug="compute")
        event = {
            "source": route.source, "orchestration_group_id": group.id,
            "title": "Compute unavailable", "dedup_key": slug,
            "labels": {"owner.example/l3_team": label, "tech.service": "compute"},
        }
        simulation = simulate_event(orchestration.id, event, version_id=orchestration.active_version_id)
        assert simulation["selected"]["team"]["id"] == team.id
        assert simulation["selected"]["service"]["id"] == service.id
        result = upsert_alert(event)
        assert result.alert_id is not None, result.reason
        alert = Alert.get_by_id(result.alert_id)
        assert (alert.team_id, alert.service_id, alert.route_id) == (team.id, service.id, route.id)


def test_team_label_prefers_a_unique_active_name_in_the_group_over_a_slug(db):
    group = create_group()
    create_team(group, slug="support")
    expected = create_team(group, name="support")
    create_team(create_group(), name="support")
    inactive = create_team(group, name="support")
    inactive.active = False
    inactive.save()
    deleted = create_team(group, name="support")
    deleted.deleted = True
    deleted.save()
    _publish(group, _always([{"type": "set_team", "label_key": "owner"}]))
    event = {"source": "alertmanager", "orchestration_group_id": group.id, "labels": {"owner": "support"}}

    assert run_event_orchestration(event).team.id == expected.id


def test_unmatched_stop_rule_allows_fallback_team_in_simulation_and_runtime(db):
    group = create_group()
    fallback = create_team(group)
    orchestration = _publish(group, [
        {
            "name": "Team from alert label",
            "condition_tree": {"field": "labels.l3_team", "operator": "exists"},
            "actions": [{"type": "set_team", "label_key": "l3_team"}],
            "processing_mode": "stop",
        },
        {
            "name": "Fallback team",
            "condition_tree": {},
            "actions": [{"type": "set_team", "team_id": fallback.id}],
        },
    ])
    event = {
        "source": "alertmanager", "orchestration_group_id": group.id, "labels": {},
        "dedup_key": "disk-full", "title": "Disk full",
    }
    simulation = simulate_event(orchestration.id, event, version_id=orchestration.active_version_id)
    runtime = run_event_orchestration(event)
    assert simulation["selected"]["team"]["id"] == runtime.team.id == fallback.id
    recorded = OrchestrationExecution.get_by_id(runtime.execution_ids[0])
    for trace in (simulation["execution"], recorded.trace_json["result"]):
        first, second = trace["rules"]
        assert first["code"] == "rule_not_matched"
        assert first["actions"] == []
        assert second["matched"]
        assert trace["stopped_at"] is None


@pytest.mark.parametrize(
    ("case", "labels", "reason"),
    [
        ("missing", {}, "nonempty team name or slug"),
        ("non_string", {"support": 123}, "nonempty team name or slug"),
        ("foreign", {"support": "support-team"}, "No active team"),
        ("inactive", {"support": "support-team"}, "No active team"),
        ("deleted", {"support": "support-team"}, "No active team"),
        ("ambiguous", {"support": "support"}, "Multiple active teams"),
        ("wrong_case", {"support": "SUPPORT"}, "No active team"),
    ],
)
def test_team_label_failure_respects_scope_and_failure_policy(db, case, labels, reason):
    group = create_group()
    team = create_team(create_group() if case == "foreign" else group, name="support", slug="support-team")
    if case == "ambiguous":
        create_team(group, name=team.name, slug=team.name)
    if case in {"inactive", "deleted"}:
        team.active = case != "inactive"
        team.deleted = case == "deleted"
        team.save()
    _publish(group, _always([
        {"type": "set_team", "label_key": "support", "on_failure": "stop_rule"},
        {"type": "set_title", "value": "Should be skipped"},
    ]))
    event = {
        "source": "alertmanager", "orchestration_group_id": group.id, "title": "Original",
        "labels": labels,
    }
    runtime = run_event_orchestration(event)
    assert runtime.team is None
    assert event["title"] == "Original"
    execution = OrchestrationExecution.get_by_id(runtime.execution_ids[0])
    action, = execution.trace_json["result"]["rules"][0]["actions"]
    assert not action["success"] and action["outcome"] == "stop_rule"
    assert reason in action["reason"]


@pytest.mark.parametrize("case", ["wrong_team", "disabled", "deleted", "no_team"])
def test_service_label_cannot_select_an_unavailable_service(db, case):
    group = create_group()
    team = create_team(group)
    owner = create_team(group) if case == "wrong_team" else team
    service = create_service(owner, slug="compute", enabled=case != "disabled")
    if case == "deleted":
        service.deleted = True
        service.save()
    actions = [] if case == "no_team" else [{"type": "set_team", "team_id": team.id}]
    actions.append({"type": "set_service", "label_key": "app"})
    orchestration = _publish(group, _always(actions))
    event = {
        "source": "alertmanager", "orchestration_group_id": group.id,
        "dedup_key": "test", "title": "Test", "labels": {"app": "compute"},
    }
    result = simulate_event(orchestration.id, event, version_id=orchestration.active_version_id)
    assert result["selected"]["service"] is None
    step = result["execution"]["rules"][0]["actions"][-1]
    assert step["success"] is False
    assert step["outcome"] == "continue"


def test_service_label_uses_the_team_of_an_explicit_route(db):
    group = create_group()
    team = create_team(group)
    route = create_route(team)
    service = create_service(team, slug="compute")
    _publish(group, _always([
        {"type": "set_route", "route_id": route.id},
        {"type": "set_label", "name": "routing_service", "value": "compute"},
        {"type": "set_service", "label_key": "routing_service"},
    ]))
    result = run_event_orchestration({"source": route.source, "orchestration_group_id": group.id})
    assert result.service.id == service.id


def test_active_runtime_propagates_reopen_window_without_changing_group_window(db):
    group = create_group()
    team = create_team(group)
    route = create_route(team, source="alertmanager")
    _publish(group, _always([
        {"type": "set_grouping", "reopen_window_seconds": 300, "window_seconds": 17},
    ]))
    event = {
        "source": "alertmanager", "forced_route_id": route.id,
        "dedup_key": "runtime-reopen-window-1", "title": "Reopen test",
        "labels": {"alertname": "DiskFull"}, "payload": {},
    }
    result = run_event_orchestration(event)
    assert result.grouping_reopen_window_seconds == 300
    assert result.grouping_window_seconds == 17
    assert result.to_dict()["grouping_reopen_window_seconds"] == 300


def test_shadow_reopen_window_does_not_activate(db):
    group = create_group()
    team = create_team(group)
    route = create_route(team, source="alertmanager")
    _publish(group, _always([
        {"type": "set_grouping", "reopen_window_seconds": 300},
    ]), mode="shadow")
    result = run_event_orchestration({
        "source": "alertmanager", "forced_route_id": route.id,
        "dedup_key": "shadow-reopen-window-1", "title": "Shadow test",
        "labels": {"alertname": "DiskFull"}, "payload": {},
    })
    assert result.grouping_reopen_window_seconds == 0


def test_shadow_runtime_records_candidate_without_mutating_event(db):
    group = create_group()
    team = create_team(group)
    route = create_route(team, source="alertmanager")
    _publish(
        group,
        _always([{"type": "set_title", "value": "Shadow title"}]),
        mode="shadow",
        compatibility="hybrid",
    )
    alert_data = {
        "source": "alertmanager",
        "forced_route_id": route.id,
        "dedup_key": "shadow-1",
        "title": "Original",
        "labels": {},
        "payload": {},
    }
    original = copy.deepcopy(alert_data)

    result = run_event_orchestration(alert_data)

    assert alert_data == original
    assert result.steps[0].applied is False
    execution = OrchestrationExecution.get_by_id(result.execution_ids[0])
    assert execution.trace_json["result"]["context"]["event"]["title"] == "Shadow title"


def test_service_orchestration_runs_after_global_service_selection(db):
    group = create_group()
    team = create_team(group)
    route = create_route(team, source="alertmanager")
    service = create_service(team, name="API", slug="api")
    _publish(group, _always([{"type": "set_service", "service_id": service.id}]))
    _publish(
        group,
        _always([{"type": "set_severity", "value": "critical"}]),
        scope="service",
        service=service,
    )
    alert_data = {
        "source": "alertmanager",
        "forced_route_id": route.id,
        "dedup_key": "api-1",
        "title": "API",
        "severity": "warning",
        "labels": {},
        "payload": {},
    }

    result = run_event_orchestration(alert_data)

    assert len(result.steps) == 2
    assert [step.scope for step in result.steps] == ["global", "service"]
    assert alert_data["severity"] == "critical"


def test_orchestration_mode_blocks_when_no_route_is_available(db):
    group = create_group()
    _publish(
        group,
        _always([{"type": "set_title", "value": "No route"}]),
        compatibility="orchestration",
    )
    alert_data = {
        "source": "alertmanager",
        "orchestration_group_id": group.id,
        "dedup_key": "unrouted-1",
        "title": "Original",
        "labels": {},
        "payload": {},
    }

    result = run_event_orchestration(alert_data)

    assert result.blocked is True
    assert result.reason == "Orchestration mode requires a selected route"


def test_legacy_compatibility_mode_does_not_mutate_event(db):
    group = create_group()
    team = create_team(group)
    route = create_route(team, source="alertmanager")
    _publish(
        group,
        _always([{"type": "set_title", "value": "Must not apply"}]),
        compatibility="legacy",
    )
    alert_data = {
        "source": "alertmanager",
        "forced_route_id": route.id,
        "dedup_key": "legacy-1",
        "title": "Original",
        "labels": {},
        "payload": {},
    }

    result = run_event_orchestration(alert_data)

    assert result.compatibility_mode == "legacy"
    assert alert_data["title"] == "Original"
    assert result.steps == []


def test_attach_runtime_executions_sets_alert_and_group_ids(db):
    group = create_group()
    team = create_team(group)
    route = create_route(team, source="alertmanager")
    _publish(group, _always([]))
    alert_data = {
        "source": "alertmanager",
        "forced_route_id": route.id,
        "dedup_key": "attach-1",
        "title": "Attach",
        "labels": {},
        "payload": {},
    }
    runtime = run_event_orchestration(alert_data)
    row = OrchestrationExecution.get_by_id(runtime.execution_ids[0])
    group_obj = type("GroupRef", (), {"id": 101})()
    alert_obj = type("AlertRef", (), {"id": 202})()

    attach_runtime_executions(runtime, group=group_obj, alert=alert_obj)

    row = OrchestrationExecution.get_by_id(row.id)
    assert row.alert_group_id == 101
    assert row.alert_id == 202


def test_published_definition_cache_returns_isolated_copies():
    version = type(
        "Version",
        (),
        {"id": 7, "definition_hash": "abc", "definition_json": {"rules": [{"name": "one"}]}},
    )()
    cache = PublishedDefinitionCache(max_entries=2)

    first = cache.get(version)
    first["rules"][0]["name"] = "changed"
    second = cache.get(version)

    assert second["rules"][0]["name"] == "one"



def test_service_orchestration_runs_after_legacy_service_match(db):
    group = create_group()
    team = create_team(group)
    route = create_route(team, source="alertmanager")
    service = create_service(team, name="Matched service", slug="matched-service")
    ServiceMatchRule.create(
        team=team,
        route=route,
        service=service,
        name="Match service label",
        position=1,
        enabled=True,
        matchers={"labels": {"service": "matched-service"}},
    )
    _publish(
        group,
        _always([{"type": "set_severity", "value": "critical"}]),
        scope="service",
        service=service,
    )
    alert_data = {
        "source": "alertmanager",
        "forced_route_id": route.id,
        "dedup_key": "legacy-service-1",
        "title": "Matched service",
        "severity": "warning",
        "labels": {"service": "matched-service"},
        "payload": {},
    }

    runtime = run_event_orchestration(alert_data)
    assert runtime.steps == []
    selected_service = resolve_alert_service(route, alert_data)

    runtime = run_service_orchestration(
        alert_data,
        runtime,
        route=route,
        team=team,
        service=selected_service,
    )

    assert selected_service.id == service.id
    assert [step.scope for step in runtime.steps] == ["service"]
    assert alert_data["severity"] == "critical"


def test_hybrid_rejected_candidate_is_not_recorded_as_applied(db):
    group = create_group()
    team = create_team(group)
    fallback_route = create_route(team, source="alertmanager")
    disabled_route = create_route(team, source="alertmanager")
    _publish(group, _always([{"type": "set_route", "route_id": disabled_route.id}]))
    disabled_route.enabled = False
    disabled_route.save()
    alert_data = {
        "source": "alertmanager",
        "forced_route_id": fallback_route.id,
        "dedup_key": "rejected-route-1",
        "title": "Fallback",
        "labels": {},
        "payload": {},
    }

    runtime = run_event_orchestration(alert_data)

    assert runtime.blocked is False
    assert runtime.route.id == fallback_route.id
    assert runtime.steps[0].applied is False
    assert runtime.steps[0].outcome == "rejected"
    execution = OrchestrationExecution.get_by_id(runtime.execution_ids[0])
    assert execution.trace_json["applied"] is False
    assert "disabled" in execution.trace_json["rejected_reason"]


def test_execution_trace_redacts_sensitive_payload_values(db):
    group = create_group()
    team = create_team(group)
    route = create_route(team, source="alertmanager")
    _publish(group, _always([]), mode="shadow")
    alert_data = {
        "source": "alertmanager",
        "forced_route_id": route.id,
        "dedup_key": "secret-1",
        "title": "Secret",
        "labels": {},
        "payload": {
            "token": "must-not-be-stored",
            "nested": {"client_secret": "also-secret"},
        },
    }

    runtime = run_event_orchestration(alert_data)

    execution = OrchestrationExecution.get_by_id(runtime.execution_ids[0])
    raw = execution.trace_json["initial_context"]["raw"]
    assert raw["token"] == "***REDACTED***"
    assert raw["nested"]["client_secret"] == "***REDACTED***"



def test_runtime_state_requires_published_version(db):
    group = create_group()
    user = create_user(group=group)
    orchestration = create_orchestration(
        group_id=group.id,
        name="Unpublished runtime",
        created_by_id=user.id,
    )

    with pytest.raises(OrchestrationConflict, match="Published version"):
        set_runtime_state(
            orchestration.id,
            enabled=True,
            mode="active",
            compatibility_mode="hybrid",
        )


def test_runtime_state_rejects_incoherent_enabled_and_mode(db):
    group = create_group()
    user = create_user(group=group)
    orchestration = create_orchestration(
        group_id=group.id,
        name="Invalid runtime state",
        created_by_id=user.id,
    )

    with pytest.raises(OrchestrationValidationError, match="enabled must be true"):
        set_runtime_state(
            orchestration.id,
            enabled=False,
            mode="active",
            compatibility_mode="hybrid",
        )



def test_lifecycle_applies_runtime_mutation_and_attaches_execution(db):
    group = create_group()
    team = create_team(group)
    route = create_route(team, source="alertmanager")
    _publish(group, _always([{"type": "set_title", "value": "Runtime title"}]))
    alert_data = {
        "source": "alertmanager",
        "forced_route_id": route.id,
        "external_id": "runtime-lifecycle-1",
        "dedup_key": "runtime-lifecycle-1",
        "title": "Original title",
        "message": "Original message",
        "severity": "warning",
        "status": "firing",
        "labels": {"alertname": "RuntimeLifecycle"},
        "payload": {},
    }

    result = upsert_alert(alert_data)

    assert result.alert.title == "Runtime title"
    execution = OrchestrationExecution.get(
        OrchestrationExecution.event_fingerprint == "runtime-lifecycle-1"
    )
    assert execution.alert_id == result.alert.id
    assert execution.alert_group_id == result.group.id


def test_lifecycle_runs_service_orchestration_for_legacy_service_match(db):
    group = create_group()
    team = create_team(group)
    default_service = create_service(team)
    route = create_route(team, source="alertmanager", service=default_service)
    service = create_service(team, name="Lifecycle service", slug="lifecycle-service")
    service.default_escalation_policy = create_escalation_policy(team)
    service.save()
    ServiceMatchRule.create(
        team=team,
        route=route,
        service=service,
        name="Lifecycle service matcher",
        position=1,
        enabled=True,
        matchers={"labels": {"service": "lifecycle-service"}},
    )
    _publish(
        group,
        _always([{"type": "set_severity", "value": "critical"}]),
        scope="service",
        service=service,
    )
    alert_data = {
        "source": "alertmanager",
        "forced_route_id": route.id,
        "external_id": "runtime-service-lifecycle-1",
        "dedup_key": "runtime-service-lifecycle-1",
        "title": "Service lifecycle",
        "message": "Service lifecycle",
        "severity": "warning",
        "status": "firing",
        "labels": {
            "alertname": "RuntimeServiceLifecycle",
            "service": "lifecycle-service",
        },
        "payload": {},
    }

    result = upsert_alert(alert_data.copy())

    assert result.alert.service_id == service.id
    assert result.group.service_id == service.id
    assert result.group.escalation_policy_id == service.default_escalation_policy_id
    assert result.alert.severity == "critical"
    execution = OrchestrationExecution.get(
        OrchestrationExecution.event_fingerprint == "runtime-service-lifecycle-1"
    )
    assert execution.alert_id == result.alert.id

    unmatched = upsert_alert({
        **alert_data, "external_id": "unmatched", "dedup_key": "unmatched",
        "labels": {},
    })
    assert unmatched.alert.service_id == default_service.id
    assert unmatched.alert.severity == "warning"


@pytest.mark.parametrize("explicit_service", [False, True])
def test_orchestrated_route_uses_final_labels_unless_a_service_is_selected(db, explicit_service):
    group = create_group()
    team = create_team(group)
    route = create_route(team, service=create_service(team))
    radar = create_service(team, name="Radar")
    override = create_service(team)
    ServiceMatchRule.create(
        team=team, service=radar, name="Radar alerts", matchers={"service": "Radar", "status": "firing"},
    )
    actions = [
        {"type": "set_route", "route_id": route.id},
        {"type": "set_label", "name": "service", "value": "Radar"},
        {"type": "set_event_action", "value": "trigger"},
    ]
    if explicit_service:
        actions.append({"type": "set_service", "service_id": override.id})
    orchestration = _publish(group, _always(actions))
    event = {
        "source": route.source, "orchestration_group_id": group.id,
        "external_id": "rerouted", "dedup_key": "rerouted", "title": "Rerouted alert",
        "status": "resolved", "severity": "warning", "labels": {}, "payload": {},
    }
    expected = override if explicit_service else radar
    preview = simulate_event(orchestration.id, event, version_id=orchestration.active_version_id)
    assert preview["selected"]["service"]["id"] == expected.id
    assert upsert_alert(event).alert.service_id == expected.id


def test_lifecycle_uses_orchestration_grouping_window(db, monkeypatch):
    group = create_group()
    team = create_team(group)
    route = create_route(team, source="alertmanager")
    _publish(
        group,
        _always([{"type": "set_grouping", "window_seconds": 17}]),
    )
    captured = {}

    from app.modules.db import alerts_repo

    original_find_existing_alert = alerts_repo.find_existing_alert

    def capture_window(source, dedup_key, window_seconds, **kwargs):
        captured["window_seconds"] = window_seconds
        return original_find_existing_alert(source, dedup_key, window_seconds, **kwargs)

    monkeypatch.setattr(alerts_repo, "find_existing_alert", capture_window)
    alert_data = {
        "source": "alertmanager",
        "forced_route_id": route.id,
        "external_id": "runtime-window-1",
        "dedup_key": "runtime-window-1",
        "title": "Runtime window",
        "message": "Runtime window",
        "severity": "warning",
        "status": "firing",
        "labels": {"alertname": "RuntimeWindow"},
        "payload": {},
    }

    upsert_alert(alert_data)

    assert captured["window_seconds"] == 17


def test_lifecycle_persists_orchestration_notification_policy_override(db):
    group = create_group()
    team = create_team(group)
    route = create_route(
        team,
        source="alertmanager",
        notification_channel_mode="route_only",
    )
    channel = create_channel(group, team)
    policy = create_notification_policy(team)
    rule = create_notification_policy_rule(
        policy,
        channels=[channel],
    )
    _publish(
        group,
        _always([
            {
                "type": "set_notification_policy",
                "notification_policy_id": policy.id,
            },
        ]),
    )
    alert_data = {
        "source": "alertmanager",
        "forced_route_id": route.id,
        "external_id": "runtime-notification-policy-1",
        "dedup_key": "runtime-notification-policy-1",
        "title": "Notification policy override",
        "message": "Notification policy override",
        "severity": "warning",
        "status": "firing",
        "labels": {"alertname": "RuntimeNotificationPolicy"},
        "payload": {},
    }

    result = upsert_alert(alert_data)
    resolution = resolve_notification_channels(result.group)

    assert result.alert.notification_policy_id == policy.id
    assert result.group.notification_policy_id == policy.id
    assert resolution.policy_id == policy.id
    assert resolution.mode == "service_policy"
    assert resolution.matched_rule_ids == [rule.id]
    assert [resolved.id for resolved in resolution.channels] == [channel.id]
    assert "orchestration_notification_policy_override" in resolution.notes
    assert resolution.channel_sources[channel.id] == [
        {
            "source": "orchestration_policy",
            "rule_id": rule.id,
        },
    ]


def test_lifecycle_applies_orchestration_escalation_and_priority_policies(db):
    group = create_group()
    team = create_team(group)
    route = create_route(team, source="alertmanager")
    assignee = create_user(group=group)

    escalation_policy = create_escalation_policy(team)
    escalation_rule = create_escalation_policy_rule(
        escalation_policy,
        delay_seconds=0,
        target_type="user",
        user=assignee,
    )

    priority = incidents_repo.get_priority_by_slug("p1")
    priority_policy = create_priority_policy(team)
    priority_rule = create_priority_policy_rule(
        priority_policy,
        priority,
        matchers={},
    )

    _publish(
        group,
        _always([
            {
                "type": "set_escalation_policy",
                "escalation_policy_id": escalation_policy.id,
            },
            {
                "type": "set_priority_policy",
                "priority_policy_id": priority_policy.id,
            },
        ]),
    )
    alert_data = {
        "source": "alertmanager",
        "forced_route_id": route.id,
        "external_id": "runtime-policy-selection-1",
        "dedup_key": "runtime-policy-selection-1",
        "title": "Policy selection",
        "message": "Policy selection",
        "severity": "info",
        "status": "firing",
        "labels": {"alertname": "RuntimePolicySelection"},
        "payload": {},
    }

    result = upsert_alert(alert_data)

    assert result.alert.escalation_policy_id == escalation_policy.id
    assert result.alert.escalation_rule_id == escalation_rule.id
    assert result.alert.assignee_id == assignee.id
    assert result.group.escalation_policy_id == escalation_policy.id
    assert result.group.escalation_rule_id == escalation_rule.id
    assert result.group.assignee_id == assignee.id
    assert result.group.priority_slug == "p1"

    priority_step = next(
        step
        for step in alerts_repo.list_alert_explain_steps(result.trace.row)
        if step.code == "priority_resolution"
    )
    assert priority_step.data["policy_id"] == priority_policy.id
    assert priority_step.data["policy_source"] == "orchestration"
    assert priority_step.data["rule_id"] == priority_rule.id


def test_global_orchestration_can_record_compact_alert_trace(db):
    group = create_group()
    team = create_team(group)
    route = create_route(team, source="alertmanager")
    _publish(
        group,
        _always([{"type": "set_trace_level", "level": "compact"}]),
    )
    alert_data = {
        "source": "alertmanager",
        "forced_route_id": route.id,
        "external_id": "runtime-trace-compact-1",
        "dedup_key": "runtime-trace-compact-1",
        "title": "Compact trace",
        "message": "Compact trace",
        "severity": "warning",
        "status": "firing",
        "labels": {"alertname": "RuntimeTraceCompact"},
        "payload": {"large": {"diagnostic": "value"}},
    }

    result = upsert_alert(alert_data)

    assert result.trace_id
    trace = AlertExplainTrace.get(AlertExplainTrace.trace_id == result.trace_id)
    steps = list(
        AlertExplainStep.select().where(AlertExplainStep.trace == trace.id)
    )
    assert trace.trace_level == "compact"
    assert trace.input_summary == {}
    assert trace.result == {}
    assert steps
    assert all(step.data == {} for step in steps)


def test_global_orchestration_can_disable_alert_trace_storage(db):
    group = create_group()
    team = create_team(group)
    route = create_route(team, source="alertmanager")
    _publish(
        group,
        _always([{"type": "set_trace_level", "level": "disabled"}]),
    )
    alert_data = {
        "source": "alertmanager",
        "forced_route_id": route.id,
        "external_id": "runtime-trace-disabled-1",
        "dedup_key": "runtime-trace-disabled-1",
        "title": "Disabled trace",
        "message": "Disabled trace",
        "severity": "warning",
        "status": "firing",
        "labels": {"alertname": "RuntimeTraceDisabled"},
        "payload": {"large": {"diagnostic": "value"}},
    }

    trace_count_before = AlertExplainTrace.select().count()
    step_count_before = AlertExplainStep.select().count()
    result = upsert_alert(alert_data)

    assert result.group is not None
    assert result.alert is not None
    assert result.trace_id is None
    assert AlertExplainTrace.select().count() == trace_count_before
    assert AlertExplainStep.select().count() == step_count_before


def test_last_matching_global_trace_level_action_wins(db):
    group = create_group()
    team = create_team(group)
    route = create_route(team, source="alertmanager")
    _publish(
        group,
        _always([
            {"type": "set_trace_level", "level": "compact"},
            {"type": "set_trace_level", "level": "full"},
        ]),
    )
    alert_data = {
        "source": "alertmanager",
        "forced_route_id": route.id,
        "external_id": "runtime-trace-last-wins-1",
        "dedup_key": "runtime-trace-last-wins-1",
        "title": "Last trace action wins",
        "message": "Last trace action wins",
        "severity": "warning",
        "status": "firing",
        "labels": {"alertname": "RuntimeTraceLastWins"},
        "payload": {},
    }

    result = upsert_alert(alert_data)
    trace = AlertExplainTrace.get(AlertExplainTrace.trace_id == result.trace_id)

    assert trace.trace_level == "full"
    assert trace.input_summary["title"] == "Last trace action wins"


def test_global_orchestration_can_reduce_incoming_alert_event_history(db):
    group = create_group()
    team = create_team(group)
    route = create_route(team, source="alertmanager")
    _publish(
        group,
        _always([{"type": "set_alert_event_history", "level": "initial"}]),
    )
    alert_data = {
        "source": "alertmanager",
        "forced_route_id": route.id,
        "external_id": "runtime-history-initial-1",
        "dedup_key": "runtime-history-initial-1",
        "title": "Noisy alert",
        "message": "first",
        "severity": "warning",
        "status": "firing",
        "labels": {"alertname": "RuntimeHistoryInitial"},
        "payload": {},
    }

    first = upsert_alert(dict(alert_data))
    updated = dict(alert_data)
    updated["message"] = "second"
    upsert_alert(updated)

    event_types = [
        event.event_type
        for event in AlertEvent.select()
        .where(AlertEvent.alert == first.alert.id)
        .order_by(AlertEvent.id.asc())
    ]

    assert event_types == ["created"]


def test_service_orchestration_can_override_global_alert_event_history(db):
    group = create_group()
    team = create_team(group)
    service = create_service(team, name="Noisy API", slug="noisy-api")
    route = create_route(team, source="alertmanager", service=service)
    _publish(
        group,
        _always([{"type": "set_alert_event_history", "level": "disabled"}]),
    )
    _publish(
        group,
        _always([{"type": "set_alert_event_history", "level": "full"}]),
        scope="service",
        service=service,
    )
    alert_data = {
        "source": "alertmanager",
        "forced_route_id": route.id,
        "service_id": service.id,
        "external_id": "runtime-history-service-1",
        "dedup_key": "runtime-history-service-1",
        "title": "Service override",
        "message": "first",
        "severity": "warning",
        "status": "firing",
        "labels": {"alertname": "RuntimeHistoryService"},
        "payload": {},
    }

    first = upsert_alert(dict(alert_data))
    updated = dict(alert_data)
    updated["message"] = "second"
    second = upsert_alert(updated)

    event_types = [
        event.event_type
        for event in AlertEvent.select()
        .where(AlertEvent.alert == first.alert.id)
        .order_by(AlertEvent.id.asc())
    ]

    assert second.alert.message == "second"
    assert event_types == ["created", "updated"]


def test_last_matching_alert_event_history_action_wins(db):
    group = create_group()
    team = create_team(group)
    route = create_route(team, source="alertmanager")
    _publish(
        group,
        _always([
            {"type": "set_alert_event_history", "level": "full"},
            {"type": "set_alert_event_history", "level": "disabled"},
        ]),
    )
    runtime = run_event_orchestration({
        "source": "alertmanager",
        "forced_route_id": route.id,
        "external_id": "runtime-history-last-1",
        "dedup_key": "runtime-history-last-1",
        "title": "Last event history action wins",
        "labels": {},
        "payload": {},
    })

    assert runtime.alert_event_history == "disabled"


def test_simulator_matches_published_runtime_reopen_policy_without_mutation(db):
    """Simulation uses the published rule but never creates or reopens an AlertGroup."""
    scope = create_group()
    team = create_team(scope)
    route = create_route(team, source="alertmanager", group_by=["alertname"])
    orchestration = _publish(scope, _always([
        {"type": "set_grouping", "reopen_window_seconds": 300, "window_seconds": 17},
    ]), mode="active", compatibility="hybrid")
    event = {
        "source": "alertmanager", "forced_route_id": route.id,
        "dedup_key": "reopen-simulator-parity", "external_id": "reopen-simulator-parity",
        "title": "DiskFull", "status": "firing",
        "labels": {"alertname": "DiskFull"}, "payload": {},
    }
    before = (
        Alert.select().count(),
        AlertGroup.select().count(),
        OrchestrationExecution.select().count(),
    )

    simulation = simulate_event(orchestration.id, copy.deepcopy(event))

    assert simulation["executed"] is True
    assert simulation["final_context"]["result"]["grouping"]["reopen_window_seconds"] == 300
    assert simulation["final_context"]["result"]["grouping"]["window_seconds"] == 17
    assert (
        Alert.select().count(),
        AlertGroup.select().count(),
        OrchestrationExecution.select().count(),
    ) == before

    runtime = run_event_orchestration(copy.deepcopy(event))
    assert runtime.grouping_reopen_window_seconds == 300
    assert runtime.grouping_window_seconds == 17
    assert Alert.select().count() == before[0]
    assert AlertGroup.select().count() == before[1]

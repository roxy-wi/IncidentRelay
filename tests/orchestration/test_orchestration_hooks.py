"""Scheduled actions use the locked AlertGroup and never replay routing."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from importlib import import_module
from threading import Event

import pytest

from app.modules.common import utc_now
from app.modules.db.models import (
    AlertExplainTrace, AlertGroup, AlertGroupReview, Incident, IncidentAlertGroupLink, IncidentDraft,
    IncidentResponder, OrchestrationExecution, OrchestrationHook,
)
from app.services.alerts.escalation import maybe_escalate_alert_by_policy
from app.services.alerts.lifecycle import upsert_alert
from app.services.incidents import core
from app.services.orchestration import hooks
from app.services.orchestration.actions import validate_action
from app.services.orchestration.hooks import process_due_hooks
from app.services.orchestration.pending import process_due_pending_events
from app.services.orchestration.simulator import OrchestrationSimulationNotFound, event_from_execution, simulate_event
from app.services.scheduler import orchestration_hook_job
from app.settings import Config
from tests.factories import (
    add_user_to_team, create_escalation_policy, create_escalation_policy_rule,
    create_group, create_rotation, create_route, create_service, create_team, create_user,
)
from tests.orchestration.test_incident_assignments import _schedule
from tests.orchestration.test_orchestration_runtime import _always, _incident_signal, _publish


DURATION = {"type": "duration", "seconds": 300}
ESCALATION = {"type": "escalation", "level": 1}
DECLARE = {"type": "declare_incident", "trigger": DURATION}


def test_hook_migration_preserves_queued_work_and_guards_rollback(db):
    migration = import_module("app.migrations.20261219010000_orchestration_hooks")
    migration.downgrade()
    migration.upgrade()
    team = create_team(create_group())
    _publish(team.group, _always([DECLARE]))
    upsert_alert(_incident_signal(create_route(team)))
    hook = OrchestrationHook.get()

    migration.upgrade()
    with pytest.raises(RuntimeError, match="Cannot drop stored orchestration hooks"):
        migration.downgrade()
    assert OrchestrationHook.get_by_id(hook.id).plan == hook.plan
    assert process_due_hooks(now=hook.due_at)["done"] == 1
    assert Incident.get().team_id == team.id


def test_duration_schedules_once_without_resetting_or_replaying_intake(db):
    group = create_group()
    team = create_team(group)
    event = _incident_signal(create_route(team))
    rule = _publish(group, _always([DECLARE]))
    preview = simulate_event(rule.id, event, version_id=rule.active_version_id)["selected"]
    assert preview["hooks"] == [{**DECLARE, "outcome": "would_schedule"}]
    assert "incident_automation" not in preview
    assert not OrchestrationHook.select().exists()
    saved = upsert_alert(dict(event))
    hook = OrchestrationHook.get()
    assert hook.episode.alert_group_id == saved.group_id
    assert hook.due_at == hook.episode.started_at + timedelta(seconds=300)
    assert OrchestrationExecution.get().trace_json["hooks"][0]["outcome"] == "scheduled"
    upsert_alert(dict(event))
    assert OrchestrationHook.select().count() == 1
    assert not process_due_hooks(now=hook.due_at - timedelta(seconds=1))["done"]
    assert not Incident.select().exists()
    assert process_due_hooks(now=hook.due_at)["done"] == 1
    assert Incident.get().team_id == team.id
    last = OrchestrationExecution.select().order_by(OrchestrationExecution.id.desc()).get()
    assert last.trace_json["hook"]["trigger"] == DURATION
    assert last.trace_json["result"]["rules"][0]["name"] == "always"
    assert event_from_execution(last)["title"] == event["title"]
    assert last.trace_json["incident_automation"]["outcome"] == "created"
    assert last.alert_group_id == saved.group_id
    assert AlertExplainTrace.get(outcome="orchestration_hook").group_id == saved.group_id
    upsert_alert(dict(event))
    assert not process_due_hooks(now=hook.due_at)["done"]
    assert OrchestrationExecution.select().count() == 4
    assert Incident.select().count() == 1
    OrchestrationExecution.delete_by_id(last.trace_json["hook"]["origin_execution_id"])
    with pytest.raises(OrchestrationSimulationNotFound):
        event_from_execution(last)


@pytest.mark.parametrize("mode", ["pause", "shadow", "suppress", "drop"])
def test_only_activation_schedules_a_paused_action(db, mode):
    group = create_group()
    event = _incident_signal(create_route(create_team(group)))
    actions = [DECLARE]
    if mode != "shadow":
        actions.append({"type": mode, **({"seconds": 20} if mode == "pause" else {})})
    _publish(group, _always(actions), mode="shadow" if mode == "shadow" else "active", confirm_catch_all_drop=True)
    upsert_alert(event)
    assert not OrchestrationHook.select().exists()
    if mode == "pause":
        assert process_due_pending_events(now=utc_now() + timedelta(minutes=1))["activated"] == 1
        assert OrchestrationHook.select().count() == 1
        assert not Incident.select().exists()


@pytest.mark.parametrize("trigger", [
    None, [], {}, {"type": []}, {"type": "duration", "seconds": True},
    {"type": "duration", "seconds": -1}, {"type": "duration", "seconds": 2147483648},
    {"type": "escalation", "level": 0}, {"type": "escalation", "level": "{{event.level}}"},
    {"type": "escalation", "level": 2, "seconds": 1},
])
def test_reject_invalid_trigger(trigger):
    assert validate_action({**DECLARE, "trigger": trigger})
    assert validate_action({"type": "set_title", "value": "test", "trigger": DURATION})


def test_real_escalation_proposes_a_draft_without_waiting_for_new_delivery(db, monkeypatch):
    team = create_team(create_group())
    policy = create_escalation_policy(team)
    for position in (1, 2):
        user = create_user(group=team.group)
        add_user_to_team(team, user)
        create_escalation_policy_rule(
            policy, position=position, delay_seconds=0, rotation=create_rotation(team, users=[user]),
        )
    route = create_route(team, escalation_policy=policy)
    _publish(team.group, _always([{"type": "create_incident_draft", "trigger": ESCALATION}]))
    monkeypatch.setattr("app.services.alerts.escalation._deliver_escalation_notification", lambda group: None)
    group = upsert_alert(_incident_signal(route)).group
    assert group.escalation_level == 0
    assert not process_due_hooks(now=utc_now() + timedelta(days=1))["done"]
    assert maybe_escalate_alert_by_policy(group)
    assert group.escalation_level == 1
    assert not IncidentDraft.select().exists()
    assert orchestration_hook_job()["done"] == 1
    assert IncidentDraft.get().episode_id == group.current_episode_id
    assert not Incident.select().exists()
    assert AlertGroup.get_by_id(group.id).escalation_level == 1


def test_resolution_and_reopen_start_a_separate_timer(db):
    team = create_team(create_group())
    event = _incident_signal(create_route(team))
    _publish(team.group, _always([DECLARE, {"type": "set_grouping", "reopen_window_seconds": 300}]))
    original = upsert_alert(dict(event))
    old = OrchestrationHook.get()
    upsert_alert({**event, "status": "resolved"})
    assert upsert_alert(dict(event)).group_id == original.group_id
    assert process_due_hooks()["cancelled"] == 1
    assert OrchestrationHook.get_by_id(old.id).state == "cancelled"
    current = OrchestrationHook.get(state="pending")
    assert old.episode_id != current.episode_id
    assert process_due_hooks(now=current.due_at)["done"] == 1
    assert Incident.select().count() == 1


def test_independent_thresholds_in_service_rule_do_not_replay_immediate_actions(db):
    team = create_team(create_group())
    service = create_service(team)
    event = _incident_signal(create_route(team, service=service))
    _publish(team.group, _always([
        {"type": "set_title", "value": "Service outage"},
        DECLARE,
        {"type": "set_alert_group_classification", "classification": "known_issue",
         "trigger": {"type": "duration", "seconds": 10}},
    ]), scope="service", service=service)
    saved = upsert_alert(dict(event))
    assert saved.group.title == "Service outage"
    assert OrchestrationHook.select().count() == 2
    assert process_due_hooks(now=OrchestrationHook.get(threshold=10).due_at)["done"] == 1
    assert AlertGroupReview.get().classification == "known_issue"
    assert not Incident.select().exists()
    AlertGroup.update(title="Revised by operator").where(AlertGroup.id == saved.group_id).execute()
    assert process_due_hooks(now=OrchestrationHook.get(threshold=300).due_at)["done"] == 1
    assert Incident.get().title == "Revised by operator"


def test_unknown_episode_start_never_creates_a_timer(db):
    team = create_team(create_group())
    event = _incident_signal(create_route(team))
    episode = upsert_alert(dict(event)).group.current_episode
    episode.start_quality = "unknown"
    episode.started_at = None
    episode.save()
    _publish(team.group, _always([DECLARE]))
    upsert_alert(event)
    assert not OrchestrationHook.select().exists()
    assert OrchestrationExecution.get().trace_json["hooks"][0]["outcome"] == "unknown_start"


@pytest.mark.parametrize("change", ["disabled", "shadow", "republished", "team", "route", "silenced", "suppressed"])
def test_recheck_published_rule_ownership_and_suppression(db, change):
    team = create_team(create_group())
    rule = _publish(team.group, _always([DECLARE]))
    route = create_route(team)
    group = upsert_alert(_incident_signal(route)).group
    if change == "disabled":
        rule.enabled = False
        rule.save()
    elif change == "shadow":
        rule.mode = "shadow"
        rule.save()
    elif change == "republished":
        rule.active_version_id = None
        rule.save()
    elif change == "team":
        team.group = create_group()
        team.save()
    elif change == "route":
        route.enabled = False
        route.save()
    elif change == "silenced":
        group.silenced = True
        group.save()
    else:
        group.orchestration_suppressed = True
        group.save()
    assert process_due_hooks(now=OrchestrationHook.get().due_at)["cancelled"] == 1
    assert not Incident.select().exists()


def test_failure_rolls_back_whole_batch_then_uses_current_duty(db, monkeypatch):
    monkeypatch.setattr(Config, "ORCHESTRATION_PENDING_RETRY_BASE_SECONDS", 10)
    team = create_team(create_group())
    _publish(team.group, _always([
        {"type": "assign_incident_participant", "role": "responder", "trigger": DURATION},
        {"type": "set_alert_group_classification", "classification": "incident", "trigger": DURATION},
        DECLARE,
    ]))
    upsert_alert(_incident_signal(create_route(team)))
    responder = create_user(group=team.group)
    _schedule(team, responder)
    assert OrchestrationHook.select().count() == 1
    due = OrchestrationHook.get().due_at

    def fail(*args, **kwargs):
        raise RuntimeError("participant audit failed")

    with monkeypatch.context() as patch:
        patch.setattr("app.services.incidents.participants._audit", fail)
        assert process_due_hooks(now=due)["pending"] == 1
    assert not Incident.select().exists()
    assert not IncidentResponder.select().exists()
    assert OrchestrationExecution.select().count() == 1
    assert not process_due_hooks(now=due)["done"]
    assert process_due_hooks(now=due + timedelta(seconds=10))["done"] == 1
    assert IncidentResponder.get().target_user_id == responder.id
    assert AlertGroupReview.get().incident_id == Incident.get().id
    assert OrchestrationExecution.select().count() == 2


def test_retry_limit_does_not_block_the_next_job(db, monkeypatch):
    team = create_team(create_group())
    _publish(team.group, _always([DECLARE]))
    route = create_route(team, group_by=["host"])
    first = upsert_alert(_incident_signal(route))
    second = upsert_alert({**_incident_signal(route, "second"), "title": "Another failure"})
    execute = hooks._execute

    def fail_first(hook, group, *args):
        if group.id == first.group_id:
            raise RuntimeError("failed to write the first job")
        return execute(hook, group, *args)

    monkeypatch.setattr(hooks, "_execute", fail_first)
    monkeypatch.setattr(Config, "ORCHESTRATION_PENDING_MAX_ATTEMPTS", 1)
    due = utc_now() + timedelta(hours=1)
    results = process_due_hooks(now=due)
    assert results["failed"] == results["done"] == 1
    assert OrchestrationHook.get(state="failed").attempts == 1
    assert IncidentAlertGroupLink.get().alert_group_id == second.group_id
    assert not any(process_due_hooks(now=due + timedelta(hours=1)).values())


@pytest.mark.postgresql
def test_two_schedulers_claim_different_rows_with_batch_size_one(db, monkeypatch):
    if "postgres" not in db.__class__.__name__.lower():
        pytest.skip("requires PostgreSQL")
    group = create_group()
    _publish(group, _always([DECLARE]))
    first, second = create_team(group), create_team(group)
    for team in (first, second):
        upsert_alert(_incident_signal(create_route(team), key=str(team.id)))
    OrchestrationHook.update(due_at=utc_now()).execute()
    monkeypatch.setattr(Config, "ORCHESTRATION_PENDING_BATCH_SIZE", 1)
    entered, release = Event(), Event()
    execute = hooks._execute

    def wait_on_first(hook, *args):
        if hook.plan["team_id"] == first.id:
            entered.set()
            assert release.wait(timeout=15)
        return execute(hook, *args)

    monkeypatch.setattr(hooks, "_execute", wait_on_first)
    with ThreadPoolExecutor(max_workers=2) as pool:
        worker = pool.submit(orchestration_hook_job)
        try:
            assert entered.wait(timeout=8)
            assert pool.submit(orchestration_hook_job).result(timeout=8)["done"] == 1
            assert Incident.get().team_id == second.id
            assert not pool.submit(orchestration_hook_job).result(timeout=8)["done"]
        finally:
            release.set()
        assert worker.result(timeout=8)["done"] == 1
    assert {row.team_id for row in Incident.select()} == {first.id, second.id}
    assert OrchestrationExecution.select().count() == 4
    assert OrchestrationHook.select().where(OrchestrationHook.state == "done").count() == 2


def test_interrupted_worker_releases_claim_and_uncommitted_effects(db, monkeypatch):
    team = create_team(create_group())
    _publish(team.group, _always([DECLARE]))
    upsert_alert(_incident_signal(create_route(team)))
    OrchestrationHook.update(due_at=utc_now()).execute()
    execute = hooks._execute

    class WorkerStopped(BaseException):
        pass

    def interrupt_after_write(*args):
        execute(*args)
        assert Incident.select().count() == 1
        raise WorkerStopped

    with ThreadPoolExecutor(max_workers=1) as pool, monkeypatch.context() as patch:
        patch.setattr(hooks, "_execute", interrupt_after_write)
        with pytest.raises(WorkerStopped):
            pool.submit(orchestration_hook_job).result(timeout=8)
    assert not Incident.select().exists()
    assert OrchestrationHook.get().state == "pending"
    assert OrchestrationHook.get().attempts == 0
    assert orchestration_hook_job()["done"] == 1
    assert Incident.select().count() == 1
    assert OrchestrationExecution.select().count() == 2


@pytest.mark.postgresql
def test_incident_lock_defers_whole_hook_without_spending_retry_budget(db):
    if "postgres" not in db.__class__.__name__.lower():
        pytest.skip("requires PostgreSQL")
    team = create_team(create_group())
    _publish(team.group, _always([DECLARE, {"type": "attach_to_open_incident", "trigger": DURATION}]))
    event = _incident_signal(create_route(team))
    incident = core.create_incident(team_id=team.id, title=event["title"])
    group = upsert_alert(event).group
    OrchestrationHook.update(due_at=utc_now()).execute()
    with ThreadPoolExecutor(max_workers=1) as pool, core.mutable_incident(incident.id):
        assert pool.submit(orchestration_hook_job).result(timeout=8)["pending"] == 1
    assert OrchestrationHook.get().attempts == 0
    assert not IncidentAlertGroupLink.select().exists()
    assert OrchestrationExecution.select().count() == 1
    assert orchestration_hook_job()["done"] == 1
    assert IncidentAlertGroupLink.get(incident=incident.id).alert_group_id == group.id
    assert Incident.select().count() == 1

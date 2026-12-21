"""Run opted-in AlertGroup actions without replaying intake or notifications."""

import logging

from peewee import SqliteDatabase

from app.db import database_proxy as db
from app.modules.common import utc_now
from app.modules.db.models import (
    Alert, AlertGroup, AlertGroupEpisode, AlertRoute, EventOrchestration,
    OrchestrationExecution, OrchestrationHook, Service, Team,
)
from app.modules.db.transactions import write_transaction
from app.services.alerts.explain import AlertExplainTrace, resolve_alert_explain_trace_level
from app.services.incidents.automation import group_action_skip_reason
from app.services.orchestration.actions import CLASSIFICATION_ACTION
from app.services.orchestration.alert_groups import apply_group_actions
from app.services.orchestration.pending import next_retry_at
from app.services.orchestration.publication import is_current_action
from app.services.orchestration.runtime import RuntimeResult, RuntimeStep, _trace_runtime

logger = logging.getLogger(__name__)


class _Busy(Exception):
    """Release the entire batch so it can be retried on the next tick."""


def _due(now, after_id):
    hook = OrchestrationHook.alias("hook")
    return (
        hook.select()
        .join(AlertGroupEpisode, on=(hook.episode == AlertGroupEpisode.id))
        .join(AlertGroup, on=(AlertGroupEpisode.alert_group == AlertGroup.id))
        .where(
            hook.id > after_id, hook.state == "pending",
            (AlertGroupEpisode.state != "open") | (
                (hook.due_at.is_null() | (hook.due_at <= now))
                & (
                    (hook.kind == "duration")
                    | ((hook.kind == "escalation") & (AlertGroup.escalation_level >= hook.threshold))
                )
            ),
        )
        .order_by(hook.id)
    )


def _lock(model, row_id, *, shared=False):
    query = model.select().where(model.id == row_id)
    if not isinstance(db.obj, SqliteDatabase):
        query = query.for_update("FOR SHARE SKIP LOCKED" if shared else "FOR UPDATE SKIP LOCKED")
    row = query.first()
    if not row and model.select().where(model.id == row_id).exists():
        raise _Busy
    return row


def _execute(hook, group, alert, rule, runtime):
    plan = hook.plan
    origin = plan["origin"]
    execution = OrchestrationExecution.create(
        group=runtime.group_id, orchestration=rule.id, version=hook.version_id,
        source=alert.source, alert_group_id=group.id, alert_id=alert.id,
        disposition="process", matched_rule_count=1,
        trace_json={
            "applied": True, "mode": rule.mode, "compatibility_mode": rule.compatibility_mode,
            "result": {
                "matched_rule_count": 1,
                "rules": [{
                    "path": hook.rule_path, "name": plan["rule_name"], "matched": True,
                    "actions": [
                        {"type": action["type"], "code": "action_planned", "success": True, "after": action}
                        for action in plan["actions"]
                    ],
                }],
            },
            "hook": {
                "trigger": plan["actions"][0]["trigger"], "episode_id": hook.episode_id,
                "rule_path": hook.rule_path, "origin_execution_id": origin["execution_id"],
            },
        },
    )
    runtime.steps.append(RuntimeStep(
        orchestration_id=rule.id, version_id=hook.version_id, scope=rule.scope, mode=rule.mode,
        compatibility_mode=rule.compatibility_mode, applied=True, execution_id=execution.id,
        duration_ms=0, matched_rule_count=1,
    ))
    for action in plan["actions"]:
        params = {k: v for k, v in action.items() if k not in {"type", "trigger"}}
        after = params["classification"] if action["type"] == CLASSIFICATION_ACTION else params
        runtime.plan_group_action(action["type"], after, {**origin, "execution_id": execution.id})

    trace = AlertExplainTrace(source=alert.source, dedup_key=alert.dedup_key, buffered=True)
    trace.attach(group=group, alert=alert)
    _trace_runtime(trace, runtime, phase=hook.kind)
    result = apply_group_actions(group, alert, runtime, trace)[execution.id]
    outcomes = [result.get(key, {}) for key in ("incident_automation", "classification_automation")]
    outcomes.extend(result.get("participant_automation", {}).values())
    if any(item.get("outcome") == "busy" for item in outcomes):
        raise _Busy
    trace.finish(outcome="orchestration_hook", result=result)
    trace.apply_level(resolve_alert_explain_trace_level(plan["trace_level"]))


def _dispatch(hook):
    if hook.episode.state != "open":
        return "cancelled"
    plan = hook.plan
    route = _lock(AlertRoute, plan["route_id"], shared=True) if plan["route_id"] else None
    team = _lock(Team, plan["team_id"])
    service = _lock(Service, plan["service_id"], shared=True) if plan["service_id"] else None
    group = _lock(AlertGroup, hook.episode.alert_group_id)
    if (not group or group.current_episode_id != hook.episode_id
            or not team or team.group_id != plan["group_id"] or group.team_id != team.id
            or group.route_id != plan["route_id"] or group.service_id != plan["service_id"]
            or (group.route_id and (not route or route.deleted or not route.enabled or route.team_id != team.id))
            or (group.service_id and (not service or service.team_id != team.id))):
        return "cancelled"
    if hook.kind == "escalation" and group.escalation_level < hook.threshold:
        return "pending"
    rule = _lock(EventOrchestration, plan["origin"]["orchestration_id"], shared=True)
    if (not rule or not is_current_action(plan["origin"], plan["group_id"])
            or (rule.scope == "service" and rule.service_id != group.service_id)):
        return "cancelled"
    alert = Alert.select().where(
        Alert.group == group.id, Alert.team == team.id, Alert.service == group.service_id,
        Alert.route == group.route_id, Alert.source == plan["source"], Alert.status == "firing",
        Alert.silenced == False, Alert.maintenance_suppressed == False, Alert.orchestration_suppressed == False,
    ).order_by(Alert.id).first()
    runtime = RuntimeResult(
        group_id=team.group_id, compatibility_mode=rule.compatibility_mode,
        route=route, team=team, service=service, trace_level=plan["trace_level"],
    )
    if not alert or group.orchestration_suppressed or group_action_skip_reason(group, alert, runtime):
        return "cancelled"
    _execute(hook, group, alert, rule, runtime)
    return "done"


def process_due_hooks(*, limit=100, now=None):
    """Commit a hook and its effects together. Competing workers skip locked rows."""
    now = now or utc_now()
    counts = {"done": 0, "cancelled": 0, "failed": 0, "pending": 0}
    sqlite = isinstance(db.obj, SqliteDatabase)
    if sqlite and not _due(now, 0).exists():
        return counts  # Avoid reserving the SQLite writer on idle ticks.

    after_id = 0
    for _ in range(limit):
        with write_transaction():
            query = _due(now, after_id)
            if not sqlite:
                # Claim before LIMIT. Only lock the queue row here, so intake's
                # Route -> Team -> Service -> AlertGroup lock order stays intact.
                query = query.for_update("FOR UPDATE OF hook SKIP LOCKED")
            hook = query.first()
            if not hook:
                break
            after_id = hook.id
            try:
                # Retain the claim if an action fails, but roll back all its effects.
                with db.atomic():
                    hook.state = _dispatch(hook)
            except _Busy:
                counts["pending"] += 1
                continue
            except Exception:
                logger.exception("Orchestration hook %s failed", hook.id)
                hook.attempts += 1
                hook.due_at = next_retry_at(hook.attempts, now=now)
                hook.state = "pending" if hook.due_at else "failed"
            hook.save(only=[OrchestrationHook.state, OrchestrationHook.attempts, OrchestrationHook.due_at])
            counts[hook.state] += 1
    return counts

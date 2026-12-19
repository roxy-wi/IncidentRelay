"""Published participant rules resolve schedules only when the Incident is available."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest

from app.modules.common import utc_now
from app.modules.db.models import (
    AlertGroup, AuditLog, Incident, IncidentDraft, IncidentEvent, IncidentResponder,
    OnCallRole, OrchestrationExecution,
)
from app.modules.db.orchestrations_repo import OrchestrationValidationError
from app.services.alerts.lifecycle import upsert_alert
from app.services.incidents import core
from app.services.incidents.coordinator import set_coordinator
from app.services.orchestration.actions import validate_action
from app.services.orchestration.pending import process_due_pending_events
from app.services.orchestration.simulator import simulate_event
from tests.factories import (
    create_group, create_rotation, create_rotation_override, create_route, create_service,
    create_team, create_user,
)
from tests.orchestration.test_orchestration_runtime import _always, _incident_signal, _publish
from tests.security.test_token_authorization import personal_token


DECLARE = {"type": "declare_incident"}


def _assign(role="responder", **params):
    return {"type": "assign_incident_participant", "role": role, **params}


def _schedule(team, user, slug="incident_responder"):
    rotation = create_rotation(team, users=[user], start_at=utc_now() - timedelta(days=2))
    rotation.on_call_role = slug
    rotation.save()
    return rotation


def _result():
    return OrchestrationExecution.select().order_by(
        OrchestrationExecution.id.desc(),
    ).get().trace_json["participant_automation"]


def _preview(rule, event):
    return simulate_event(rule.id, event, version_id=rule.active_version_id)["selected"]["participant_automation"]


def test_automatic_roles_resolve_eligible_users_once_and_preserve_manual_decisions(client, admin_headers, admin_user):
    group = create_group()
    team, coordination = create_team(group), create_team(group)
    lead, first, second, substitute = [create_user(group=group) for _ in range(4)]
    duty = OnCallRole.create(team=coordination, slug="duty-lead", name="Duty lead")
    command = _schedule(coordination, lead, duty.slug)
    _schedule(team, first)
    _schedule(team, first)
    _schedule(team, second)
    _schedule(team, create_user(group=create_group()))
    route = create_route(team)
    rule = _publish(group, _always([
        _assign("commander"), _assign(), DECLARE, {"type": "set_coordinator", "coordinator_role_id": duty.id},
    ]))
    event = _incident_signal(route)
    assert _preview(rule, event) == {
        "commander": {"outcome": "would_assign", "count": 1},
        "responder": {"outcome": "would_assign", "count": 2},
    }
    assert not IncidentResponder.select().exists() and not Incident.select().exists()
    result = upsert_alert(dict(event))
    assert _result() == {
        "commander": {"outcome": "assigned", "count": 1}, "responder": {"outcome": "assigned", "count": 2},
    }
    incident = Incident.get()
    assert incident.team_id == team.id and not incident.assignee_id
    assert AlertGroup.get_by_id(result.group_id).status == "firing"
    rows = list(IncidentResponder.select().order_by(IncidentResponder.id))
    assert {(p.role, p.target_user_id) for p in rows} == {
        ("commander", lead.id), ("responder", first.id), ("responder", second.id),
    }
    assert all(p.status == "accepted" and p.requested_by_id is None and p.accepted_by_id is None for p in rows)
    log = AuditLog.select().where(AuditLog.action == "incident.participant_add")
    assert log.count() == 3 and all(item.data["source"] == "orchestration" for item in log)
    url = f"/api/incidents/{incident.id}"
    limited, _ = personal_token(admin_user, scopes=["incidents:read"])
    for headers, full in ((admin_headers, True), (limited, False)):
        for endpoint in ("/events", "/activity"):
            items = client.get(url + endpoint, headers=headers).json
            data = next(item["data"] for item in items if item["event_type"] == "participant_added"
                        and item["data"]["role"] == "commander")
            assert data["source"] == "orchestration"
            for key in ("execution_id", "on_call_team_id", "on_call_role_id"):
                assert (key in data) == full
            if endpoint == "/activity":
                assert data["participant"]["username"] == lead.username
    now = utc_now()
    create_rotation_override(command, substitute, starts_at=now - timedelta(minutes=5), ends_at=now + timedelta(days=1))
    first_row = next(p for p in rows if p.target_user_id == first.id)
    assert client.delete(f"{url}/participants/{first_row.id}", headers=admin_headers).status_code == 204
    upsert_alert(dict(event))
    assert {v["outcome"] for v in _result().values()} == {"preserved"}
    people = client.get(url + "/participants", headers=admin_headers).json
    assert {p["user_id"] for p in people} == {lead.id, second.id}
    assert IncidentResponder.select().count() == 3


def test_empty_or_ambiguous_duty_never_blocks_declaration(db):
    group = create_group()
    team = create_team(group)
    duty = OnCallRole.get(team=team, slug="primary")
    for _ in range(2):
        _schedule(team, create_user(group=group), duty.slug)
    rule = _publish(group, _always([DECLARE, _assign("commander", on_call_role_id=duty.id), _assign()]))
    signal = _incident_signal(create_route(team))
    preview = _preview(rule, signal)
    assert preview["commander"]["outcome"] == "ambiguous"
    assert preview["responder"]["outcome"] == "no_coverage"
    upsert_alert(signal)
    assert _result() == preview
    assert Incident.select().count() == 1 and not IncidentResponder.select().exists()


@pytest.mark.parametrize("operation", ["retry", "recovery", "unlink"])
def test_standalone_assignment_retries_only_for_an_active_link_and_firing_alert(db, operation):
    team = create_team(create_group())
    signal = _incident_signal(create_route(team))
    initial = upsert_alert(dict(signal))
    incident = core.create_incident_from_alert_group(initial.group_id)
    rule = _publish(team.group, _always([_assign()]))
    upsert_alert(dict(signal))
    assert _result()["responder"]["outcome"] == "no_coverage"
    person = create_user(group=team.group)
    _schedule(team, person)
    if operation == "recovery":
        signal["status"] = "resolved"
        assert _preview(rule, signal)["responder"]["outcome"] == "inactive"
    elif operation == "unlink":
        core.unlink_alert_group(incident.id, initial.group_id)
    upsert_alert(signal)
    expected = {"retry": "assigned", "recovery": "inactive", "unlink": "link_required"}
    assert _result()["responder"]["outcome"] == expected[operation]
    assert [row.target_user_id for row in IncidentResponder.select()] == ([person.id] if operation == "retry" else [])


def test_existing_incident_uses_its_saved_coordinator_and_preserves_a_manual_responder(client, admin_headers):
    group = create_group()
    team, coordination = create_team(group), create_team(group)
    lead, engineer, operator = [create_user(group=group) for _ in range(3)]
    service = create_service(team)
    set_coordinator(service, OnCallRole.get(team=coordination, slug="primary").id)
    _schedule(coordination, lead, "primary")
    _schedule(team, engineer)
    signal = _incident_signal(create_route(team, service=service))
    incident = core.create_incident(team_id=team.id, title=signal["title"], service_id=service.id)
    set_coordinator(service, None)
    response = client.post(f"/api/incidents/{incident.id}/participants", headers=admin_headers,
                           json={"role": "responder", "user_id": operator.id})
    assert response.status_code == 201
    rule = _publish(group, _always([_assign("commander"), _assign(), {"type": "attach_to_open_incident"}]))
    assert _preview(rule, signal) == {
        "responder": {"outcome": "preserved", "count": 0},
        "commander": {"outcome": "would_assign", "count": 1},
    }
    upsert_alert(signal)
    assert _result()["commander"]["outcome"] == "assigned"
    assert {p.target_user_id for p in IncidentResponder.select()} == {lead.id, operator.id}


def test_service_rule_overrides_only_its_role_and_records_its_own_assignments(db):
    group = create_group()
    team, support = create_team(group), create_team(group)
    service = create_service(team)
    engineer, communications = create_user(group=group), create_user(group=group)
    _schedule(team, create_user(group=group))
    _schedule(support, engineer, "primary")
    _schedule(team, communications, "customer_communications")
    duty = OnCallRole.get(team=support, slug="primary")
    _publish(group, _always([DECLARE, _assign(), _assign("communications")]))
    override = _publish(group, _always([_assign(on_call_role_id=duty.id)]), scope="service", service=service)
    upsert_alert(_incident_signal(create_route(team, service=service)))
    assert {(p.role, p.target_user_id) for p in IncidentResponder.select()} == {
        ("responder", engineer.id), ("communications", communications.id),
    }
    first, second = OrchestrationExecution.select().order_by(OrchestrationExecution.id)
    assert list(first.trace_json["participant_automation"]) == ["communications"]
    assert list(second.trace_json["participant_automation"]) == ["responder"]
    events = IncidentEvent.select().where(IncidentEvent.event_type == "participant_added")
    assert {event.data["role"]: event.data["execution_id"] for event in events} == {
        "responder": second.id, "communications": first.id,
    }
    assert second.orchestration_id == override.id


@pytest.mark.parametrize("disable", [False, True])
def test_draft_confirmation_uses_current_shift_and_published_rule(client, admin_headers, disable):
    group = create_group()
    team = create_team(group)
    previous, current = create_user(group=group), create_user(group=group)
    schedule = _schedule(team, previous)
    rule = _publish(group, _always([{"type": "create_incident_draft"}, _assign()]))
    signal = _incident_signal(create_route(team))
    assert _preview(rule, signal)["responder"]["outcome"] == "deferred"
    upsert_alert(signal)
    assert not IncidentResponder.select().exists()
    assert _result()["responder"]["outcome"] == "deferred"
    draft = IncidentDraft.get()
    url = f"/api/alert-groups/{draft.alert_group_id}"
    assert client.get(url, headers=admin_headers).json["incident_draft"]["participant_roles"] == ["responder"]
    now = utc_now()
    create_rotation_override(schedule, current, starts_at=now - timedelta(minutes=1), ends_at=now + timedelta(hours=2))
    if disable:
        rule.enabled = False
        rule.save()
    for _ in range(2):
        assert client.post(f"{url}/incident-drafts/{draft.id}/confirm", headers=admin_headers).status_code == 200
    assert [row.target_user_id for row in IncidentResponder.select()] == ([] if disable else [current.id])
    audit = AuditLog.get(AuditLog.action == "incident.draft.confirmed")
    assert audit.data["participant_automation"]["responder"]["outcome"] == ("unavailable" if disable else "assigned")


@pytest.mark.parametrize("mode", ["shadow", "suppress", "pause", "no_link"])
def test_assignment_requires_a_real_active_link_and_obeys_dispositions(db, mode):
    group = create_group()
    team = create_team(group)
    initial, current = create_user(group=group), create_user(group=group)
    schedule = _schedule(team, initial)
    signal = _incident_signal(create_route(team))
    actions = [_assign()]
    if mode != "no_link":
        actions.append(DECLARE)
    if mode == "pause":
        actions.append({"type": "pause", "seconds": 20})
    if mode == "suppress":
        actions.append({"type": "suppress"})
    _publish(group, _always(actions), mode="shadow" if mode == "shadow" else "active")
    upsert_alert(signal)
    assert not Incident.select().exists() and not IncidentResponder.select().exists()
    if mode == "shadow":
        assert "participant_automation" not in OrchestrationExecution.get().trace_json
    elif mode == "pause":
        now = utc_now()
        create_rotation_override(schedule, current, starts_at=now - timedelta(minutes=1), ends_at=now + timedelta(hours=1))
        assert process_due_pending_events(now=now + timedelta(minutes=1))["activated"] == 1
        assert IncidentResponder.get().target_user_id == current.id
    else:
        assert _result()["responder"]["outcome"] == ("suppress" if mode == "suppress" else "link_required")


@pytest.mark.parametrize("params", [
    {"role": "stakeholder"}, {"user_id": 7}, {"on_call_role_id": True}, {"on_call_role_id": 1.5},
    {"on_call_role_id": "{{labels.duty}}"}, {"on_call_role_id": 0},
])
def test_role_reference_cannot_be_chosen_by_incoming_data(params):
    assert validate_action(_assign(**params), path="actions[0]")


def test_assignment_rule_protects_a_custom_duty_from_deletion(client, admin_headers):
    team = create_team(create_group())
    duty = OnCallRole.create(team=team, slug="support-duty", name="Support")
    _publish(team.group, _always([_assign(on_call_role_id=duty.id)]))
    result = client.delete(f"/api/on-call-roles/{duty.id}", headers=admin_headers)
    assert result.status_code == 409 and result.json["error"] == "role_in_orchestration"


def test_publisher_and_runtime_reject_out_of_group_duties(db):
    group = create_group()
    owner, duty_team = create_team(group), create_team(group)
    duty = OnCallRole.get(team=duty_team, slug="primary")
    _schedule(duty_team, create_user(group=group), duty.slug)
    _publish(group, _always([DECLARE, _assign(on_call_role_id=duty.id)]))
    foreign = create_group()
    with pytest.raises(OrchestrationValidationError):
        _publish(foreign, _always([_assign(on_call_role_id=duty.id)]))
    duty_team.group = foreign
    duty_team.save()
    upsert_alert(_incident_signal(create_route(owner)))
    assert _result()["responder"]["outcome"] == "no_duty"
    assert not IncidentResponder.select().exists()


def test_failure_rolls_back_whole_assignment_and_declaration(db, monkeypatch):
    team = create_team(create_group())
    _schedule(team, create_user(group=team.group))
    _publish(team.group, _always([DECLARE, _assign()]))

    def fail(*args, **kwargs):
        raise RuntimeError("participant audit failed")

    monkeypatch.setattr("app.services.incidents.participants._audit", fail)
    with pytest.raises(RuntimeError, match="participant audit failed"):
        upsert_alert(_incident_signal(create_route(team)))
    assert not Incident.select().exists() and not IncidentResponder.select().exists()
    assert not IncidentEvent.select().exists()


@pytest.mark.postgresql
def test_assignment_skips_locked_incident_then_retries_on_delivery(db):
    if "postgres" not in db.__class__.__name__.lower():
        pytest.skip("requires PostgreSQL")
    team = create_team(create_group())
    _schedule(team, create_user(group=team.group))
    signal = _incident_signal(create_route(team))
    initial = upsert_alert(dict(signal))
    incident = core.create_incident_from_alert_group(initial.group_id)
    _publish(team.group, _always([_assign()]))

    def ingest():
        with db.connection_context():
            return upsert_alert(dict(signal)).group_id

    with ThreadPoolExecutor(max_workers=1) as pool:
        with core.mutable_incident(incident.id):
            assert pool.submit(ingest).result(timeout=8) == initial.group_id
    assert _result()["responder"]["outcome"] == "busy"
    assert not IncidentResponder.select().exists()
    upsert_alert(signal)
    assert IncidentResponder.get().incident_id == incident.id

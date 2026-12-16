"""Only one operator can transfer the same links, even with simultaneous requests."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from app.db import database_proxy
from app.modules.db import incident_core_repo as repo
from app.modules.db.models import AuditLog, Incident, IncidentService
from app.services.incidents.core import IncidentConflictError, link_alert_group
from app.services.incidents.split import split_incident
from tests.factories import create_group, create_impact_alert_group, create_service, create_team


@pytest.mark.postgresql
def test_split_same_preview_concurrently(db, admin_user):
    team = create_team(create_group())
    service = create_service(team)
    source = Incident.create(team=team, title="Shared source")
    signal = create_impact_alert_group(team=team, service=service)
    link_alert_group(source.id, signal.id, relation_type="symptom")
    IncidentService.create(incident=source, service=service)
    fields = {"title": "New incident", "alert_group_ids": [signal.id], "service_ids": [service.id]}
    plan = split_incident(source.id, user=admin_user, **fields)
    barrier = Barrier(2)

    def confirm():
        with database_proxy.obj.connection_context():
            barrier.wait(timeout=10)
            try:
                return split_incident(source.id, user=admin_user, preview_token=plan["preview_token"], **fields)
            except IncidentConflictError:
                return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(confirm) for _ in range(2)]
        winners = [result for future in futures if (result := future.result(timeout=10)) is not None]
    assert len(winners) == 1
    target_id = winners[0]["target_incident_id"]
    assert Incident.select().count() == 2
    assert repo.active_link_for_group(signal.id).incident_id == target_id
    assert repo.active_link_for_group(signal.id).relation_type == "symptom"
    assert IncidentService.get().incident_id == target_id
    assert AuditLog.select().where(AuditLog.action == "incident.split").count() == 2


@pytest.mark.postgresql
def test_split_does_not_wait_on_an_alert_group_held_by_intake(db, admin_user):
    team = create_team(create_group())
    source = Incident.create(team=team, title="Original")
    signal = create_impact_alert_group(team=team, service=create_service(team))
    link_alert_group(source.id, signal.id)
    fields = {"title": "New incident", "alert_group_ids": [signal.id], "service_ids": []}
    plan = split_incident(source.id, user=admin_user, **fields)

    def confirm():
        with database_proxy.obj.connection_context():
            return split_incident(source.id, user=admin_user, preview_token=plan["preview_token"], **fields)

    with ThreadPoolExecutor(max_workers=1) as pool:
        with db.atomic():
            repo.lock_alert_group(signal.id)
            with pytest.raises(IncidentConflictError, match="busy"):
                pool.submit(confirm).result(timeout=5)
        assert Incident.select().count() == 1
        result = pool.submit(confirm).result(timeout=5)
    assert repo.active_link_for_group(signal.id).incident_id == result["target_incident_id"]

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from app.db import database_proxy
from app.modules.db import incident_core_repo as repo
from app.modules.db.models import Incident, IncidentMerge
from app.services.incidents.core import IncidentConflictError, link_alert_group
from app.services.incidents.merge import merge_incidents
from tests.factories import create_group, create_impact_alert_group, create_service, create_team


pytestmark = pytest.mark.postgresql


def test_competing_canonical_targets_cannot_both_win(db, admin_user):
    team = create_team(create_group())
    source = Incident.create(team=team, title="Shared source")
    targets = [Incident.create(team=team, title=name) for name in ("First", "Second")]
    signal = create_impact_alert_group(team=team, service=create_service(team))
    link_alert_group(source.id, signal.id, relation_type="primary")
    plans = [merge_incidents(source.id, target.id, user=admin_user) for target in targets]
    barrier = Barrier(2)

    def confirm(plan):
        target_id = plan["target"]["id"]
        with database_proxy.obj.connection_context():
            barrier.wait(timeout=10)
            try:
                merge_incidents(source.id, target_id, user=admin_user, preview_token=plan["preview_token"])
            except IncidentConflictError:
                return None
            return target_id

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(confirm, plan) for plan in plans]
        winners = [result for future in futures if (result := future.result(timeout=10)) is not None]
    assert len(winners) == 1
    assert IncidentMerge.get_by_id(source.id).merged_into_id == winners[0]
    assert repo.active_link_for_group(signal.id).incident_id == winners[0]

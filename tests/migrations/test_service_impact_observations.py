from importlib import import_module

import pytest

from app.modules.db.models import ServiceImpactSnapshot, ServiceImpactSnapshotItem
from app.services.service_catalog.impact_compaction import compact_service_impact_history
from app.modules.common import utc_now


def test_additive_upgrade_preserves_legacy_rows_and_guards_compacted_history(db):
    migration = import_module("app.migrations.20261130020000_service_impact_observations")
    migration.downgrade()
    try:
        now = utc_now()
        detail = {"reasons": ["long historical text"] * 40}
        original = {"explanation": detail}
        snapshot = ServiceImpactSnapshot.create(captured_at=now, payload={"items": [original]})
        row = ServiceImpactSnapshotItem.create(snapshot=snapshot, captured_at=now, explanation=detail, payload=original)
        migration.upgrade()
        migration.upgrade()
        assert ServiceImpactSnapshotItem.get_by_id(row.id).payload == original
        assert ServiceImpactSnapshot.get_by_id(snapshot.id).payload == {"items": [original]}
        assert compact_service_impact_history(apply=True)["rewritten_items"] == 1
        with pytest.raises(RuntimeError, match="pre-upgrade backup"):
            migration.downgrade()
    finally:
        migration.upgrade()

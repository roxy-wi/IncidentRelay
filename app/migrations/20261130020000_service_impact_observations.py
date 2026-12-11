"""Track repeated Service Impact observations without rewriting historical data."""

from app.db import init_database
from app.modules.db.models import ServiceImpactCaptureHead, ServiceImpactObservation, ServiceImpactSnapshotItem


def upgrade():
    init_database().create_tables([ServiceImpactCaptureHead, ServiceImpactObservation], safe=True)


def downgrade():
    db = init_database()
    packed = ServiceImpactSnapshotItem.payload.cast("text").startswith('{"_impact_columns":')
    if ServiceImpactObservation.select().exists() or ServiceImpactSnapshotItem.select().where(packed).exists():
        raise RuntimeError("Restore a pre-upgrade backup to roll back captured Service Impact history")
    db.drop_tables([ServiceImpactObservation, ServiceImpactCaptureHead], safe=True)

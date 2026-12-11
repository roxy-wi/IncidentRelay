"""Persist one-time SAML login receipts across workers."""

from app.db import init_database
from app.modules.db.models import SamlLoginReceipt


def upgrade():
    init_database().create_tables([SamlLoginReceipt], safe=True)


def downgrade():
    init_database().drop_tables([SamlLoginReceipt], safe=True)

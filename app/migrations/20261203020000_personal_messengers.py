"""Extend existing personal delivery rules, preferences and bot selections."""

from app.db import init_database
from app.migrations.introspection import column_exists
from app.modules.db.models import (
    OnCallShiftEmailNotification,
    SystemSettings,
    User,
    UserNotificationDelivery,
    UserNotificationRule,
)


def upgrade():
    db = init_database()
    columns = (
        (UserNotificationDelivery, "attempts", "INTEGER NOT NULL DEFAULT 0"),
        (
            OnCallShiftEmailNotification,
            "method",
            "VARCHAR(32) NOT NULL DEFAULT 'email'",
        ),
        (User, "max_user_id", "VARCHAR(255)"),
        (User, "shift_messengers", "TEXT"),
        (User, "shift_reminder_minutes", "INTEGER NOT NULL DEFAULT 0"),
        (UserNotificationRule, "priorities", "TEXT"),
        (SystemSettings, "personal_channels", "TEXT"),
        (SystemSettings, "personal_channel_keys", "TEXT"),
    )
    for model, name, sql_type in columns:
        table = model._meta.table_name
        if not column_exists(db, table, name):
            db.execute_sql(f'ALTER TABLE "{table}" ADD COLUMN "{name}" {sql_type}')


def downgrade():
    """Leave additive preferences intact for a subsequent upgrade."""

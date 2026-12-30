"""Extend existing personal delivery rules, preferences and bot selections."""

from peewee import SQL, Entity, NodeList

from app.db import init_database
from app.migrations.introspection import column_exists
from app.modules.db.models import (
    Migration,
    OnCallShiftEmailNotification,
    SystemSettings,
    User,
    UserNotificationDelivery,
    UserNotificationRule,
)


def upgrade():
    db = init_database()
    # On a direct upgrade from the MAX fork this ID was admin/bot-assigned.
    # Capture that provenance before the main release made it self-editable.
    if (not column_exists(db, "user", "max_user_verified")
            and Migration.select().where(Migration.name == "20261123010000_max_chatops").exists()
            and not Migration.select().where(Migration.name == "20261203020000_personal_messengers").exists()):
        db.execute_sql('ALTER TABLE "user" ADD COLUMN max_user_verified BOOLEAN')
        db.execute_sql('UPDATE "user" SET max_user_verified = TRUE WHERE max_user_id IS NOT NULL')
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
            db.execute(NodeList((
                SQL("ALTER TABLE"), Entity(table), SQL("ADD COLUMN"), Entity(name), SQL(sql_type),
            )))


def downgrade():
    """Leave additive preferences intact for a subsequent upgrade."""

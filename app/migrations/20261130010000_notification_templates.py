"""Store reusable templates and attach them to existing channels on demand."""

from app.db import init_database
from app.migrations.introspection import column_exists, is_mysql, is_postgres
from app.modules.db.models import NotificationChannel, NotificationTemplate


def upgrade():
    db = init_database()
    db.create_tables([NotificationTemplate], safe=True)
    table = NotificationChannel._meta.table_name
    if not column_exists(db, table, "template_id"):
        # MySQL ignores inline REFERENCES. Add the constraint in the same ALTER.
        foreign_key = ", ADD FOREIGN KEY (template_id)" if is_mysql(db) else ""
        db.execute_sql(
            f"ALTER TABLE {table} ADD COLUMN template_id INTEGER{foreign_key} "
            "REFERENCES notification_template(id) ON DELETE RESTRICT"
        )


def downgrade():
    db = init_database()
    if NotificationTemplate.select().exists():
        raise RuntimeError("Remove notification templates before downgrading")
    # On SQLite, rebuilding notificationchannel would cascade into its route and
    # delivery rows. Older releases can use the empty, additive schema directly.
    if not is_postgres(db):
        return
    table = NotificationChannel._meta.table_name
    if column_exists(db, table, "template_id"):
        db.execute_sql(f'ALTER TABLE "{table}" DROP COLUMN template_id')
    db.drop_tables([NotificationTemplate], safe=True)

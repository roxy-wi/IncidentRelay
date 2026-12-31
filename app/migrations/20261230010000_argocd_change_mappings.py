"""Add optional Argo CD routing without modifying existing source mappings."""

from app.db import init_database
from app.migrations.introspection import column_exists, ddl_transaction, is_mysql


def upgrade():
    """Leave all existing sources unconfigured for Argo CD."""
    db = init_database()
    with ddl_transaction(db):
        if not column_exists(db, "change_source", "argocd_mappings"):
            default = "('[]')" if is_mysql(db) else "'[]'"
            db.execute_sql(
                f"ALTER TABLE change_source ADD COLUMN argocd_mappings TEXT NOT NULL DEFAULT {default}"
            )


def downgrade():
    """Keep mappings for a later upgrade."""

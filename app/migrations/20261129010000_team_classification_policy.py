"""Add the team's AlertGroup classification policy without rebuilding team rows."""

from app.db import init_database
from app.migrations.introspection import column_exists
from app.modules.db.models import Team


def upgrade():
    """Existing teams keep optional classification."""
    db = init_database()
    if not column_exists(db, "team", "classification_policy"):
        db.execute_sql(
            "ALTER TABLE team ADD COLUMN classification_policy "
            "VARCHAR(32) NOT NULL DEFAULT 'optional'"
        )


def downgrade():
    """Preserve explicitly configured team policies on rollback."""
    db = init_database()
    if column_exists(db, "team", "classification_policy"):
        if Team.select(Team.id).where(Team.classification_policy != "optional").exists():
            raise RuntimeError("Set team classification policies to optional before downgrading")
        db.execute_sql("ALTER TABLE team DROP COLUMN classification_policy")

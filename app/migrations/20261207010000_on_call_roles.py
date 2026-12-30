"""Assign one team-owned duty to every rotation, including archived schedules."""

from peewee import Value

from app.db import init_database
from app.migrations.introspection import (
    column_exists,
    ddl_transaction,
    drop_index_if_exists,
    ensure_index,
    is_mysql,
    is_postgres,
    table_exists,
)
from app.modules.db.models import OnCallRole, Rotation, Team
from app.modules.on_call_roles import BUILTIN_ROLES, PRIMARY


def _sqlite_constraints(db):
    """Enforce the composite reference without rebuilding a referenced parent table."""
    for event, operation in (("insert", "INSERT"), ("update", "UPDATE OF team_id, on_call_role")):
        db.execute_sql(f"""
            CREATE TRIGGER IF NOT EXISTS rotation_role_{event} BEFORE {operation} ON rotation
            WHEN NOT EXISTS (SELECT 1 FROM on_call_role
                             WHERE team_id = NEW.team_id AND slug = NEW.on_call_role)
            BEGIN SELECT RAISE(ABORT, 'Unknown on-call role for team'); END
        """)
    for event, operation in (("delete", "DELETE"), ("move", "UPDATE OF team_id, slug")):
        changed = "AND (NEW.team_id != OLD.team_id OR NEW.slug != OLD.slug)" if event == "move" else ""
        db.execute_sql(f"""
            CREATE TRIGGER IF NOT EXISTS rotation_role_{event} BEFORE {operation} ON on_call_role
            WHEN EXISTS (SELECT 1 FROM rotation
                         WHERE team_id = OLD.team_id AND on_call_role = OLD.slug)
                 AND EXISTS (SELECT 1 FROM team WHERE id = OLD.team_id) {changed}
            BEGIN SELECT RAISE(ABORT, 'On-call role is in use'); END
        """)


def upgrade():
    """Seed each team's catalog and give older rotations the database default."""
    db = init_database()
    with ddl_transaction(db):
        db.create_tables([OnCallRole], safe=True)
        if is_postgres(db):
            db.execute_sql("LOCK TABLE team, rotation IN SHARE ROW EXCLUSIVE MODE")
        for slug, name in BUILTIN_ROLES.items():
            # WHERE disambiguates SQLite's INSERT ... SELECT ... ON CONFLICT grammar.
            rows = Team.select(Team.id, Value(slug), Value(name)).where(Team.id.is_null(False))
            (OnCallRole.insert_from(rows, [OnCallRole.team, OnCallRole.slug, OnCallRole.name])
             .on_conflict_ignore().execute())
        if not column_exists(db, "rotation", "on_call_role"):
            db.execute_sql("ALTER TABLE rotation ADD COLUMN on_call_role VARCHAR(64) NOT NULL DEFAULT 'primary'")
        ensure_index(db, "rotation", "rotation_team_role", "team_id", "on_call_role")
        if is_postgres(db):
            exists = db.execute_sql("""
                SELECT 1 FROM pg_constraint WHERE conrelid = 'rotation'::regclass
                AND conname = 'fk_rotation_team_role'
            """).fetchone()
            if not exists:
                db.execute_sql("""
                    ALTER TABLE rotation ADD CONSTRAINT fk_rotation_team_role
                    FOREIGN KEY (team_id, on_call_role) REFERENCES on_call_role(team_id, slug)
                """)
        elif is_mysql(db):
            if not any(fk.column == "on_call_role" for fk in db.get_foreign_keys("rotation")):
                db.execute_sql(
                    "ALTER TABLE rotation ADD CONSTRAINT fk_rotation_team_role "
                    "FOREIGN KEY (team_id, on_call_role) REFERENCES on_call_role(team_id, slug)"
                )
        else:
            _sqlite_constraints(db)


def downgrade():
    """Refuse to discard custom roles or non-primary assignments."""
    db = init_database()
    with db.atomic():
        if not table_exists(db, "on_call_role"):
            return
        if is_postgres(db):
            db.execute_sql("LOCK TABLE team, rotation, on_call_role IN ACCESS EXCLUSIVE MODE")
        if (OnCallRole.select().where(OnCallRole.slug.not_in(tuple(BUILTIN_ROLES))).exists()
                or Rotation.select().where(Rotation.on_call_role != PRIMARY).exists()):
            raise RuntimeError("Downgrade would discard on-call roles or non-primary assignments")
        if is_postgres(db):
            db.execute_sql("ALTER TABLE rotation DROP CONSTRAINT IF EXISTS fk_rotation_team_role")
        elif is_mysql(db):
            db.execute_sql("ALTER TABLE rotation DROP FOREIGN KEY fk_rotation_team_role")
        else:
            for event in ("insert", "update", "delete", "move"):
                db.execute_sql(f"DROP TRIGGER IF EXISTS rotation_role_{event}")
        drop_index_if_exists(db, "rotation", "rotation_team_role")
        db.execute_sql("ALTER TABLE rotation DROP COLUMN on_call_role")
        db.drop_tables([OnCallRole])

"""Schema-aware database introspection helpers for migrations.

Peewee's PostgreSQL introspection methods default to the ``public`` schema
when no schema is provided. IncidentRelay supports custom ``search_path``
configurations, so migrations must resolve the schema of the unqualified
relation exactly as PostgreSQL would before checking columns or indexes.
"""

from contextlib import nullcontext
from typing import Any, List, Optional

from peewee import Entity, Index, MySQLDatabase, Table


def _database(database):
    """Unwrap a DatabaseProxy while accepting a regular database object."""
    return getattr(database, "obj", database)


def is_postgres(database) -> bool:
    name = _database(database).__class__.__name__.lower()
    return "postgres" in name or "postgre" in name or "cockroach" in name


def resolve_table_schema(database, table_name: str) -> Optional[str]:
    """Return the schema PostgreSQL resolves for an unqualified table name."""
    db = _database(database)

    if not is_postgres(db):
        return None

    row = db.execute_sql(
        """
        SELECT namespace.nspname
        FROM pg_catalog.pg_class AS relation
        JOIN pg_catalog.pg_namespace AS namespace
          ON namespace.oid = relation.relnamespace
        WHERE relation.oid = pg_catalog.to_regclass(%s)
        """,
        (table_name,),
    ).fetchone()

    return row[0] if row and row[0] else None


def get_columns(database, table_name: str) -> List[Any]:
    """Return columns for the relation selected by the active search_path."""
    db = _database(database)
    schema = resolve_table_schema(db, table_name)

    if is_postgres(db):
        if schema is None:
            return []
        return db.get_columns(table_name, schema=schema)

    return db.get_columns(table_name)


def get_indexes(database, table_name: str) -> List[Any]:
    """Return indexes for the relation selected by the active search_path."""
    db = _database(database)
    schema = resolve_table_schema(db, table_name)

    if is_postgres(db):
        if schema is None:
            return []
        return db.get_indexes(table_name, schema=schema)

    return db.get_indexes(table_name)


def get_tables(database) -> List[str]:
    """Return table names visible through the active PostgreSQL search_path."""
    db = _database(database)

    if not is_postgres(db):
        return db.get_tables()

    rows = db.execute_sql(
        """
        SELECT DISTINCT table_name
        FROM information_schema.tables
        WHERE table_schema = ANY (pg_catalog.current_schemas(FALSE))
          AND table_type IN ('BASE TABLE', 'LOCAL TEMPORARY')
        ORDER BY table_name
        """
    ).fetchall()

    return [row[0] for row in rows]


def table_exists(database, table_name: str) -> bool:
    """Return whether an unqualified relation resolves on the active search_path."""
    db = _database(database)

    if is_postgres(db):
        row = db.execute_sql(
            "SELECT pg_catalog.to_regclass(%s) IS NOT NULL",
            (table_name,),
        ).fetchone()
        return bool(row and row[0])

    return table_name in db.get_tables()


def column_exists(database, table_name: str, column_name: str) -> bool:
    return any(column.name == column_name for column in get_columns(database, table_name))


def index_exists(database, table_name: str, index_name: str) -> bool:
    return any(index.name == index_name for index in get_indexes(database, table_name))


def is_mysql(database) -> bool:
    """Return whether the connection uses MySQL DDL."""
    return isinstance(_database(database), MySQLDatabase)


def ensure_index(database, table, name, *columns, unique=False):
    """Create a named index once, including on MySQL without IF NOT EXISTS."""
    db = _database(database)
    if is_mysql(db) and index_exists(db, table, name):
        return
    db.execute(Index(name, Table(table), [Entity(c) for c in columns],
                     unique=unique, safe=not is_mysql(db)))


def drop_index_if_exists(database, table, name):
    """Drop a legacy index using the backend's required table qualification."""
    db = _database(database)
    if is_mysql(db):
        if index_exists(db, table, name):
            db.execute_sql(f"DROP INDEX `{name}` ON `{table}`")
    else:
        db.execute_sql(f'DROP INDEX IF EXISTS "{name}"')


def ensure_mysql_unique_index(database, table, name, expressions):
    """Index static migration expressions instead of a partial unique index."""
    if not index_exists(database, table, name):
        database.execute_sql(f"CREATE UNIQUE INDEX `{name}` ON `{table}` ({expressions})")


def ddl_transaction(db):
    """Reuse the migration transaction on MySQL, where DDL releases savepoints."""
    if is_mysql(db) and db.in_transaction():
        return nullcontext()
    return db.atomic()

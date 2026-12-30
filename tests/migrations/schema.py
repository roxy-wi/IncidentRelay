"""Isolate destructive migration tests, including nontransactional MySQL DDL."""

from contextlib import contextmanager
from uuid import uuid4

from peewee import MySQLDatabase


@contextmanager
def migration_schema(db, models):
    """Use a transaction or an empty, disposable copy of the relevant schema."""
    if not isinstance(db, MySQLDatabase):
        with db.atomic() as transaction:
            yield
            transaction.rollback()
        return

    # Clone definitions, including indexes, checks and foreign keys, without data.
    tables = {model._meta.table_name for model in models}
    pending = list(tables)
    while pending:
        for key in db.get_foreign_keys(pending.pop()):
            if key.dest_table not in tables:
                tables.add(key.dest_table)
                pending.append(key.dest_table)

    definitions = [
        db.execute_sql(f"SHOW CREATE TABLE `{table}`").fetchone()[1] for table in sorted(tables)
    ]
    original = db.database
    name = "ir_test_" + uuid4().hex
    db.execute_sql(f"CREATE DATABASE `{name}` CHARACTER SET utf8mb4")
    try:
        db.execute_sql(f"USE `{name}`")
        db.database = name
        # The schema contains circular FKs. Enable checks before inserting any rows.
        db.execute_sql("SET FOREIGN_KEY_CHECKS = 0")
        try:
            for ddl in definitions:
                db.execute_sql(ddl)
        finally:
            db.execute_sql("SET FOREIGN_KEY_CHECKS = 1")
        yield
    finally:
        db.database = original
        db.execute_sql("USE `" + original.replace("`", "``") + "`")
        db.execute_sql(f"DROP DATABASE `{name}`")

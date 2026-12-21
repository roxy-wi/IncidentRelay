#!/usr/bin/env python3
"""Copy an IncidentRelay SQLite database to a new, empty PostgreSQL database."""

import argparse
import io
import os
import sqlite3
import sys
from contextlib import closing, redirect_stdout
from getpass import getpass
from pathlib import Path

import peewee
import psycopg2
from psycopg2 import errorcodes, sql

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def copy_value(value):
    """Encode a SQLite value for PostgreSQL COPY in text format."""
    if value is None:
        return r"\N"
    if isinstance(value, bytes):
        raise ValueError("Unexpected binary value in an IncidentRelay column.")
    text = str(value).replace("\\", "\\\\")
    return text.replace("\t", "\\t").replace("\n", "\\n").replace("\r", "\\r")


def copy_table(source, cursor, table, target_columns):
    """Stream rows using explicit column names and advance the serial ID."""
    name = sql.Identifier(table).as_string(cursor)
    rows = source.execute(f"SELECT * FROM {name}")
    columns = [field[0] for field in rows.description]
    if set(columns) != set(target_columns):
        difference = ", ".join(sorted(set(columns) ^ set(target_columns)))
        raise ValueError(f"Columns differ for {table} ({difference}). Check the source schema.")

    fields = sql.SQL(", ").join(map(sql.Identifier, columns))
    command = sql.SQL("COPY {} ({}) FROM STDIN").format(sql.Identifier(table), fields)
    while batch := rows.fetchmany(256):
        data = io.StringIO()
        for row in batch:
            data.write("\t".join(map(copy_value, row)) + "\n")
        data.seek(0)
        cursor.copy_expert(command, data)

    if "id" not in columns:
        return

    # PostgreSQL must not even plan MAX(id) for UUID keys such as incident_draft.id.
    cursor.execute("SELECT pg_get_serial_sequence(%s, 'id')", (name,))
    sequence = cursor.fetchone()[0]
    if sequence is not None:
        cursor.execute(
            f"SELECT setval(%s, GREATEST(MAX(id), 1), COALESCE(MAX(id) >= 1, false)) FROM {name}",
            (sequence,),
        )


def transfer(source, db):
    """Create the target schema and copy its data in one transaction."""
    from app.modules.db.migrations import MigrationError, get_migration_files, migrate

    source.execute("BEGIN")
    tables = {name for name, in source.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT GLOB 'sqlite_*'"
    )}
    if "migration" not in tables:
        raise ValueError("The SQLite file has no IncidentRelay migration history.")
    applied = {name for name, in source.execute("SELECT name FROM migration")}
    if applied != {Path(filename).stem for filename in get_migration_files()}:
        raise ValueError("Use the same IncidentRelay release and run its migrations on SQLite first.")

    with db.atomic(), db.connection().cursor() as cursor:
        # Keep unqualified application migrations inside the destination schema.
        cursor.execute("SELECT set_config('search_path', quote_ident(current_schema()), true)")
        cursor.execute("SELECT pg_advisory_xact_lock(hashtext('incidentrelay.sqlite_import'))")
        cursor.execute("""
            SELECT 1
            FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname <> 'information_schema' AND n.nspname !~ '^pg_'
              AND NOT (c.relkind = 'v' AND c.oid IN (
                  SELECT d.objid
                  FROM pg_depend d JOIN pg_extension e ON e.oid = d.refobjid
                  WHERE e.extname = 'pg_stat_statements' AND d.deptype = 'e'
                    AND d.classid = 'pg_catalog.pg_class'::regclass
                    AND d.refclassid = 'pg_catalog.pg_extension'::regclass
              ))
            LIMIT 1
        """)
        if cursor.fetchone():
            raise ValueError("The PostgreSQL database is not empty. Select a new, empty database.")

        with open(os.devnull, "w") as quiet, redirect_stdout(quiet):
            try:
                migrate()
            except MigrationError as exc:
                raise ValueError(f"Could not create the PostgreSQL schema: {exc}") from exc
        cursor.execute("""
            SELECT table_name, column_name
            FROM information_schema.columns
            JOIN information_schema.tables USING (table_catalog, table_schema, table_name)
            WHERE table_schema = current_schema() AND table_type = 'BASE TABLE'
            ORDER BY table_name, ordinal_position
        """)
        target = {}
        for table, column in cursor:
            target.setdefault(table, []).append(column)
        if tables != target.keys():
            difference = ", ".join(sorted(tables ^ target.keys()))
            raise ValueError(f"Tables differ between SQLite and PostgreSQL ({difference}).")

        # Replace only the seed rows created above. Rebuild foreign keys after
        # loading so circular references work and PostgreSQL validates all rows.
        cursor.execute("""
            SELECT conrelid::regclass::text, conname, pg_get_constraintdef(oid)
            FROM pg_constraint WHERE contype = 'f' AND connamespace = current_schema()::regnamespace
        """)
        foreign_keys = cursor.fetchall()
        for relation, constraint, _ in foreign_keys:
            cursor.execute(sql.SQL("ALTER TABLE {} DROP CONSTRAINT {}").format(
                sql.SQL(relation), sql.Identifier(constraint),
            ))
        cursor.execute(sql.SQL("TRUNCATE {}").format(sql.SQL(", ").join(map(sql.Identifier, target))))
        try:
            for table, columns in target.items():
                copy_table(source, cursor, table, columns)
            for table, constraint, definition in foreign_keys:
                cursor.execute(sql.SQL("ALTER TABLE {} ADD CONSTRAINT {} {}").format(
                    sql.SQL(table), sql.Identifier(constraint), sql.SQL(definition),
                ))
        except psycopg2.Error as exc:
            # PostgreSQL's DETAIL and COPY context can contain complete secret values.
            reason = errorcodes.lookup(exc.pgcode) if exc.pgcode else "connection error"
            where = exc.diag.constraint_name or exc.diag.table_name or table
            raise ValueError(f"PostgreSQL rejected the import at {where} ({reason}).") from exc


def main():
    """Run the offline migration with optional PostgreSQL connection overrides."""
    prompt_for_password = object()
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Stop IncidentRelay, the scheduler and workers before copying.\n"
            "Omitted options use the IncidentRelay settings. With a SQLite config,\n"
            "pass --pg-database to select the destination.\n\n"
            "Example (prompts for the password):\n"
            "  python tools/migrate_sqlite_to_postgres.py /var/lib/incidentrelay/incidentrelay.db "
            "--pg-database incidentrelay --pg-host db.example.org --pg-user incidentrelay --pg-password"
        ),
    )
    parser.add_argument("sqlite_file", type=Path, help="path to the existing IncidentRelay SQLite database")
    parser.add_argument("--pg-database", metavar="NAME", help="name of the empty PostgreSQL destination database")
    parser.add_argument("--pg-host", metavar="HOST", help="PostgreSQL host or Unix socket directory")
    parser.add_argument("--pg-port", type=int, metavar="PORT", help="PostgreSQL port")
    parser.add_argument("--pg-user", metavar="USER", help="PostgreSQL user")
    parser.add_argument("--pg-password", nargs="?", metavar="PASSWORD", const=prompt_for_password,
                        help="PostgreSQL password; omit the value to enter it privately at the prompt")
    args = parser.parse_args()
    if args.pg_port is not None and not 1 <= args.pg_port <= 65535:
        parser.error("--pg-port must be between 1 and 65535")
    if args.pg_database is not None and not args.pg_database.strip():
        parser.error("--pg-database requires a database name")

    try:
        if args.pg_password is prompt_for_password:
            try:
                args.pg_password = getpass("PostgreSQL password: ")
            except EOFError:
                parser.exit(1, "Could not read the PostgreSQL password.\n")

        # Config is loaded at import time. Use its normal overrides so the copy
        # and every application migration open the same destination database.
        overrides = {"name": args.pg_database, "host": args.pg_host, "port": args.pg_port,
                     "user": args.pg_user, "password": args.pg_password}
        if args.pg_database is not None:
            overrides["type"] = "postgresql"
        for key, value in overrides.items():
            if value is not None:
                variable = "INCIDENTRELAY__DATABASE__" + key.upper()
                os.environ.pop(variable + "__FILE", None)
                os.environ[variable] = str(value)

        from app.db import init_database
        from app.settings import Config

        if Config.DB_TYPE != "postgresql":
            raise ValueError("Pass --pg-database NAME or set [database] type = postgresql in the configuration.")
        uri = args.sqlite_file.resolve(strict=True).as_uri() + "?mode=ro"
        db = init_database()
        with closing(sqlite3.connect(uri, uri=True)) as source, db.connection_context():
            transfer(source, db)
    except (OSError, sqlite3.Error, ValueError, RuntimeError, peewee.DatabaseError) as exc:
        parser.exit(1, f"Migration failed: {exc}\n")
    except psycopg2.Error as exc:
        parser.exit(1, f"PostgreSQL migration failed ({exc.pgcode or 'connection error'}).\n")
    print("Migration complete.")


if __name__ == "__main__":
    main()

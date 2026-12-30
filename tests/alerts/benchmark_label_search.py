"""Run manually with pytest -s to compare inbox query costs on synthetic data."""

from statistics import median
from time import perf_counter

from peewee import MySQLDatabase, SqliteDatabase

from app.modules.db.models import Alert, AlertGroup
from tests.alerts.test_alert_search import add_alert, make_group, search
from tests.factories import create_group, create_service, create_team


def _print_plan(db, execute, statements, markers):
    """Explain one representative statement using the current database dialect."""
    sql, params = next(
        (sql, params) for sql, params in statements
        if any(marker in sql.lower() for marker in markers)
    )
    if isinstance(db, SqliteDatabase):
        prefix = "EXPLAIN QUERY PLAN "
    elif isinstance(db, MySQLDatabase):
        prefix = "EXPLAIN FORMAT=TREE "
    else:
        prefix = "EXPLAIN "
    print("\n".join(row[-1] for row in execute(prefix + sql, params)))


def test_search_cost(client, db, admin_headers, monkeypatch):
    """Measure full HTTP responses and explain the search and suggestion queries."""
    team = create_team(create_group())
    services = [create_service(team) for _ in range(4)]
    with db.atomic():
        for i in range(400):
            group = make_group(team, service=services[i % 4])
            for j in range(50 if i < 8 else 3):
                add_alert(group, labels={"env": "prod" if i % 3 else "dev", "region": "eu" if j else "us"})
    # The fresh fixture has no representative planner statistics yet.
    execute = db.execute_sql
    analyze = "ANALYZE TABLE " if isinstance(db, MySQLDatabase) else "ANALYZE "
    for model in (AlertGroup, Alert):
        execute(analyze + model._meta.table_name)

    statements = []

    def record(sql, params=None, *args, **kwargs):
        statements.append((sql, params))
        return execute(sql, params, *args, **kwargs)

    monkeypatch.setattr(db, "execute_sql", record)
    version = "sqlite_version()" if isinstance(db, SqliteDatabase) else "version()"
    print(type(db).__name__, execute("SELECT " + version).fetchone()[0])
    labels = {"search_mode": "labels"}
    for term, options in [
        ("env=prod", {}),
        ("env=prod", labels),
        ("env=prod AND region=eu", labels),
        ("env=prod OR region=ap", labels),
        ("env=prod AND (region=eu OR region=us)", labels),
        (" OR ".join(["env=missing"] * 20), labels),
    ]:
        samples = []
        for _ in range(21):
            statements.clear()
            start = perf_counter()
            data = search(client, admin_headers, term, service_id=services[0].id, **options)
            samples.append(round((perf_counter() - start) * 1000, 2))
        total = data["pagination"]["total_items"]
        assert total == (0 if "missing" in term else 66)
        print(options.get("search_mode", "legacy"), term, total, len(statements),
              samples[0], round(median(samples[1:]), 2), sorted(samples[1:])[-2])
        _print_plan(db, execute, statements, ("json_extract", "->>"))

    for options, expected in [
        ({}, ["env", "region"]),
        ({"key": "env", "prefix": "p"}, ["prod"]),
        ({"key": "env", "prefix": "missing"}, []),
    ]:
        samples = []
        for _ in range(21):
            statements.clear()
            start = perf_counter()
            response = client.get(
                "/api/alert-groups/label-suggestions", headers=admin_headers,
                query_string={"service_id": services[0].id, **options},
            )
            samples.append(round((perf_counter() - start) * 1000, 2))
            assert response.status_code == 200 and response.json == {"items": expected}
        print("suggestions", options, len(statements), samples[0],
              round(median(samples[1:]), 2), sorted(samples[1:])[-2])
        _print_plan(db, execute, statements, ("labels",))

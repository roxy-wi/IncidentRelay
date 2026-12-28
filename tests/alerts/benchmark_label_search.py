"""Run manually with pytest -s to compare inbox query costs on synthetic data."""

import sqlite3
from statistics import median
from time import perf_counter

from tests.alerts.test_alert_search import add_alert, make_group, search
from tests.factories import create_group, create_service, create_team


def test_search_cost(client, db, admin_headers, monkeypatch):
    team = create_team(create_group())
    services = [create_service(team) for _ in range(4)]
    with db.atomic():
        for i in range(400):
            group = make_group(team, service=services[i % 4])
            for j in range(50 if i < 8 else 3):
                add_alert(group, labels={"env": "prod" if i % 3 else "dev", "region": "eu" if j else "us"})
    execute = db.execute_sql
    statements = []

    def record(sql, params=None, *args, **kwargs):
        statements.append((sql, params))
        return execute(sql, params, *args, **kwargs)

    monkeypatch.setattr(db, "execute_sql", record)
    print(sqlite3.sqlite_version)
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
        for sql, params in statements:
            if "json_extract" in sql:
                print([row[-1] for row in execute("EXPLAIN QUERY PLAN " + sql, params)])
                break

"""Manual PostgreSQL benchmark. Run with pytest -s on an empty test database."""

from statistics import median
from time import perf_counter

import pytest
from peewee import PostgresqlDatabase

from app.modules.db.models import Alert, AlertGroup
from tests.alerts.test_alert_search import add_alert, make_group, search
from tests.factories import create_group, create_service, create_team


def _clone(db, model, template, source, overrides):
    """Reuse the actual model defaults for columns outside the workload."""
    columns = [f.column_name for f in model._meta.sorted_fields if not f.primary_key]
    names = ", ".join(f'"{c}"' for c in columns)
    values = ", ".join(overrides.get(c, f't."{c}"') for c in columns)
    table = model._meta.table_name
    db.execute_sql(
        f'INSERT INTO "{table}" ({names}) SELECT {values} FROM "{table}" t '
        f"CROSS JOIN {source} WHERE t.id = %s",
        (template.id,),
    )


def _populate(db):
    """Distribute 100k groups over ten teams with four services each."""
    teams = [create_team(create_group()) for _ in range(10)]
    services = [create_service(team) for team in teams for _ in range(4)]
    group = make_group(teams[0], service=services[0], alert_count=10)
    child = add_alert(group)
    service_ids = [s.id for s in services]
    team_ids = [s.team_id for s in services]
    stamp = "LOCALTIMESTAMP - n * interval '1 minute'"
    _clone(
        db,
        AlertGroup,
        group,
        "generate_series(1, 100000) AS series(n)",
        {
            "group_key": "'history-' || n",
            "group_key_hash": "md5(n::text)",
            "team_id": f"(ARRAY{team_ids})[1 + mod(n, 40)]",
            "service_id": f"(ARRAY{service_ids})[1 + mod(n, 40)]",
            "last_seen_at": stamp,
            "first_seen_at": stamp,
            "status": "CASE WHEN n <= 2000 THEN 'firing' ELSE 'resolved' END",
            "resolved_at": f"CASE WHEN n > 2000 THEN {stamp} END",
        },
    )
    _clone(
        db,
        Alert,
        child,
        "alert_group g CROSS JOIN generate_series(1, 10) AS series(j)",
        {
            "group_id": "g.id",
            "group_key": "g.group_key",
            "status": "g.status",
            "service_id": "g.service_id",
            "team_id": "g.team_id",
            "resolved_at": "g.resolved_at",
            "first_seen_at": "g.first_seen_at",
            "last_seen_at": "g.last_seen_at - j * interval '1 second'",
            "dedup_key": "g.group_key || '-' || j",
            "labels": """json_build_object(
                   'env', CASE WHEN mod(g.id, 3) = 0 THEN 'dev' ELSE 'prod' END,
                   'region', CASE WHEN j = 1 THEN 'us' ELSE 'eu' END,
                   'host', 'node-' || mod(g.id, 1000), 'instance', j::text)::text""",
        },
    )
    Alert.delete().where(Alert.group == group).execute()
    group.delete_instance()
    db.execute_sql("ANALYZE alert_group")
    db.execute_sql("ANALYZE alert")
    return teams[0], services[0]


def test_label_history(client, db, admin_headers, monkeypatch):
    """Measure HTTP latency including authentication, pagination and counts."""
    if not isinstance(db, PostgresqlDatabase):
        pytest.skip("Requires PostgreSQL")
    team, service = _populate(db)
    assert AlertGroup.select().count() == 100_000
    assert Alert.select().count() == 1_000_000
    print("scope term result queries first_ms median_ms p95_ms", flush=True)
    statements = []
    execute = db.execute_sql

    def record(sql, params=None, *args, **kwargs):
        statements.append((sql, params))
        return execute(sql, params, *args, **kwargs)

    monkeypatch.setattr(db, "execute_sql", record)
    for scope in ({"service_id": service.id}, {"team_id": team.id}, {}):
        for term in (None, "env", "env=prod", "env=prod AND region=eu", "env=missing"):
            samples = []
            for _ in range(21):
                statements.clear()
                start = perf_counter()
                if term in (None, "env"):
                    response = client.get(
                        "/api/alert-groups/label-suggestions",
                        headers=admin_headers,
                        query_string={
                            **scope,
                            **({"key": term, "prefix": "p"} if term else {}),
                        },
                    )
                    assert response.status_code == 200
                    result = response.json["items"]
                    assert result == (
                        ["prod"] if term else ["env", "host", "instance", "region"]
                    )
                else:
                    data = search(
                        client, admin_headers, term, search_mode="labels", **scope
                    )
                    result = data["pagination"]["total_items"]
                    size = 2500 if "service_id" in scope else 10000 if scope else 100000
                    if term == "env=missing":
                        assert result == 0
                    else:
                        assert abs(result - size * 2 / 3) <= 1
                samples.append(round((perf_counter() - start) * 1000, 1))
            print(
                scope,
                term,
                result,
                len(statements),
                samples[0],
                median(samples[1:]),
                sorted(samples[1:])[-2],
                flush=True,
            )
            if term in (None, "env=missing"):
                marker = "labels" if term is None else "->>"
                sql, params = next((q, p) for q, p in statements if marker in q.lower())
                for row in execute("EXPLAIN (ANALYZE, BUFFERS) " + sql, params):
                    print(row[0][:190])

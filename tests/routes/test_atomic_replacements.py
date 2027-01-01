"""Atomicity of route channels and rotation layer time windows."""

from concurrent.futures import ThreadPoolExecutor, TimeoutError
from datetime import datetime
from functools import partial
from threading import Event
from types import SimpleNamespace

import pytest

from app.modules.db import audit_repo, rotations_repo, routes_repo
from app.modules.db.models import AlertRoute, AlertRouteChannel, AuditLog, RotationLayerRestriction
from tests.factories import create_channel, create_group, create_rotation, create_route, create_team, create_user


@pytest.fixture(params=["channels", "restrictions"])
def target(request, db):
    team = create_team(create_group())
    if request.param == "channels":
        route = create_route(team)
        values = [create_channel(team.group, team).id for _ in range(6)]
        return SimpleNamespace(
            model=AlertRouteChannel,
            replace=partial(routes_repo.replace_route_channels, route.id),
            read=lambda: sorted(row.channel_id for row in routes_repo.list_route_channels(route.id)),
            url=f"/api/routes/{route.id}/channels",
            field="channel_ids",
            action="route.channels.replace",
            old=values[:2], first=values[2:4], second=values[4:],
        )

    rotation = create_rotation(team, users=[create_user(group=team.group)], start_at=datetime(2026, 1, 1, 9))
    layer = rotations_repo.get_or_create_default_layer(rotation.id)
    windows = [{"weekday": day, "start_time": "09:00", "end_time": "18:00"} for day in range(6)]

    def read_windows():
        return [
            dict(weekday=row.weekday, start_time=row.start_time, end_time=row.end_time)
            for row in sorted(rotations_repo.list_rotation_layer_restrictions(layer.id), key=lambda row: row.weekday)
        ]

    return SimpleNamespace(
        model=RotationLayerRestriction,
        replace=partial(rotations_repo.replace_rotation_layer_restrictions, layer.id),
        read=read_windows,
        url=f"/api/rotations/layers/{layer.id}/restrictions",
        field="restrictions",
        action="rotation.layer.restrictions.replace",
        old=windows[:2], first=windows[2:4], second=windows[4:],
        query={"team_id": team.id, "rotation_id": rotation.id, "at": "2026-03-27T20:00:00Z"},
    )


def fail_insert(monkeypatch, model, number):
    original = model.create
    count = 0

    def insert(**kwargs):
        nonlocal count
        count += 1
        if count == number:
            raise RuntimeError("injected insert failure")
        return original(**kwargs)

    monkeypatch.setattr(model, "create", staticmethod(insert))


@pytest.mark.parametrize("number", [1, 2])
def test_repository_restores_all_rows_after_insert_failure(target, monkeypatch, number):
    target.replace(target.old)
    fail_insert(monkeypatch, target.model, number)
    with pytest.raises(RuntimeError, match="injected insert failure"):
        target.replace(target.first)
    assert target.read() == target.old


def test_replace_and_explicit_clear(client, admin_headers, target):
    target.replace(target.old)
    logs = AuditLog.select().where(AuditLog.action == target.action)
    before = logs.count()
    for index, values in enumerate([target.first, []], start=1):
        response = client.put(target.url, headers=admin_headers, json={target.field: values})
        assert response.status_code == 200, response.json
        assert target.read() == values
        assert logs.count() == before + index
    if target.field == "restrictions":
        assert client.get("/api/on-call/current", headers=admin_headers, query_string=target.query).json["users"]


@pytest.mark.parametrize("failure", ["insert", "audit"])
def test_failed_request_preserves_schedule_and_audit(client, admin_headers, target, monkeypatch, failure):
    target.replace(target.old)
    original = audit_repo.create_audit_log
    logs = AuditLog.select().where(AuditLog.action == target.action)
    before = logs.count()

    recorded = []

    def fail_audit(**kwargs):
        recorded.append(original(**kwargs).action)
        raise RuntimeError("injected audit failure")

    if failure == "audit":
        monkeypatch.setattr(audit_repo, "create_audit_log", fail_audit)
    else:
        fail_insert(monkeypatch, target.model, 2)
    response = client.put(target.url, headers=admin_headers, json={target.field: target.first})
    assert response.status_code == 500
    assert recorded == ([target.action] if failure == "audit" else [])
    assert target.read() == target.old
    assert logs.count() == before
    if target.field == "restrictions":
        assert client.get("/api/on-call/current", headers=admin_headers, query_string=target.query).json["users"] == []


@pytest.mark.parametrize("initially_empty", [True, False])
def test_readers_see_previous_set_and_writers_serialize(db, target, monkeypatch, initially_empty):
    previous = [] if initially_empty else target.old
    target.replace(previous)
    original = target.model.create
    paused, resume, started = Event(), Event(), Event()

    def insert(**kwargs):
        row = original(**kwargs)
        if not paused.is_set():
            paused.set()
            assert resume.wait(10)
        return row

    def replace(values):
        with db.connection_context():
            if values is target.second:
                started.set()
            target.replace(values)

    monkeypatch.setattr(target.model, "create", staticmethod(insert))
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(replace, target.first)
        try:
            assert paused.wait(10)
            assert target.read() == previous
            second = pool.submit(replace, target.second)
            assert started.wait(10)
            with pytest.raises(TimeoutError):
                second.result(timeout=0.25)
        finally:
            resume.set()
        first.result(timeout=10)
        second.result(timeout=10)
    assert target.read() == target.second


@pytest.mark.parametrize("operation", ["create", "restore", "update"])
def test_failed_channels_roll_back_route_and_token(client, admin_headers, db, monkeypatch, operation):
    team = create_team(create_group())
    channels = [create_channel(team.group, team).id for _ in range(3)]
    payload = {"name": "new-route", "team_id": team.id, "source": "alertmanager", "channel_ids": channels[1:]}
    url = "/api/routes"
    if operation != "create":
        route = create_route(team)
        if operation == "restore":
            payload["name"] = route.name
            AlertRoute.update(deleted=True, enabled=False).where(AlertRoute.id == route.id).execute()
        else:
            url += f"/{route.id}"
            routes_repo.replace_route_channels(route.id, channels[:1])

    def snapshot():
        return list(AlertRoute.select().where(AlertRoute.team == team.id).dicts())

    before = snapshot()
    fail_insert(monkeypatch, AlertRouteChannel, 2)
    send = client.put if operation == "update" else client.post
    response = send(url, headers=admin_headers, json=payload)
    assert response.status_code == 500, response.json
    assert snapshot() == before
    assert not AuditLog.select().where(AuditLog.team == team.id, AuditLog.action == f"route.{operation}").exists()
    if operation == "update":
        assert [row.channel_id for row in routes_repo.list_route_channels(route.id)] == channels[:1]

"""End-to-end synchronization contracts, failure isolation and access boundaries."""

import copy
import json
import socket
import sqlite3
import ssl
import threading
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlsplit

import pytest
import urllib3
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from app.login import create_access_token
from app.modules.common import utc_now
from app.modules.crypto import decrypt_json, encrypt_json
from app.modules.db.models import (
    DirectorySyncBinding as Binding, DirectorySyncCurrent as Current,
    DirectorySyncShift as Shift, DirectorySyncSource as Source,
    OnCallRole, Rotation, SsoIdentity, SsoProvider, Team, TeamUser, User, UserGroup,
)
from app.services.sync.directory import client as client_module, service
from app.services.sync.directory.client import ApiClient
from app.services.sync.directory.config import SyncApiError, SyncBusy, SyncConfig, SyncError, org_service_preset
from app.services.sync.directory.fetch import fetch_snapshot, iso, window
from app.services.sync.directory.runtime import imported_candidates
from app.services.calendar_service import build_team_calendar
from app.services.oncall import get_current_oncall_user
from app.services.orchestration import webhooks
from tests.factories import create_group, create_team, create_user

URL = "/api/admin/directory-sync"


@pytest.fixture
def source(admin_user):
    return Source.create(name="OnCall", group=create_group(), created_by=admin_user,
                         config=org_service_preset(), headers_encrypted=encrypt_json({"Authorization": "PAT secret-test"}))


@pytest.fixture
def snapshot():
    now = utc_now()
    return {**window(SyncConfig.model_validate(org_service_preset())),
            "users": [{"id": "u1", "username": "first", "name": "First", "email": "first@example.com", "inactive": False},
                      {"id": "u2", "username": "second", "name": "Second", "email": "second@example.com", "inactive": False}],
            "teams": [{"id": "t1", "name": "Platform", "description": "External team", "enabled": True,
                       "members": ["u1"], "responsible": "u1",
                       "schedules": [{"id": "s1", "name": "Slot 1", "timezone": "Europe/Moscow"},
                                     {"id": "s2", "name": "Slot 2", "timezone": "Europe/Moscow"}],
                       "shifts": [{"id": "shift1", "schedule_id": "s1", "user_id": "u1", "start": iso(now - timedelta(hours=2)),
                                   "end": iso(now + timedelta(hours=2)), "unavailable": False,
                                   "replacements": [{"id": "rep1", "user_id": "u2", "start": iso(now - timedelta(hours=1)),
                                                     "end": iso(now + timedelta(hours=1)), "precedence": 2, "inactive": False}]}]}]}


@pytest.fixture
def fetched(monkeypatch, snapshot):
    monkeypatch.setattr(service, "fetch_snapshot", lambda _client: copy.deepcopy(snapshot))
    return snapshot


@pytest.fixture
def rollback_resets_cursors(db, monkeypatch):
    """Emulate SQLite drivers that invalidate unfinished reads on rollback."""
    execute_sql = db.execute_sql
    rollback = db.rollback
    generation = 0

    class RollbackSensitiveCursor:
        def __init__(self, cursor):
            self.cursor = cursor
            self.generation = generation

        def __getattr__(self, name):
            return getattr(self.cursor, name)

        def fetchone(self):
            if self.generation != generation:
                raise sqlite3.InterfaceError(
                    "Cursor needed to be reset because of commit/rollback "
                    "and can no longer be fetched from."
                )
            return self.cursor.fetchone()

    def execute(*args, **kwargs):
        cursor = execute_sql(*args, **kwargs)
        return RollbackSensitiveCursor(cursor) if cursor.description else cursor

    def reset(*args, **kwargs):
        nonlocal generation
        result = rollback(*args, **kwargs)
        generation += 1
        return result

    monkeypatch.setattr(db, "execute_sql", execute)
    monkeypatch.setattr(db, "rollback", reset)


def binding(source, kind, key):
    return Binding.get(Binding.source == source.id, Binding.kind == kind, Binding.external_id == key)


def test_preview_apply_is_atomic_idempotent_and_keeps_password_empty(source, fetched):
    before = User.select().count()
    preview = service.run(source.id, mode="preview")
    assert User.select().count() == before
    assert not Team.select().exists()
    assert not Shift.select().exists()
    assert any(c["kind"] == "rotation" for c in preview["changes"])
    service.run(source.id, mode="apply", preview_token=preview["preview_token"])
    assert Rotation.select().count() == 2
    assert User.get(User.email == "first@example.com").password_hash is None
    # A replacement outside the roster has a user, but is not silently made a team member.
    second = User.get(User.email == "second@example.com")
    assert not TeamUser.select().where(TeamUser.user == second.id).exists()
    assert service.run(source.id)["changes"] == []


def test_changed_preview_and_expired_preview_are_rejected(source, fetched):
    preview = service.run(source.id, mode="preview")
    create_user(email="first@example.com", username="different")
    with pytest.raises(SyncError, match="Local data changed"):
        service.run(source.id, mode="apply", preview_token=preview["preview_token"])
    assert not Team.select().exists()
    Source.update(preview_until=utc_now() - timedelta(seconds=1)).where(Source.id == source.id).execute()
    with pytest.raises(SyncError, match="expired"):
        service.run(source.id, mode="apply", preview_token=preview["preview_token"])


def test_failed_fetch_never_removes_data(source, fetched, monkeypatch):
    source.config["delete_missing"] = True
    source.save()
    service.run(source.id)
    def failure(_client):
        raise SyncError("shifts: API returned HTTP 504")
    monkeypatch.setattr(service, "fetch_snapshot", failure)
    with pytest.raises(SyncError):
        service.run(source.id)
    assert Shift.select().count() == 1
    assert not Team.get_by_id(binding(source, "team", "t1").local_id).deleted
    assert Source.get_by_id(source.id).last_error


def test_delete_is_window_bounded_and_accounts_survive(source, fetched):
    source.config["delete_missing"] = True
    source.save()
    service.run(source.id)
    shift = Shift.get()
    Shift.create(source=source, rotation=shift.rotation, external_id="history", user=shift.user,
                 starts_at=utc_now() - timedelta(days=800), ends_at=utc_now() - timedelta(days=799))
    fetched["teams"][0]["shifts"] = []
    service.run(source.id)
    assert [row.external_id for row in Shift.select()] == ["history"]
    fetched["teams"] = []
    fetched["users"] = []
    service.run(source.id)
    assert Team.get().deleted
    assert all(row.deleted for row in Rotation.select())
    assert not User.get(User.email == "first@example.com").deleted
    assert not UserGroup.get(UserGroup.user == binding(source, "user", "u1").local_id).active


def test_keep_missing_preserves_local_data(source, fetched):
    service.run(source.id)
    fetched["teams"] = []
    fetched["users"] = []
    service.run(source.id)
    assert not Team.get().deleted
    assert Shift.select().count() == 1


def test_existing_team_skip_then_explicit_adoption(source, fetched):
    existing = create_team(group=source.group, name="Platform")
    service.run(source.id)
    assert not Rotation.select().exists()
    source.config["overwrite_existing"] = True
    source.save()
    service.run(source.id)
    assert Rotation.select().count() == 2
    assert binding(source, "team", "t1").local_id == existing.id


def test_foreign_team_mapping_is_rejected_and_rolls_back_users(source, fetched):
    foreign = create_team(group=create_group())
    source.config["team_matches"] = {"t1": foreign.id}
    source.save()
    with pytest.raises(SyncError, match="destination group"):
        service.run(source.id)
    assert not User.select().where(User.email == "first@example.com").exists()


def test_duplicate_email_rejected_and_shared_profile_untouched(source, fetched):
    shared = create_user(email="FIRST@EXAMPLE.COM", group=create_group())
    shared.display_name = "Local profile"
    shared.save()
    service.run(source.id)
    assert binding(source, "user", "u1").local_id == shared.id
    assert User.get_by_id(shared.id).display_name == "Local profile"
    create_user(email="first@example.com")
    with pytest.raises(SyncError, match="Email identity conflict"):
        service.run(source.id)


def test_next_duty_includes_imported_replacements(client, admin_headers, source, fetched):
    service.run(source.id)
    rotation = Rotation.get_by_id(binding(source, "rotation", "s1").local_id)
    shift = fetched["teams"][0]["shifts"][0]
    query = {"team_id": rotation.team_id, "rotation_id": rotation.id, "at": shift["start"]}
    response = client.get("/api/on-call/next", headers=admin_headers, query_string=query)
    assert response.status_code == 200
    assert [user["username"] for user in response.json["users"]] == ["second"]
    query["at"] = response.json["starts_at"]
    following = client.get("/api/on-call/next", headers=admin_headers, query_string=query)
    assert [user["username"] for user in following.json["users"]] == ["first"]


def test_replacements_calendar_and_ambiguous_intervals(source, fetched):
    service.run(source.id)
    rotation = Rotation.get_by_id(binding(source, "rotation", "s1").local_id)
    now = utc_now()
    events = imported_candidates(rotation, now - timedelta(hours=2), now + timedelta(hours=2))
    assert [event["event"]["username"] for event in events] == ["first", "second", "first"]
    first = Shift.get()
    Shift.create(source=source, rotation=rotation, external_id="overlap", user=first.user,
                 starts_at=now - timedelta(minutes=1), ends_at=now + timedelta(minutes=1))
    assert imported_candidates(rotation, now, now + timedelta(seconds=1)) == []


@pytest.mark.parametrize("status", ["active", "gap", "unavailable", "ambiguous"])
def test_current_cache_status_and_expiry(source, fetched, monkeypatch, status):
    service.run(source.id)
    now = utc_now()
    rows = [{"id": key, "status": status, "user_id": "u2", "valid_until": iso(now + timedelta(hours=1))} for key in ("s1", "s2")]
    monkeypatch.setattr(service, "fetch_current", lambda *_args: rows)
    service.refresh_current(source.id)
    rotation = Rotation.get_by_id(binding(source, "rotation", "s1").local_id)
    user = get_current_oncall_user(rotation)
    assert (user.username if user else None) == ("second" if status == "active" else None)
    assert Current.get(Current.rotation == rotation.id).valid_until <= utc_now() + timedelta(seconds=120)
    Current.update(valid_until=utc_now() - timedelta(seconds=1)).execute()
    assert get_current_oncall_user(rotation) is None


def test_current_refresh_is_independent_of_full_sync_lease(source, fetched, monkeypatch):
    service.run(source.id)
    token = service.claim(source.id)
    monkeypatch.setattr(service, "fetch_current", lambda *_args: [])
    service.refresh_current(source.id)
    with pytest.raises(SyncBusy):
        service.run(source.id)
    Source.update(lease_until=utc_now() - timedelta(seconds=1)).where(Source.id == source.id).execute()
    with pytest.raises(SyncError, match="expired"):
        service.heartbeat(source.id, token)


def test_api_queue_permissions_and_encrypted_headers(client, admin_headers, source, fetched):
    result = client.get(f"{URL}/{source.id}", headers=admin_headers)
    assert result.status_code == 200
    assert "secret-test" not in result.text
    response = client.post(f"{URL}/{source.id}/preview", headers=admin_headers, json={"revision": 1})
    assert response.status_code == 202
    service.process_due_sources()
    source = Source.get_by_id(source.id)
    assert source.preview_token and not source.pending_mode
    assert decrypt_json(source.preview_encrypted)["snapshot"]["teams"]
    response = client.post(f"{URL}/{source.id}/apply", headers=admin_headers,
                           json={"revision": 1, "preview_token": source.preview_token})
    assert response.status_code == 202
    service.process_due_sources()
    assert Rotation.select().count() == 2
    stranger = create_user(group=create_group(), group_role="user_admin")
    headers = {"Authorization": "Bearer " + create_access_token(stranger)[0]}
    assert client.get(f"{URL}/{source.id}", headers=headers).status_code == 403
    assert client.get(URL, headers=headers).json == []


def test_readonly_enforced_on_existing_apis(client, admin_headers, source, fetched):
    service.run(source.id)
    team = binding(source, "team", "t1").local_id
    rotation = binding(source, "rotation", "s1").local_id
    user = binding(source, "user", "u1").local_id
    assert client.delete(f"/api/teams/{team}", headers=admin_headers).status_code == 409
    assert client.delete(f"/api/rotations/{rotation}", headers=admin_headers).status_code == 409
    assert client.delete(f"/api/admin/users/{user}", headers=admin_headers).status_code == 409
    source.config["editable"] = True
    source.save()
    assert client.delete(f"/api/rotations/{rotation}", headers=admin_headers).status_code == 200


@pytest.mark.parametrize("role", ["viewer", "manager"])
def test_imported_team_members_are_readable_without_write_access(
    client, source, fetched, role,
):
    """Read-only imports expose their roster while retaining access boundaries."""
    service.run(source.id)
    team_id = binding(source, "team", "t1").local_id
    reader = User.get_by_id(binding(source, "user", "u1").local_id)
    TeamUser.update(role=role).where(
        TeamUser.team == team_id, TeamUser.user == reader.id,
    ).execute()
    headers = {"Authorization": "Bearer " + create_access_token(reader)[0]}
    teams = client.get("/api/teams", headers=headers).get_json()
    team = next(item for item in teams if item["id"] == team_id)
    assert team["permissions"]["can_read"] is True
    assert team["permissions"]["can_manage_users"] is False
    response = client.get(f"/api/teams/{team_id}/users", headers=headers)
    assert response.status_code == 200
    assert [member["username"] for member in response.get_json()] == ["first"]
    membership_id = response.get_json()[0]["id"]
    deletion = client.delete(f"/api/teams/users/{membership_id}", headers=headers)
    assert deletion.status_code == 409
    stranger = create_user(group=create_group(), group_role="user_admin")
    headers = {"Authorization": "Bearer " + create_access_token(stranger)[0]}
    assert client.get(f"/api/teams/{team_id}/users", headers=headers).status_code == 403


def test_email_linking_reuses_imported_user_without_oidc_autocreate(source, fetched):
    from app.modules.sso.sso_login import _resolve_sso_user
    service.run(source.id)
    provider = SsoProvider.create(label="OIDC", slug="test-oidc", enabled=True, protocol="oidc", auto_create_users=False)
    user = _resolve_sso_user(provider, {"sub": "oidc-subject", "email": "FIRST@example.com", "email_verified": True})
    assert user.id == binding(source, "user", "u1").local_id
    assert SsoIdentity.get().subject == "oidc-subject"


def test_http_pagination_and_post_body_preserve_types(monkeypatch):
    config = SyncConfig.model_validate(org_service_preset())
    calls = []
    def transport(url, **kwargs):
        calls.append((url, kwargs))
        if "batch-current" in url:
            assert json.loads(kwargs["body"]) == {"scheduleUuids": ["s1", "s2"]}
            return 200, {}, b'{"duties": []}'
        return (200, {}, b'{"teams": [{"name": "first"}], "nextPageToken": "next"}') if len(calls) == 1 else (200, {}, b'{"teams": [{"name": "second"}], "nextPageToken": ""}')
    monkeypatch.setattr(client_module, "_request_once", transport)
    api = ApiClient(config, {"Authorization": "PAT hidden"})
    assert len(api.records("teams", {})) == 2
    assert "pageToken=next" in calls[1][0]
    api.records("current", {"schedule_ids": ["s1", "s2"]})
    assert "hidden" not in json.dumps(api.samples)


def test_tls_setting_is_per_source_and_used_by_every_operation(monkeypatch):
    calls = []

    def transport(_url, **kwargs):
        calls.append(kwargs["verify_tls"])
        return 200, {}, b'{}'

    monkeypatch.setattr(client_module, "_request_once", transport)
    context = {
        "team_id": "team", "team_ids": ["team"], "source_type": "cmdb_support_team", "source_id": "11",
        "user_id": "person", "schedule_ids": ["slot"], **window(SyncConfig.model_validate(org_service_preset())),
    }
    for verify_tls in (True, False, True):
        config = SyncConfig.model_validate({**org_service_preset(), "verify_tls": verify_tls})
        api = ApiClient(config, {})
        for operation in config.operations:
            api.request(operation, context)
        assert calls[-len(config.operations):] == [verify_tls] * len(config.operations)


def test_tls_setting_preserves_legacy_defaults_and_import_approval(client, admin_headers, source, fetched):
    source.config.pop("verify_tls", None)
    source.save()
    service.run(source.id)
    source = Source.get_by_id(source.id)
    payload = {"name": source.name, "group_id": source.group_id, "config": source.config,
               "revision": source.revision, "enabled": True}
    response = client.put(f"{URL}/{source.id}", headers=admin_headers, json=payload)
    assert response.status_code == 200
    assert response.json["config"]["verify_tls"] is True
    assert response.json["approved"] is True
    payload.update(config={**source.config, "verify_tls": False}, revision=response.json["revision"])
    response = client.put(f"{URL}/{source.id}", headers=admin_headers, json=payload)
    assert response.status_code == 200
    assert response.json["approved"] is True
    assert response.json["enabled"] is True
    assert client.get(f"{URL}/{source.id}", headers=admin_headers).json["config"]["verify_tls"] is False


@pytest.mark.parametrize("value", [None, "false", 0])
def test_tls_verification_requires_an_explicit_boolean(client, admin_headers, source, value):
    config = {**source.config, "verify_tls": value}
    response = client.put(f"{URL}/{source.id}", headers=admin_headers, json={
        "name": source.name, "group_id": source.group_id, "config": config, "revision": source.revision,
    })
    assert response.status_code == 400
    assert Source.get_by_id(source.id).config["verify_tls"] is True


@pytest.mark.filterwarnings("ignore:Unverified HTTPS request:urllib3.exceptions.InsecureRequestWarning")
def test_self_signed_api_requires_explicit_tls_opt_out(monkeypatch, tmp_path):
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "example.com")])
    now = datetime.now(timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - timedelta(days=1))
            .not_valid_after(now + timedelta(days=1))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName("example.com")]), critical=False)
            .sign(key, hashes.SHA256()))
    cert_path, key_path = tmp_path / "cert.pem", tmp_path / "key.pem"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                          serialization.NoEncryption()))

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            body = b'{"teams": []}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args):
            """Keep fixture HTTP traffic out of test output."""

    server = HTTPServer(("127.0.0.1", 0), Handler)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(cert_path, key_path)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setattr(webhooks.socket, "getaddrinfo", lambda *_args, **_kwargs: [
        (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("127.0.0.1", server.server_port)),
    ])
    monkeypatch.setattr(webhooks.Config, "ORCHESTRATION_WEBHOOK_PRIVATE_NETWORK_ALLOWLIST", "127.0.0.1/32")
    monkeypatch.setattr(client_module.time, "sleep", lambda _delay: None)
    config = SyncConfig.model_validate({**org_service_preset(), "base_url": f"https://example.com:{server.server_port}",
                                       "private_network_policy": "allowlist"})
    try:
        with pytest.raises(SyncApiError, match="TLS connection failed"):
            ApiClient(config, {}).records("teams", {})
        config.verify_tls = False
        assert ApiClient(config, {}).records("teams", {}) == []
        with pytest.raises(webhooks.WebhookDeliveryError) as failure:
            webhooks.deliver_webhook(url=config.base_url, method="GET", headers={}, body=b"",
                                     timeout_seconds=5, private_network_policy="allowlist")
        assert failure.value.reason == "tls"
        config.private_network_policy = "deny"
        with pytest.raises(SyncError, match="API target blocked"):
            ApiClient(config, {}).records("teams", {})
    finally:
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()


@pytest.mark.parametrize("body", [b'{"teams": null}', b'{"error": "bad"}', b'not json'])
def test_invalid_api_shape_is_not_an_empty_snapshot(monkeypatch, body):
    monkeypatch.setattr(client_module, "_request_once", lambda *_args, **_kwargs: (200, {}, body))
    with pytest.raises(SyncError):
        fetch_snapshot(ApiClient(SyncConfig.model_validate(org_service_preset()), {}))


def test_repeated_cursor_and_http_errors_do_not_expose_secrets(monkeypatch):
    config = SyncConfig.model_validate(org_service_preset())
    monkeypatch.setattr(client_module, "_request_once", lambda *_args, **_kwargs: (200, {}, b'{"teams": [], "nextPageToken": "repeat"}'))
    with pytest.raises(SyncError, match="repeated"):
        ApiClient(config, {}).records("teams", {})
    monkeypatch.setattr(client_module, "_request_once", lambda *_args, **_kwargs: (403, {}, b'{"secret": "never-log-me"}'))
    with pytest.raises(SyncError, match="HTTP 403") as failure:
        ApiClient(config, {}).records("teams", {})
    assert "never-log-me" not in str(failure.value)


@pytest.mark.parametrize(("error", "detail", "status"), [
    (urllib3.exceptions.SSLError("secret-test"), "TLS connection failed", 502),
    (ssl.SSLCertVerificationError("secret-test"), "TLS connection failed", 502),
    (urllib3.exceptions.ConnectTimeoutError("secret-test"), "request timed out", 504),
    (urllib3.exceptions.ReadTimeoutError(None, "/private?key=secret-test", "secret-test"), "request timed out", 504),
    (urllib3.exceptions.NewConnectionError(None, "secret-test"), "connection failed", 502),
    (ConnectionRefusedError("secret-test"), "connection refused", 502),
    (urllib3.exceptions.ProtocolError("secret-test"), "connection interrupted", 502),
    (ValueError("secret-test"), "connection failed", 502),
])
def test_sample_reports_safe_transport_reason(client, admin_headers, source, monkeypatch, error, detail, status):
    closed = []

    class FailedPool:
        def __init__(self, *_args, **_kwargs):
            pass

        def urlopen(self, *_args, **_kwargs):
            raise error

        def close(self):
            closed.append(True)

    monkeypatch.setattr(webhooks, "resolve_webhook_target", lambda url, **_kwargs: (
        webhooks.urlsplit(url), "198.51.100.25", 443,
    ))
    monkeypatch.setattr(webhooks.urllib3, "HTTPSConnectionPool", FailedPool)
    monkeypatch.setattr(client_module.time, "sleep", lambda _delay: None)

    response = client.post(f"{URL}/{source.id}/sample", headers=admin_headers)

    assert response.status_code == status
    assert response.json["error"] == "sync_api_error"
    assert response.json["message"].startswith(f"teams: API {detail}")
    assert "secret-test" not in response.get_data(as_text=True)
    assert len(closed) == 3


@pytest.mark.parametrize(("status", "body", "expected", "detail"), [
    (401, b"secret-test", 502, "HTTP 401"),
    (403, b"secret-test", 502, "HTTP 403"),
    (503, b"secret-test", 502, "HTTP 503"),
    (504, b"secret-test", 504, "HTTP 504"),
    (200, b"secret-test", 502, "valid JSON"),
    (200, b'"secret-test"', 502, "JSON object or array"),
])
def test_sample_upstream_errors_are_not_local_conflicts(
    client, admin_headers, source, monkeypatch, status, body, expected, detail,
):
    monkeypatch.setattr(client_module, "_request_once", lambda *_args, **_kwargs: (status, {}, body))
    monkeypatch.setattr(client_module.time, "sleep", lambda _delay: None)
    response = client.post(f"{URL}/{source.id}/sample", headers=admin_headers)
    assert response.status_code == expected
    assert response.json["error"] == "sync_api_error"
    assert detail in response.json["message"]
    assert "secret-test" not in response.get_data(as_text=True)


@pytest.mark.parametrize(("reason", "retryable", "detail", "attempts"), [
    ("dns", True, "DNS resolution failed", 3),
    ("response_too_large", False, "8 MiB limit", 1),
])
def test_background_transport_failure_keeps_data_and_safe_diagnostics(
    source, fetched, monkeypatch, caplog, reason, retryable, detail, attempts,
):
    source.config["delete_missing"] = True
    source.save()
    service.run(source.id)
    previous_success = Source.get_by_id(source.id).last_success_at
    calls = []

    def fail(*_args, **_kwargs):
        calls.append(True)
        raise webhooks.WebhookDeliveryError("secret-test", reason=reason, retryable=retryable)

    monkeypatch.setattr(service, "fetch_snapshot", fetch_snapshot)
    monkeypatch.setattr(client_module, "_request_once", fail)
    monkeypatch.setattr(client_module.time, "sleep", lambda _delay: None)
    with pytest.raises(SyncApiError, match=detail):
        service.run(source.id)
    updated = Source.get_by_id(source.id)
    assert detail in updated.last_error
    assert "secret-test" not in updated.last_error + caplog.text
    assert updated.lease is None
    assert updated.last_success_at == previous_success
    assert Shift.select().count() == 1
    assert not Team.get_by_id(binding(source, "team", "t1").local_id).deleted
    assert len(calls) == attempts


def test_full_org_contract_fetches_outside_roster_users(monkeypatch):
    config = SyncConfig.model_validate(org_service_preset())
    now = utc_now()
    def transport(url, **kwargs):
        if "support-team-catalog" in url:
            data = {"teams": [{"enrolledScopeUuid": "t1", "name": "Platform"}, {"name": "Not enrolled"}], "nextPageToken": ""}
        elif "/employees" in url:
            key = parse_qs(urlsplit(url).query)["uuid"][0]
            data = {"employees": [{"uuid": key, "username": key, "email": key + "@example.com", "firstname": "Person", "lastname": key}]}
        elif "/shifts" in url:
            data = {"shifts": [{"uuid": "shift", "scheduleUuid": "s1", "employee": {"employeeUuid": "member", "inactive": False},
                                "startAt": iso(now - timedelta(hours=1)), "endAt": iso(now + timedelta(hours=1)),
                                "availabilityConflict": False, "recurrence": {"frequency": "DUTY_FREQUENCY_WEEK"},
                                "replacements": [{"uuid": "replacement", "employee": {"employeeUuid": "outside", "inactive": False},
                                                  "startAt": iso(now), "endAt": iso(now + timedelta(minutes=30)), "precedence": "2"}]}]}
        else:
            data = {"name": "Platform", "enabled": True, "responsible": {"employeeUuid": "leader"},
                    "roster": [{"person": {"employeeUuid": "member", "username": "member", "inactive": False}}],
                    "schedules": [{"uuid": "s1", "timezone": "Europe/Moscow"}]}
        return 200, {}, json.dumps(data).encode()
    monkeypatch.setattr(client_module, "_request_once", transport)
    result = fetch_snapshot(ApiClient(config, {}))
    assert len(result["teams"]) == 1
    assert {user["id"] for user in result["users"]} == {"member", "leader", "outside"}
    assert len(result["teams"][0]["shifts"]) == 1
    assert result["teams"][0]["shifts"][0]["replacements"][0]["precedence"] == 2


@pytest.mark.parametrize(("mode", "members", "responsible"), [
    ("roster", {"rostered"}, "manager"),
    ("source", {"rostered", "staff"}, "leader"),
    ("shifts", {"former", "replacement"}, None),
])
def test_member_sources_and_named_rotations(monkeypatch, mode, members, responsible):
    config = SyncConfig.model_validate({**org_service_preset(), "member_source": mode, "use_rotation_names": True,
                                        "shift_batch_size": 50 if mode == "shifts" else 0})
    start = utc_now().replace(day=2)
    interval = {"startAt": iso(start), "endAt": iso(start + timedelta(hours=2))}
    requested = []

    def transport(url, **kwargs):
        path = urlsplit(url).path
        params = parse_qs(urlsplit(url).query)
        if path.endswith("/support-team-catalog"):
            data = {"teams": [{"enrolledScopeUuid": "t1", "name": "Ops"}]}
        elif path.endswith("/duty-scopes/t1"):
            data = {"name": "Ops", "enabled": True, "source": {"type": "cmdb_support_team", "id": "0011"},
                    "responsible": {"employeeUuid": "manager"}, "formerMembers": [{"employeeUuid": "former"}],
                    "roster": [{"person": {"employeeUuid": "rostered"}, "dutyExcluded": True}],
                    "generationExcludedEmployeeUuids": ["rostered"],
                    "schedules": [{"uuid": key, "rotationUuid": "duty", "rotationName": "Support"}
                                  for key in ["s1", "s2"]]}
        elif path.endswith("/duty-team-source-members"):
            requested.append(params)
            data = {"members": [{"employeeUuid": "rostered"}, {"employeeUuid": "staff", "inactive": True}],
                    "leader": {"employeeUuid": "leader"}}
        elif path.endswith(("/shifts", ":batch-shifts")):
            assert path.endswith(":batch-shifts") == (mode == "shifts")
            replacement = {**interval, "uuid": "rep", "employee": {"employeeUuid": "replacement"}, "precedence": "1"}
            data = {"shifts": [{**interval, "uuid": "shift", "scheduleUuid": "s1", "employee": {"employeeUuid": "former"},
                                "replacements": [replacement]}]}
            if mode == "shifts":
                data = {"scopes": [{"scopeUuid": "t1", **data}]}
        else:
            assert path.endswith("/employees")
            key = params["uuid"][0]
            data = {"employees": [{"uuid": key, "email": key + "@example.com"}]}
        return 200, {}, json.dumps(data).encode()

    monkeypatch.setattr(client_module, "_request_once", transport)
    result = fetch_snapshot(ApiClient(config, {}))
    team = result["teams"][0]
    assert team["cmdb_id"] == "11"
    assert set(team["members"]) == members and team["responsible"] == responsible
    expected = members | {"former", "replacement"}
    if responsible:
        expected.add(responsible)
    assert {user["id"] for user in result["users"]} == expected
    assert [item["name"] for item in team["schedules"]] == ["Support / s1", "Support / s2"]
    assert {item["rotation_id"] for item in team["schedules"]} == {"duty"}
    if mode == "source":
        assert requested == [{"sourceType": ["cmdb_support_team"], "sourceId": ["0011"]}]
        assert next(user for user in result["users"] if user["id"] == "staff")["inactive"]
    else:
        assert not requested


def test_malformed_source_members_cannot_fall_back_to_smaller_roster(monkeypatch):
    config = SyncConfig.model_validate({**org_service_preset(), "member_source": "source"})
    responses = iter([{"teams": [{"enrolledScopeUuid": "t1", "name": "Ops"}]},
                      {"name": "Ops", "source": {"type": "cmdb_support_team", "id": "11"},
                       "roster": [], "schedules": []}, {"members": None}])
    monkeypatch.setattr(client_module, "_request_once", lambda *a, **kw: (200, {}, json.dumps(next(responses)).encode()))
    with pytest.raises(SyncError, match="Collection members"):
        fetch_snapshot(ApiClient(config, {}))


def test_shift_batches_preserve_scope_order_and_legacy_roster(monkeypatch):
    config = SyncConfig.model_validate({**org_service_preset(), "shift_batch_size": 2, "member_source": "source"})
    batches = []

    def transport(url, **kwargs):
        path = urlsplit(url).path
        if path.endswith("/support-team-catalog"):
            data = {"teams": [{"enrolledScopeUuid": key, "name": key} for key in ["a", "b", "c"]]}
        elif path.endswith("/duty-scopes:batch-shifts"):
            assert kwargs["method"] == "POST"
            body = json.loads(kwargs["body"])
            assert set(body) == {"scopeUuids", "from", "to"}
            batches.append(body["scopeUuids"])
            data = {"scopes": [{"scopeUuid": key, "shifts": []} for key in reversed(body["scopeUuids"])]}
        else:
            key = path.split("/")[-1]
            assert key in {"a", "b", "c"}
            data = {"name": key, "roster": [], "schedules": [{"uuid": key, "rotationName": "Ignored"}]}
        return 200, {}, json.dumps(data).encode()

    monkeypatch.setattr(client_module, "_request_once", transport)
    result = fetch_snapshot(ApiClient(config, {}))
    assert batches == [["a", "b"], ["c"]]
    assert [team["id"] for team in result["teams"]] == ["a", "b", "c"]
    assert all(team["roster_fallback"] and team["shifts"] == [] for team in result["teams"])
    assert result["teams"][0]["schedules"][0]["name"] == "a / 1"


@pytest.mark.parametrize("scopes", [
    [], [{"scopeUuid": "other", "shifts": []}], [{"scopeUuid": "t1"}],
    [{"scopeUuid": "t1", "shifts": []}] * 2,
    [{"scopeUuid": "t1", "shifts": [{"uuid": "wrong", "scheduleUuid": "other"}]}],
])
def test_invalid_batch_cannot_remove_imported_shifts(source, snapshot, monkeypatch, scopes):
    with monkeypatch.context() as initial:
        initial.setattr(service, "fetch_snapshot", lambda _client: snapshot)
        service.run(source.id)
    source.config["shift_batch_size"] = 50
    source.save(only=[Source.config])
    responses = iter([{"teams": [{"name": "Ops", "enrolledScopeUuid": "t1"}]},
                      {"name": "Ops", "roster": [], "schedules": [{"uuid": "s1"}]}, {"scopes": scopes}])
    monkeypatch.setattr(client_module, "_request_once", lambda *a, **kw: (200, {}, json.dumps(next(responses)).encode()))
    with pytest.raises(SyncError, match="batch_shifts|unknown schedule"):
        service.run(source.id)
    assert Shift.get().external_id == "shift1"


def test_rotation_roles_follow_external_ids_and_preserve_unmapped_roles(source, fetched):
    team = fetched["teams"][0]
    team["cmdb_id"] = "11"
    team["schedules"][0].update(rotation_id="duty", rotation_name="Support")
    source.config["rotation_roles"] = {"duty": "secondary"}
    source.save()
    preview = service.run(source.id, mode="preview")
    entry = preview["team_catalog"][0]
    assert entry["rotations"] == [{"id": "duty", "name": "Support"}]
    assert "secondary" in {role["slug"] for role in entry["roles"]}
    assert not Rotation.select().exists() and not Source.get_by_id(source.id).last_result
    service.run(source.id, mode="apply", preview_token=preview["preview_token"])
    assert Source.get_by_id(source.id).last_result["cmdb_team_ids"] == {"t1": "11"}
    first = binding(source, "rotation", "s1").local_id
    second = binding(source, "rotation", "s2").local_id
    assert Rotation.get_by_id(first).on_call_role == "secondary"
    assert Rotation.get_by_id(second).on_call_role == "primary"
    now = utc_now()
    events = build_team_calendar(Rotation.get_by_id(first).team_id, now - timedelta(hours=2), now + timedelta(hours=2))
    shifts = [event for event in events if event["rotation_id"] == first]
    assert [event["username"] for event in shifts] == ["first", "second", "first"]
    assert {(event["on_call_role"], event["on_call_role_name"]) for event in shifts} == {("secondary", "Secondary")}
    Rotation.update(on_call_role="incident_commander").where(Rotation.id == second).execute()
    team["schedules"][0].update(name="New", rotation_name="New")
    team.pop("cmdb_id")
    service.run(source.id)
    assert Rotation.get_by_id(first).on_call_role == "secondary"
    assert Rotation.get_by_id(second).on_call_role == "incident_commander"
    assert "cmdb_team_ids" not in Source.get_by_id(source.id).last_result
    source.config["rotation_roles"] = {"duty": "network"}
    source.save(only=[Source.config])
    with pytest.raises(SyncError, match="on-call role"):
        service.run(source.id, mode="preview")
    OnCallRole.create(team=Rotation.get_by_id(first).team_id, slug="network", name="Network")
    preview = service.run(source.id, mode="preview")
    assert {"slug": "network", "name": "Network"} in preview["team_catalog"][0]["roles"]
    service.run(source.id, mode="apply", preview_token=preview["preview_token"])
    assert Rotation.get_by_id(first).on_call_role == "network"
    assert service.run(source.id)["changes"] == []


def test_generic_mapping_and_bulk_people(monkeypatch):
    data = org_service_preset()
    data["user_fetch"] = "all"
    data["operations"] = {
        "teams": {"path": "/departments", "items": "result"},
        "user": {"path": "/directory", "items": "people"},
        "shifts": {"path": "/assignments/{team_id}", "items": "records"},
    }
    data.update(team_filter=None, team_fields={"id": "key", "name": "label"},
                members={"path": "people", "fields": {"id": "key"}}, responsible=None,
                schedules={"path": "slots", "fields": {"id": "key", "timezone": {"value": "UTC"}}},
                user_fields={"id": "key", "email": "mail", "inactive": {"path": "state", "values": {"enabled": False, "disabled": True}}})
    responses = {"departments": {"result": [{"key": "dept", "label": "Custom", "people": [{"key": "person"}], "slots": [{"key": "slot"}]}]},
                 "directory": {"people": [{"key": "person", "mail": "person@example.com", "state": "enabled"}]},
                 "dept": {"records": []}}
    monkeypatch.setattr(client_module, "_request_once", lambda url, **_kwargs: (200, {}, json.dumps(responses[url.rsplit("/", 1)[-1]]).encode()))
    result = fetch_snapshot(ApiClient(SyncConfig.model_validate(data), {}))
    assert result["users"][0]["inactive"] is False
    assert result["teams"][0]["schedules"][0]["timezone"] == "UTC"


def test_owner_revocation_during_fetch_prevents_commit(source, fetched, monkeypatch):
    manager = create_user(group=source.group, group_role="user_admin")
    source.created_by = manager
    source.save()
    def fetch(_client):
        UserGroup.update(active=False).where(UserGroup.user == manager.id).execute()
        return fetched
    monkeypatch.setattr(service, "fetch_snapshot", fetch)
    with pytest.raises(SyncError, match="no longer administers"):
        service.run(source.id)
    assert not Team.select().exists()


def test_api_owned_memberships_are_not_removed_or_demoted_by_oidc(source, fetched):
    from app.modules.sso.sso_login import _sync_group_memberships
    from app.modules.db.models import SsoGroupMapping
    service.run(source.id)
    user = User.get_by_id(binding(source, "user", "u1").local_id)
    provider = SsoProvider.create(label="SSO", slug="authority", enabled=True, remove_missing_group_memberships=True)
    SsoGroupMapping.create(provider=provider, external_group="missing", incidentrelay_group=source.group, group_role="editor")
    _sync_group_memberships(user, provider, {"groups": []})
    membership = UserGroup.get(UserGroup.user == user.id, UserGroup.group == source.group_id)
    assert membership.active and membership.role == "viewer"


def test_reading_source_does_not_start_or_change_sync(client, admin_headers, source, fetched, monkeypatch):
    """Opening configuration only reads state, even for an enabled source."""
    source.enabled = True
    source.save()
    service.run(source.id)
    before = Source.get_by_id(source.id).__data__

    def unexpected_request(*_args, **_kwargs):
        pytest.fail("Reading configuration must not call the external API")

    monkeypatch.setattr(client_module, "_request_once", unexpected_request)
    monkeypatch.setattr(service, "fetch_snapshot", unexpected_request)
    for path in (URL, f"{URL}/options", f"{URL}/{source.id}", f"{URL}/{source.id}"):
        assert client.get(path, headers=admin_headers).status_code == 200
    assert Source.get_by_id(source.id).__data__ == before
    assert service.process_due_sources() == 0


@pytest.mark.parametrize("enabled", [False, True])
def test_local_edit_setting_preserves_approval_and_schedule(
    client, admin_headers, source, fetched, monkeypatch, enabled,
):
    """Local edit permissions do not change the approved import or cached duty."""
    source.enabled = enabled
    source.save()
    service.run(source.id)
    monkeypatch.setattr(service, "fetch_current", lambda *_args: [
        {"id": key, "status": "active", "user_id": "u1"}
        for key in ("s1", "s2")
    ])
    service.refresh_current(source.id)
    before = Source.get_by_id(source.id)
    cache = list(Current.select().dicts())
    team_id = binding(source, "team", "t1").local_id

    for editable in (True, False):
        current = Source.get_by_id(source.id)
        response = client.put(f"{URL}/{source.id}", headers=admin_headers, json={
            "name": current.name, "group_id": current.group_id,
            "config": {**current.config, "editable": editable},
            "revision": current.revision, "enabled": enabled,
        })
        assert response.status_code == 200
        assert response.json["approved"] is True
        assert response.json["enabled"] is enabled
        assert response.json["config"]["editable"] is editable
        after = Source.get_by_id(source.id)
        assert after.approved_revision == after.revision == current.revision + 1
        assert after.last_success_at == before.last_success_at
        assert after.next_run_at == before.next_run_at
        assert after.next_current_at == before.next_current_at
        assert after.pending_mode is None
        assert list(Current.select().dicts()) == cache
        team = next(item for item in client.get("/api/teams", headers=admin_headers).json
                    if item["id"] == team_id)
        assert team["permissions"]["can_write"] is editable


@pytest.mark.parametrize("change,value", [
    ("delete_missing", True), ("overwrite_existing", True),
    ("horizon_months", 3), ("membership_authority", "oidc"),
    ("group_role", "editor"), ("member_role", "viewer"),
    ("responsible_role", "responder"), ("user_fetch", "all"),
    ("member_source", "source"), ("shift_batch_size", 50),
    ("use_rotation_names", True), ("rotation_roles", {"duty": "secondary"}),
    ("base_url", "https://changed.example.com"),
    ("team_filter", "active"), ("team_fields", {"id": "uuid", "name": "label"}),
    ("team_matches", {"t1": 1}), ("catalog_operation", "/new-catalog"),
    ("headers", {"Authorization": "PAT new-test-value"}),
])
def test_local_edit_setting_cannot_bypass_import_preview(
    client, admin_headers, source, fetched, change, value,
):
    """Changing import settings together with local edits still needs approval."""
    service.run(source.id)
    current = Source.get_by_id(source.id)
    payload = {
        "name": current.name, "group_id": current.group_id,
        "config": {**current.config, "editable": True},
        "revision": current.revision, "enabled": True,
    }
    if change == "headers":
        payload["headers"] = value
    elif change == "catalog_operation":
        payload["config"]["operations"]["teams"]["path"] = value
    else:
        payload["config"][change] = value
    response = client.put(f"{URL}/{source.id}", headers=admin_headers, json=payload)
    assert response.status_code == 200
    assert response.json["approved"] is False
    assert response.json["enabled"] is True
    assert response.json["next_run_at"] is None
    assert response.json["next_current_at"] is None
    assert Source.get_by_id(source.id).config["editable"] is True
    assert service.process_due_sources() == service.process_due_current() == 0


@pytest.mark.parametrize("field,value", [
    ("interval_seconds", 7200), ("current_interval_seconds", 30),
    ("timeout_seconds", 30), ("verify_tls", False),
    ("private_network_policy", "allowlist"),
    ("current_max_age_seconds", 30), ("current_fetch", "per_schedule"),
    ("current_fields", {"id": "scheduleUuid", "status": {"value": "gap"}}),
    ("operations", None), ("name", "Renamed source"),
    ("enabled", False), ("headers", {"Authorization": "PAT secret-test"}),
])
def test_runtime_settings_do_not_require_import_preview(
    client, admin_headers, source, fetched, monkeypatch, field, value,
):
    """Operational settings preserve approval and refresh only affected state."""
    from app.views import directory_sync_view

    source.enabled = True
    source.save()
    service.run(source.id)
    monkeypatch.setattr(service, "fetch_current", lambda *_args: [
        {"id": key, "status": "active", "user_id": "u1"}
        for key in ("s1", "s2")
    ])
    service.refresh_current(source.id)
    before = Source.get_by_id(source.id)
    cache = list(Current.select().dicts())
    payload = {
        "name": before.name, "group_id": before.group_id,
        "config": copy.deepcopy(before.config),
        "revision": before.revision, "enabled": True,
    }
    if field in {"name", "enabled", "headers"}:
        payload[field] = value
    elif field == "operations":
        payload["config"]["operations"]["current"]["path"] = "/new-current-duty"
    else:
        payload["config"][field] = value
    saved_at = utc_now()
    monkeypatch.setattr(directory_sync_view, "utc_now", lambda: saved_at)
    response = client.put(f"{URL}/{source.id}", headers=admin_headers, json=payload)
    assert response.status_code == 200
    assert response.json["approved"] is True
    after = Source.get_by_id(source.id)
    assert after.last_success_at == before.last_success_at
    assert after.pending_mode is None
    assert after.approved_revision == after.revision == before.revision + 1
    if field == "interval_seconds":
        assert after.next_run_at == before.last_success_at + timedelta(seconds=value)
    else:
        assert after.next_run_at == before.next_run_at
    if field in {"current_fields", "current_fetch", "current_max_age_seconds", "operations"}:
        assert not Current.select().exists()
        assert after.next_current_at <= utc_now()
    else:
        assert list(Current.select().dicts()) == cache
        if field == "current_interval_seconds":
            assert after.next_current_at == saved_at + timedelta(seconds=value)
        else:
            assert after.next_current_at == before.next_current_at
    assert client.put(f"{URL}/{source.id}", headers=admin_headers, json=payload).status_code == 409


def test_runtime_settings_preserve_prepared_preview(client, admin_headers, source, fetched):
    """A prepared snapshot remains applicable without fetching it again."""
    preview = service.run(source.id, mode="preview")
    before = Source.get_by_id(source.id)
    response = client.put(f"{URL}/{source.id}", headers=admin_headers, json={
        "name": "Updated name", "group_id": source.group_id,
        "revision": before.revision,
        "config": {**before.config, "editable": True, "timeout_seconds": 30},
    })
    assert response.status_code == 200
    assert response.json["approved"] is False
    assert response.json["preview_token"] == preview["preview_token"]
    after = Source.get_by_id(source.id)
    assert after.preview_until == before.preview_until
    assert after.preview_result == before.preview_result
    assert decrypt_json(after.preview_encrypted)["revision"] == after.revision
    service.run(source.id, mode="apply", preview_token=preview["preview_token"])
    assert Team.select().count() == 1


@pytest.mark.parametrize("invalid", ["expired", "stale_revision"])
def test_runtime_settings_do_not_restore_invalid_preview(
    client, admin_headers, source, fetched, invalid,
):
    """Only a current, unexpired preview can survive operational changes."""
    service.run(source.id, mode="preview")
    source = Source.get_by_id(source.id)
    if invalid == "expired":
        source.preview_until = utc_now() - timedelta(seconds=1)
    else:
        source.revision += 1
    source.save()
    response = client.put(f"{URL}/{source.id}", headers=admin_headers, json={
        "name": source.name, "group_id": source.group_id, "revision": source.revision,
        "config": {**source.config, "editable": True},
    })
    assert response.status_code == 200
    assert response.json["approved"] is False
    assert response.json["preview_token"] is None
    assert response.json["preview_until"] is None


def test_stale_approval_is_not_restored_by_runtime_settings(client, admin_headers, source):
    """An old approved revision does not approve a newer import configuration."""
    source.revision = 2
    source.approved_revision = 1
    source.save()
    response = client.put(f"{URL}/{source.id}", headers=admin_headers, json={
        "name": source.name, "group_id": source.group_id, "revision": source.revision,
        "config": {**source.config, "editable": True},
    })
    assert response.status_code == 200
    assert response.json["approved"] is False
    assert Source.get_by_id(source.id).approved_revision is None


def test_local_edit_setting_does_not_approve_a_new_source(client, admin_headers, source):
    """The first import still requires preview and apply."""
    payload = {
        "name": source.name, "group_id": source.group_id,
        "config": {**source.config, "editable": True},
        "revision": source.revision, "enabled": True,
    }
    response = client.put(f"{URL}/{source.id}", headers=admin_headers, json=payload)
    assert response.status_code == 200
    assert response.json["approved"] is False
    assert response.json["enabled"] is True
    assert service.process_due_sources() == service.process_due_current() == 0


def test_changed_config_must_be_previewed_before_scheduled_execution(client, admin_headers, source, fetched):
    service.run(source.id)
    config = copy.deepcopy(source.config)
    config["delete_missing"] = True
    response = client.put(f"{URL}/{source.id}", headers=admin_headers,
                          json={"name": source.name, "group_id": source.group_id, "config": config, "revision": 1})
    assert response.status_code == 200
    assert not response.json["approved"]
    response = client.put(f"{URL}/{source.id}", headers=admin_headers,
                          json={"name": source.name, "group_id": source.group_id, "config": config, "revision": 2, "enabled": True})
    assert response.status_code == 200
    assert response.json["enabled"] is True
    assert response.json["approved"] is False
    assert response.json["schedule_state"] == "pending_approval"
    assert service.process_due_sources() == service.process_due_current() == 0


def test_editable_imported_shifts_use_existing_rotation_access(client, admin_headers, source, fetched):
    source.config["editable"] = True
    source.save()
    service.run(source.id)
    shift = Shift.get()
    response = client.get(f"/api/rotations/{shift.rotation_id}/imported-shifts", headers=admin_headers)
    assert response.status_code == 200 and response.json["items"][0]["id"] == shift.id
    now = utc_now()
    body = {"user_id": binding(source, "user", "u2").local_id, "start": iso(now - timedelta(hours=1)),
            "end": iso(now + timedelta(hours=1)), "title": "Local edit", "replacements": []}
    assert client.put(f"/api/rotations/imported-shifts/{shift.id}", headers=admin_headers, json=body).status_code == 200
    assert get_current_oncall_user(shift.rotation).username == "second"
    assert client.delete(f"/api/rotations/imported-shifts/{shift.id}", headers=admin_headers).status_code == 200
    assert get_current_oncall_user(shift.rotation) is None
    service.run(source.id)
    assert not Shift.get().deleted and not Shift.get().local_override


def test_personal_token_scopes_and_group_bounds(client, source, admin_user):
    from tests.integrations.test_admin_api_tokens import personal_token
    _, headers = personal_token(admin_user, ["directory-sync:read"], group_id=source.group_id)
    assert client.get(URL, headers=headers).status_code == 200
    assert client.post(f"{URL}/{source.id}/preview", headers=headers, json={"revision": 1}).status_code == 403
    _, headers = personal_token(admin_user, ["directory-sync:read"], group_id=create_group().id)
    assert client.get(URL, headers=headers).json == []
    assert client.get(f"{URL}/{source.id}", headers=headers).status_code == 403


def test_openapi_includes_config_and_queue_contract():
    from app.api.openapi.spec import build_openapi_spec
    spec = build_openapi_spec()
    assert "202" in spec["paths"][URL + "/{source_id}/preview"]["post"]["responses"]
    assert "operations" in spec["components"]["schemas"]["DirectorySyncConfig"]["properties"]


def test_readonly_preserves_authorization_and_personal_preferences(client, admin_headers, source, fetched):
    service.run(source.id)
    team_id = binding(source, "team", "t1").local_id
    stranger = create_user(group=create_group(), group_role="user_admin")
    headers = {"Authorization": "Bearer " + create_access_token(stranger)[0]}
    assert client.delete(f"/api/teams/{team_id}", headers=headers).status_code == 403
    user = User.get_by_id(binding(source, "user", "u1").local_id)
    headers = {"Authorization": "Bearer " + create_access_token(user)[0]}
    assert client.put("/api/profile", headers=headers, json={"email": "changed@example.com"}).status_code == 409
    assert client.put("/api/profile", headers=headers, json={"locale": "ru"}).status_code == 200
    assert client.post(f"/api/groups/{source.group_id}/users", headers=admin_headers,
                       json={"user_id": user.id, "role": "editor", "active": True}).status_code == 409
    assert client.post(f"/api/groups/{source.group_id}/users", headers=admin_headers,
                       json={"user_id": str(user.id), "role": "editor", "active": True}).status_code == 409


def test_oidc_does_not_overwrite_api_team_role_in_existing_group(source, fetched):
    from app.modules.sso.sso_login import _sync_group_memberships
    from app.modules.db.models import SsoGroupMapping
    user = create_user(email="first@example.com", group=source.group, group_role="viewer")
    service.run(source.id)
    team_id = binding(source, "team", "t1").local_id
    provider = SsoProvider.create(label="SSO", slug="team-authority", enabled=True)
    SsoGroupMapping.create(provider=provider, external_group="matching", incidentrelay_group=source.group,
                           incidentrelay_team=team_id, group_role="viewer", team_role="viewer")
    _sync_group_memberships(user, provider, {"groups": ["matching"]})
    assert TeamUser.get(TeamUser.user == user.id, TeamUser.team == team_id).role == "manager"


def test_preview_can_restore_source_deleted_objects(source, fetched):
    source.config["delete_missing"] = True
    source.save()
    service.run(source.id)
    original = copy.deepcopy(fetched)
    fetched.update(teams=[], users=[])
    service.run(source.id)
    assert Team.get().deleted_at is not None
    fetched.update(original)
    preview = service.run(source.id, mode="preview")
    assert Team.get().deleted
    service.run(source.id, mode="apply", preview_token=preview["preview_token"])
    assert not Team.get().deleted
    assert all(not row.deleted for row in Rotation.select())


def test_moving_local_shift_suppresses_old_authoritative_assignment(client, admin_headers, source, fetched, monkeypatch):
    source.config["editable"] = True
    source.save()
    service.run(source.id)
    monkeypatch.setattr(service, "fetch_current", lambda *_args: [
        {"id": key, "status": "active", "user_id": "u1", "valid_until": iso(utc_now() + timedelta(minutes=2))}
        for key in ("s1", "s2")
    ])
    service.refresh_current(source.id)
    shift = Shift.get()
    assert get_current_oncall_user(shift.rotation).username == "first"
    body = {"user_id": shift.user_id, "start": iso(utc_now() + timedelta(days=1)),
            "end": iso(utc_now() + timedelta(days=2)), "replacements": []}
    assert client.put(f"/api/rotations/imported-shifts/{shift.id}", headers=admin_headers, json=body).status_code == 200
    assert get_current_oncall_user(shift.rotation) is None


def test_current_unknown_person_keeps_cache_and_requests_full_refresh(source, fetched, monkeypatch):
    service.run(source.id)
    rows = [{"id": key, "status": "active", "user_id": "u1", "valid_until": iso(utc_now() + timedelta(minutes=2))}
            for key in ("s1", "s2")]
    monkeypatch.setattr(service, "fetch_current", lambda *_args: rows)
    service.refresh_current(source.id)
    previous = list(Current.select().dicts())
    rows[1]["user_id"] = "new-person"
    with pytest.raises(SyncError, match="new person"):
        service.refresh_current(source.id)
    assert list(Current.select().dicts()) == previous
    assert Source.get_by_id(source.id).next_run_at <= utc_now()


@pytest.mark.parametrize("failure", ["unknown_status", "timeout"])
def test_current_failure_preserves_full_sync_schedule(source, fetched, monkeypatch, failure):
    """A persistent current-duty error must not cause repeated full imports."""
    now = utc_now()
    clock = [now]
    monkeypatch.setattr(service, "utc_now", lambda: clock[0])
    source.enabled = True
    source.save()
    service.run(source.id)
    scheduled = Source.get_by_id(source.id).next_run_at
    rows = [{"scheduleUuid": key, "status": "active", "currentEmployeeUuid": "u1"}
            for key in ("s1", "s2")]
    monkeypatch.setattr(ApiClient, "records", lambda *_args: rows)
    assert service.process_due_current() == 1
    previous = list(Current.select().dicts())

    if failure == "unknown_status":
        rows[0]["status"] = "unknown_status"
    else:
        def fail(*_args):
            raise SyncApiError("current: API request timed out", status_code=504)
        monkeypatch.setattr(ApiClient, "records", fail)

    for seconds in (60, 65, 75, 90):
        clock[0] = now + timedelta(seconds=seconds)
        assert service.process_due_current() == 0
        assert service.process_due_sources() == 0
        updated = Source.get_by_id(source.id)
        assert updated.next_run_at == scheduled
        assert updated.last_success_at == now
        assert updated.current_error
        assert updated.lease is None
        assert updated.current_lease is None
        if failure == "timeout":
            assert list(Current.select().dicts()) == previous
        else:
            assert not Current.select().where(Current.rotation == binding(source, "rotation", "s1").local_id).exists()
            healthy = Current.get(Current.rotation == binding(source, "rotation", "s2").local_id)
            assert healthy.status == "active"
            assert healthy.observed_at == now + timedelta(seconds=60)

    clock[0] = scheduled
    assert service.process_due_sources() == 1
    assert service.process_due_sources() == 0
    assert Source.get_by_id(source.id).last_success_at == scheduled


def test_unresolved_current_person_does_not_loop_full_imports(
    source, fetched, monkeypatch, rollback_resets_cursors,
):
    """Request one early import for a new person, then keep the normal interval."""
    now = utc_now()
    clock = [now]
    monkeypatch.setattr(service, "utc_now", lambda: clock[0])
    source.enabled = True
    source.save()
    service.run(source.id)
    rows = [{"id": key, "status": "active", "user_id": "new-person"}
            for key in ("s1", "s2")]
    monkeypatch.setattr(service, "fetch_current", lambda *_args: rows)

    assert service.process_due_current() == 0
    assert service.process_due_sources() == 1
    scheduled = Source.get_by_id(source.id).next_run_at
    for seconds in (5, 20, 35):
        clock[0] = now + timedelta(seconds=seconds)
        assert service.process_due_current() == 0
        assert service.process_due_sources() == 0
        assert Source.get_by_id(source.id).next_run_at == scheduled

    def timeout(*_args):
        raise SyncApiError("current: API request timed out", status_code=504)

    # Alternating errors must not reset the protection against import loops.
    monkeypatch.setattr(service, "fetch_current", timeout)
    clock[0] = Source.get_by_id(source.id).next_current_at
    assert service.process_due_current() == 0
    monkeypatch.setattr(service, "fetch_current", lambda *_args: rows)
    clock[0] = Source.get_by_id(source.id).next_current_at
    assert service.process_due_current() == 0
    assert service.process_due_sources() == 0

    # Recovery permits a later genuinely new person to request an early import.
    clock[0] = Source.get_by_id(source.id).next_current_at
    for row in rows:
        row["user_id"] = "u1"
    assert service.process_due_current() == 1
    assert Source.get_by_id(source.id).current_error is None
    clock[0] = Source.get_by_id(source.id).next_current_at
    rows[0]["user_id"] = "another-new-person"
    assert service.process_due_current() == 0
    assert service.process_due_sources() == 1


@pytest.mark.parametrize("mode", ["current", "run", "preview"])
def test_scheduler_continues_after_one_source_rolls_back(
    source, fetched, monkeypatch, rollback_resets_cursors, mode,
):
    second = Source.create(name="Second source", group=create_group(), created_by=source.created_by,
                           config=source.config, headers_encrypted=encrypt_json({}))
    service.run(source.id)
    service.run(second.id)
    now = utc_now()
    monkeypatch.setattr(service, "utc_now", lambda: now)
    Source.update(enabled=True, next_run_at=now, next_current_at=now,
                  pending_mode="preview" if mode == "preview" else None).where(
        Source.id.in_([source.id, second.id]),
    ).execute()
    monkeypatch.setattr(service, "fetch_current", lambda _client, ids: [
        {"id": key, "status": "active", "user_id": "u1"} for key in ids
    ])
    locked_source = service.locked_source
    attempted = []

    def fail_first_source(source_id, *args, **kwargs):
        locked = locked_source(source_id, *args, **kwargs)
        attempted.append(source_id)
        if source_id == source.id:
            Source.update(name="Must roll back").where(Source.id == source_id).execute()
            raise SyncError("Injected source failure")
        return locked

    monkeypatch.setattr(service, "locked_source", fail_first_source)
    process = service.process_due_current if mode == "current" else service.process_due_sources
    assert process() == (0 if mode == "preview" else 1)
    assert set(attempted) == {source.id, second.id}
    failed = Source.get_by_id(source.id)
    healthy = Source.get_by_id(second.id)
    assert failed.name == source.name
    assert (failed.current_error if mode == "current" else failed.last_error) == "Injected source failure"
    assert failed.lease is None and failed.current_lease is None
    assert healthy.lease is None and healthy.current_lease is None
    if mode == "current":
        assert healthy.last_current_at == now
        assert Current.select().where(Current.source == healthy.id).count() == 2
    elif mode == "preview":
        assert healthy.preview_token
        assert healthy.pending_mode is None
    else:
        assert healthy.last_success_at == now
        assert healthy.next_run_at > now


def test_concurrent_workers_only_one_claims_source(source, db):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    barrier = Barrier(2)
    def worker():
        with db.connection_context():
            barrier.wait(timeout=10)
            try:
                return service.claim(source.id)
            except SyncBusy:
                return None
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: worker(), range(2)))
    assert sum(value is not None for value in results) == 1
    assert Source.get_by_id(source.id).lease in results


def test_concurrent_sources_deduplicate_shared_email(source, snapshot, monkeypatch, db):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    second = Source.create(name="Other group", group=create_group(), created_by=source.created_by,
                           config=source.config, headers_encrypted=encrypt_json({}))
    barrier = Barrier(2)
    def fetch(_client):
        barrier.wait(timeout=10)
        return copy.deepcopy(snapshot)
    monkeypatch.setattr(service, "fetch_snapshot", fetch)
    def worker(source_id):
        with db.connection_context():
            return service.run(source_id)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(worker, [source.id, second.id]))
    assert len(results) == 2
    assert User.select().where(User.email == "first@example.com").count() == 1
    assert Team.select().count() == 2
    assert binding(source, "user", "u1").local_id == binding(second, "user", "u1").local_id


def test_queue_rejects_non_object_and_shift_missing_returns_404(client, admin_headers, source):
    assert client.post(f"{URL}/{source.id}/preview", headers=admin_headers, json=[1]).status_code == 400
    assert client.delete("/api/rotations/imported-shifts/999999", headers=admin_headers).status_code == 404


def test_api_retries_transient_failure_but_not_authorization(monkeypatch):
    calls = []
    def transport(*_args, **_kwargs):
        calls.append(True)
        return (503, {}, b"temporary") if len(calls) < 3 else (200, {}, b'{"teams": []}')
    monkeypatch.setattr(client_module, "_request_once", transport)
    monkeypatch.setattr(client_module.time, "sleep", lambda _delay: None)
    assert ApiClient(SyncConfig.model_validate(org_service_preset()), {}).records("teams", {}) == []
    assert len(calls) == 3
    calls.clear()
    def forbidden(*_args, **_kwargs):
        calls.append(True)
        return 401, {}, b"private"
    monkeypatch.setattr(client_module, "_request_once", forbidden)
    with pytest.raises(SyncError, match="401"):
        ApiClient(SyncConfig.model_validate(org_service_preset()), {}).records("teams", {})
    assert len(calls) == 1


def test_preview_plan_does_not_depend_on_worker_iteration_order():
    changes = [{"kind": "team_member", "external_id": "b", "action": "create"},
               {"kind": "team_member", "external_id": "a", "action": "create"}]
    assert service.digest(changes) == service.digest(list(reversed(changes)))

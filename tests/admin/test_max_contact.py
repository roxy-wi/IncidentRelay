"""Administrative MAX contact management without weakening self-service identity checks."""

import json
import os
import shutil
import threading
from pathlib import Path

import pytest
from pydantic import ValidationError
from werkzeug.serving import make_server

from app.api.schemas.users import GroupUserCreateSchema, UserCreateSchema, UserUpdateSchema
from app.i18n import SUPPORTED_LOCALES
from app.login import create_access_token
from app.modules.db.models import AuditLog, User
from app.notifiers.max.updates import _consume_link_token, create_link_token
from app.settings import Config
from tests.factories import create_group, create_user

ROOT = Path(__file__).resolve().parents[2]


def test_admin_can_create_user_with_max_contact(client, admin_headers):
    response = client.post("/api/admin/users", headers=admin_headers, json={
        "username": "max-contact", "password": "password-123", "max_user_id": "123456789",
    })
    assert response.status_code == 201
    assert response.json["max_user_id"] == "123456789"
    assert User.get_by_id(response.json["id"]).max_user_id == "123456789"
    user = User.get_by_id(response.json["id"])
    token, _ = create_access_token(user)
    profile = client.get("/api/profile", headers={"Authorization": f"Bearer {token}"})
    assert profile.json["max_user_id"] == "123456789"


def test_admin_can_assign_and_clear_max_contact_and_revoke_pending_codes(client, admin_headers):
    user = create_user()
    code = create_link_token(user)
    response = client.put(f"/api/admin/users/{user.id}", headers=admin_headers, json={
        "username": user.username, "max_user_id": "987654321",
    })
    assert response.status_code == 200
    assert response.json["max_user_id"] == "987654321"
    assert User.get_by_id(user.id).max_link_token_hash is None
    assert not _consume_link_token(code, 888)
    code = create_link_token(user)
    response = client.put(f"/api/admin/users/{user.id}", headers=admin_headers, json={
        "username": user.username, "max_user_id": None,
    })
    assert response.status_code == 200
    assert response.json["max_user_id"] is None
    assert not _consume_link_token(code, 888)


def test_unrelated_admin_update_preserves_max_identity_and_pending_code(client, admin_headers):
    user = create_user()
    user.max_user_verified = True
    user.max_user_id = "12345"
    user.save()
    create_link_token(user)
    expected_hash = User.get_by_id(user.id).max_link_token_hash
    response = client.put(f"/api/admin/users/{user.id}", headers=admin_headers, json={
        "username": user.username, "display_name": "Updated name",
    })
    assert response.status_code == 200
    assert response.json["max_user_id"] == "12345"
    assert User.get_by_id(user.id).max_link_token_hash == expected_hash


def test_duplicate_max_contact_conflicts_without_partial_updates(client, admin_headers):
    first = create_user()
    first.max_user_verified = True
    first.max_user_id = "12345"
    first.save()
    second = create_user()
    second.max_user_id = "67890"
    second.save()
    create_link_token(second)
    expected_hash = User.get_by_id(second.id).max_link_token_hash
    assert client.post("/api/admin/users", headers=admin_headers, json={
        "username": "duplicate-max", "max_user_id": "12345",
    }).status_code == 409
    assert client.put(f"/api/admin/users/{second.id}", headers=admin_headers, json={
        "username": second.username, "max_user_id": "12345",
    }).status_code == 409
    assert User.get_by_id(second.id).max_user_id == "67890"
    assert User.get_by_id(second.id).max_link_token_hash == expected_hash


def test_full_admin_put_does_not_verify_legacy_delivery_address(client, admin_headers):
    user = create_user()
    User.update(max_user_id="12345").where(User.id == user.id).execute()
    code = create_link_token(user)
    response = client.put(f"/api/admin/users/{user.id}", headers=admin_headers, json={
        "username": user.username, "display_name": "Updated", "max_user_id": "12345",
    })
    assert response.status_code == 200
    assert response.json["max_user_verified"] is False
    assert _consume_link_token(code, "12345")


def test_non_admin_cannot_assign_arbitrary_max_identity(client):
    group = create_group()
    user = create_user(group=group, group_role="user_admin")
    token, _ = create_access_token(user)
    headers = {"Authorization": f"Bearer {token}"}
    assert client.put(f"/api/admin/users/{user.id}", headers=headers, json={
        "username": user.username, "max_user_id": "12345",
    }).status_code == 403
    assert client.post(f"/api/groups/{group.id}/users", headers=headers, json={
        "username": "group-max", "password": "password-123", "max_user_id": "12345",
    }).status_code == 400
    assert client.put("/api/profile", headers=headers, json={"max_user_id": "12345"}).status_code == 400
    assert User.get_by_id(user.id).max_user_id is None


def test_admin_link_command_targets_selected_user_not_admin(client, admin_headers, admin_user):
    target = create_user()
    create_link_token(admin_user)
    admin_hash = User.get_by_id(admin_user.id).max_link_token_hash
    response = client.post(f"/api/admin/users/{target.id}/max-link", headers=admin_headers)
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    assert response.json["expires_in"] == 600
    command = response.json["command"]
    assert command.startswith("/link ")
    assert User.get_by_id(admin_user.id).max_link_token_hash == admin_hash
    assert _consume_link_token(command.removeprefix("/link "), "12345")
    assert User.get_by_id(target.id).max_user_id == "12345"
    assert User.get_by_id(admin_user.id).max_user_id is None
    audit = AuditLog.get(AuditLog.action == "user.max.link_code.create")
    assert audit.object_id == target.id
    assert audit.user_id == admin_user.id
    assert command.removeprefix("/link ") not in str(list(AuditLog.select().dicts()))


def test_admin_unlink_clears_selected_user_and_codes_only(client, admin_headers, admin_user):
    target = create_user()
    target.max_user_id = "12345"
    target.save()
    admin_user.max_user_id = "67890"
    admin_user.save()
    code = create_link_token(target)
    response = client.delete(f"/api/admin/users/{target.id}/max-link", headers=admin_headers)
    assert response.status_code == 200
    assert User.get_by_id(target.id).max_user_id is None
    assert User.get_by_id(target.id).max_link_token_hash is None
    assert not _consume_link_token(code, 12345)
    assert User.get_by_id(admin_user.id).max_user_id == "67890"
    audit = AuditLog.get(AuditLog.action == "user.max.unlink")
    assert audit.object_id == target.id
    assert audit.user_id == admin_user.id


@pytest.mark.parametrize("method", ["POST", "DELETE"])
def test_non_admin_cannot_manage_other_users_max_link(client, method):
    actor = create_user()
    target = create_user()
    token, _ = create_access_token(actor)
    response = client.open(f"/api/admin/users/{target.id}/max-link", method=method,
                           headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 403
    assert User.get_by_id(target.id).max_link_token_hash is None


@pytest.mark.parametrize("scope,status", [("users:read", 403), ("profile:write", 403), ("users:write", 200)])
def test_admin_link_endpoint_requires_users_write_scope(client, admin_headers, scope, status):
    target = create_user()
    token = client.post("/api/profile/tokens", headers=admin_headers, json={
        "name": "max-user-link", "scopes": [scope],
    }).json["token"]
    response = client.post(f"/api/admin/users/{target.id}/max-link",
                           headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == status


def test_admin_link_rejects_inactive_or_missing_user(client, admin_headers):
    target = create_user(active=False)
    assert client.post(f"/api/admin/users/{target.id}/max-link", headers=admin_headers).status_code == 400
    assert client.delete(f"/api/admin/users/{target.id}/max-link", headers=admin_headers).status_code == 200
    assert client.post("/api/admin/users/999999/max-link", headers=admin_headers).status_code == 404


@pytest.mark.parametrize("value", ["0", "-1", "abc", "", "1" * 20, 12345])
def test_admin_max_contact_requires_positive_numeric_string(value):
    for schema in (UserCreateSchema, UserUpdateSchema):
        with pytest.raises(ValidationError):
            schema(username="max-contact", max_user_id=value)
    with pytest.raises(ValidationError):
        GroupUserCreateSchema(username="max-contact", password="password-123", max_user_id="12345")


def test_max_contact_admin_ui_and_api_docs(client, admin_headers):
    from app.api.openapi.endpoints.users import USER_CREATE_SCHEMA, USER_UPDATE_SCHEMA, paths
    page = client.get("/admin/users", headers=admin_headers).get_data(as_text=True)
    assert 'id="admin-user-max"' in page
    for action in ("link", "check", "unlink"):
        assert f'id="admin-user-max-{action}"' in page
    for locale in SUPPORTED_LOCALES:
        catalog = json.loads((ROOT / f"app/static/i18n/{locale}/users.json").read_text())
        assert catalog["users.form.max"]
        for key in ("users.max.check", "users.max.help", "users.max.linked", "users.max.not_linked"):
            assert catalog[key]
    assert "max_user_id" in USER_CREATE_SCHEMA["properties"]
    assert "max_user_id" in USER_UPDATE_SCHEMA["properties"]
    assert paths()["/api/admin/users/{user_id}/max-link"]["post"]["tags"] == ["users"]


@pytest.mark.skipif(
    os.environ.get("INCIDENTRELAY_BROWSER_TESTS") != "1",
    reason="Enable browser tests and install Python playwright with Chrome",
)
def test_admin_edits_max_contact_in_browser(app, admin_headers):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = shutil.which("google-chrome") or shutil.which("chromium")
    if not chrome:
        pytest.skip("Chrome/Chromium is not installed")
    server = make_server("127.0.0.1", 0, app, threaded=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{server.server_port}"
    try:
        with playwright.sync_playwright() as browser_driver:
            browser = browser_driver.chromium.launch(
                executable_path=chrome, headless=True, args=["--no-sandbox"],
            )
            try:
                context = browser.new_context(service_workers="block")
                context.add_cookies([{
                    "name": Config.JWT_COOKIE_NAME,
                    "value": admin_headers["Authorization"].removeprefix("Bearer "),
                    "url": base_url,
                }])
                page = context.new_page()
                page.goto(base_url + "/admin/users")
                page.wait_for_function("typeof currentUser !== 'undefined' && currentUser && currentUser.is_admin")
                page.click("#new-admin-user")
                page.locator("#admin-user-max").wait_for(state="visible")
                assert not page.locator("#admin-user-max-actions").is_visible()
                assert page.locator("#admin-user-max").is_editable()
                page.fill("#admin-user-username", "max-browser-contact")
                page.fill("#admin-user-password", "password-123")
                page.fill("#admin-user-max", "123456789")
                with page.expect_response(lambda response:
                    response.url.endswith("/api/admin/users") and response.request.method == "POST"
                ) as created:
                    page.click("#admin-save-user")
                assert created.value.status == 201
                user = created.value.json()
                assert user["max_user_id"] == "123456789"
                page.locator("#admin-user-modal").wait_for(state="hidden")
                page.evaluate("(user) => openExistingAdminUserModal(user)", user)
                assert page.locator("#admin-user-max").input_value() == "123456789"
                page.fill("#admin-user-max", "987654321")
                with page.expect_response(lambda response:
                    response.url.endswith(f"/api/admin/users/{user['id']}") and response.request.method == "PUT"
                ) as updated:
                    page.click("#admin-save-user")
                assert updated.value.status == 200
                assert updated.value.json()["max_user_id"] == "987654321"
                user = updated.value.json()
                page.locator("#admin-user-modal").wait_for(state="hidden")
                page.evaluate("(user) => openExistingAdminUserModal(user)", user)
                assert page.locator("#admin-user-max-actions").is_visible()
                page.fill("#admin-user-display", "Unsaved display name")
                assert not page.evaluate("Object.hasOwn(collectAdminUserPayload(), 'max_user_id')")
                with page.expect_response(lambda response:
                    response.url.endswith(f"/api/admin/users/{user['id']}/max-link") and response.request.method == "POST"
                ) as link:
                    page.click("#admin-user-max-link")
                command = link.value.json()["command"]
                page.wait_for_function("(command) => document.getElementById('admin-user-max-command').textContent === command", arg=command)
                with page.expect_response(lambda response:
                    response.url.endswith(f"/api/admin/users/{user['id']}") and response.request.method == "GET"
                ):
                    page.click("#admin-user-max-check")
                page.wait_for_function("document.getElementById('admin-user-max-status').textContent.includes('987654321')")
                assert page.locator("#admin-user-max-command").text_content() == command
                assert _consume_link_token(command.removeprefix("/link "), "112233")
                with page.expect_response(lambda response:
                    response.url.endswith(f"/api/admin/users/{user['id']}") and response.request.method == "GET"
                ):
                    page.click("#admin-user-max-check")
                page.wait_for_function("document.getElementById('admin-user-max').value === '112233'")
                assert page.locator("#admin-user-display").input_value() == "Unsaved display name"
                assert not page.evaluate("Object.hasOwn(collectAdminUserPayload(), 'max_user_id')")
                assert page.locator("#admin-user-max-command").text_content() == ""
                with page.expect_response(lambda response:
                    response.url.endswith(f"/api/admin/users/{user['id']}/max-link") and response.request.method == "DELETE"
                ) as unlink:
                    page.click("#admin-user-max-unlink")
                assert unlink.value.status == 200
                page.wait_for_function("document.getElementById('admin-user-max').value === ''")
                assert User.get_by_id(user["id"]).max_user_id is None
                # A late result for a previous modal must never put its link
                # secret into another user's details.
                result = page.evaluate("""() => {
                    const originalPost = window.apiPost;
                    let pending;
                    window.apiPost = (url, data, success) => { pending = success; };
                    try {
                        runAdminUserMaxAction("link");
                        openExistingAdminUserModal({
                            id: 999999, username: "different-user", active: true,
                            max_user_id: "778899", groups: [], teams: []
                        });
                        pending({command: "/link wrong-user-secret"});
                        return {
                            command: $("#admin-user-max-command").text(),
                            id: $("#admin-user-max").val()
                        };
                    } finally {
                        window.apiPost = originalPost;
                    }
                }""")
                assert result == {"command": "", "id": "778899"}
            finally:
                browser.close()
    finally:
        server.shutdown()
        thread.join(timeout=5)

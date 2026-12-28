import json
import shutil
from importlib import import_module
from pathlib import Path

import pytest
from peewee import SqliteDatabase

from app.i18n import SUPPORTED_LOCALES
from app.migrations.introspection import column_exists
from app.login import create_access_token
from app.modules.db.models import Group, User, UserGroup
from tests.factories import create_group, create_user


def test_profile_updates_locale_and_theme(client, auth_headers, admin_user):
    response = client.put(
        "/api/profile",
        json={
            "locale": "ru-RU",
            "theme": "dark",
        },
        headers=auth_headers,
    )

    assert response.status_code == 200
    data = response.get_json()
    assert data["locale"] == "ru"
    assert data["theme"] == "dark"

    stored_user = User.get_by_id(admin_user.id)
    assert stored_user.locale == "ru"
    assert stored_user.theme == "dark"


def test_profile_updates_and_renders_chinese_locale(
    client,
    auth_headers,
    admin_user,
):
    update_response = client.put(
        "/api/profile",
        json={"locale": "zh-CN"},
        headers=auth_headers,
    )

    assert update_response.status_code == 200
    assert update_response.get_json()["locale"] == "zh"
    assert User.get_by_id(admin_user.id).locale == "zh"

    page_response = client.get("/profile", headers=auth_headers)

    assert page_response.status_code == 200
    html = page_response.get_data(as_text=True)
    assert '<html lang="zh"' in html
    assert "个人资料" in html


def test_profile_rejects_unsupported_locale_and_theme(client, auth_headers):
    locale_response = client.put(
        "/api/profile",
        json={"locale": "it"},
        headers=auth_headers,
    )
    theme_response = client.put(
        "/api/profile",
        json={"theme": "midnight"},
        headers=auth_headers,
    )

    assert locale_response.status_code == 400
    assert theme_response.status_code == 400


def test_authenticated_shell_uses_profile_preferences(
    client,
    auth_headers,
    admin_user,
):
    admin_user.locale = "ru"
    admin_user.theme = "dark"
    admin_user.save()

    response = client.get("/profile", headers=auth_headers)

    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert (
        '<html lang="ru" data-theme="dark" data-interface-style="classic" '
        'data-interface-density="normal">' in html
    )
    assert '/static/themes/journal/theme.css' not in html
    assert 'id="global-language-filter"' not in html
    assert 'id="profile-language"' in html
    assert 'id="profile-theme"' in html
    assert 'class="form-body profile-interface-fields"' in html
    assert '/static/css/theme_dark.css' in html
    assert 'js/core/theme.js' in html


def test_interface_style_is_independent_and_persists(client, auth_headers, admin_user):
    profile = "/api/profile"
    assert client.get(profile, headers=auth_headers).json["interface_style"] == "classic"
    response = client.put(profile, json={"interface_style": "journal"}, headers=auth_headers)
    assert response.status_code == 200
    assert response.json["theme"] == "system"
    assert User.get_by_id(admin_user.id).interface_style == "journal"

    client.put(profile, json={"theme": "dark"}, headers=auth_headers)
    html = client.get("/alerts", headers=auth_headers).get_data(as_text=True)
    assert 'data-theme="dark" data-interface-style="journal"' in html
    assert '<option value="journal" selected>' in html
    assert '/static/themes/journal/theme.css' in html
    assert client.get("/static/themes/journal/theme.css").status_code == 200
    docs = client.get("/docs", headers=auth_headers).get_data(as_text=True)
    assert 'data-interface-style="journal"' in docs
    assert '/static/themes/journal/theme.css' in docs

    invalid = client.put(profile, json={"interface_style": "unknown"}, headers=auth_headers)
    assert invalid.status_code == 400
    assert client.get(profile, headers=auth_headers).json["interface_style"] == "journal"
    reset = client.put(profile, json={"interface_style": None}, headers=auth_headers)
    assert reset.json["interface_style"] == "classic"
    assert reset.json["theme"] == "dark"


def test_saving_theme_scans_directory_once_per_request(app, client, auth_headers, monkeypatch):
    themes = Path(app.static_folder) / "themes"
    original_glob = Path.glob
    scans = []

    def count_scans(path, pattern):
        if path == themes and pattern == "*/theme.css":
            scans.append(path)
        return original_glob(path, pattern)

    monkeypatch.setattr(Path, "glob", count_scans)
    for count, style in enumerate(("journal", "classic"), start=1):
        response = client.put("/api/profile", json={"interface_style": style}, headers=auth_headers)
        assert response.status_code == 200
        assert response.json["interface_style"] == style
        assert len(scans) == count


def test_login_style_cookie_is_allowlisted_and_cannot_override_account(client, auth_headers):
    client.set_cookie("incidentrelay_appearance", "journal.dark")
    login = client.get("/login").get_data(as_text=True)
    assert 'data-theme="dark" data-interface-style="journal"' in login
    profile = client.get("/profile", headers=auth_headers).get_data(as_text=True)
    assert 'data-theme="system" data-interface-style="classic"' in profile
    client.set_cookie("incidentrelay_appearance", "unknown.invalid")
    login = client.get("/login").get_data(as_text=True)
    assert 'data-theme="system" data-interface-style="classic"' in login


def test_group_style_inheritance_switch_override_and_reset(client, auth_headers):
    profile = "/api/profile"
    fields = {"slug": "console-team", "name": "Console team"}
    created = client.post("/api/groups", headers=auth_headers, json={**fields, "default_interface_style": "console"})
    assert created.status_code == 201
    group_id = created.json["id"]
    group_url = f"/api/groups/{group_id}"

    def switch(group):
        response = client.post(profile + "/active-group", headers=auth_headers, json={"group_id": group})
        assert response.status_code == 200
        return response.json["interface_style"]

    assert switch(group_id) == "console"
    assert client.get(profile, headers=auth_headers).json["interface_style_override"] is None
    html = client.get("/alerts", headers=auth_headers).get_data(as_text=True)
    assert 'data-interface-style="console"' in html
    assert '/themes/console/theme.css?v=' in html
    assert switch(None) == "classic"
    assert switch(group_id) == "console"
    assert client.put(group_url, headers=auth_headers, json=fields).json["default_interface_style"] == "console"
    assert client.put(group_url, headers=auth_headers, json={**fields, "default_interface_style": "../bad"}).status_code == 400
    pinned = client.put(profile, headers=auth_headers, json={"interface_style": "classic"}).json
    assert pinned["interface_style"] == pinned["interface_style_override"] == "classic"
    changed = client.put(group_url, headers=auth_headers, json={**fields, "default_interface_style": "journal"})
    assert changed.status_code == 200
    assert client.get(profile, headers=auth_headers).json["interface_style"] == "classic"
    assert client.put(profile, headers=auth_headers, json={"interface_style": None}).json["interface_style"] == "journal"
    Group.update(default_interface_style="uninstalled").where(Group.id == group_id).execute()
    assert client.get(profile, headers=auth_headers).json["interface_style"] == "classic"
    assert client.put(group_url, headers=auth_headers, json={**fields, "default_interface_style": None}).json["default_interface_style"] is None


def test_group_style_requires_membership_and_group_write_access(client):
    group = create_group()
    group.default_interface_style = "console"
    group.save()
    viewer = create_user(group=group, group_role="viewer")
    headers = {"Authorization": f"Bearer {create_access_token(viewer)[0]}"}
    profile = "/api/profile"
    assert client.post(profile + "/active-group", headers=headers, json={"group_id": group.id}).json["interface_style"] == "console"
    response = client.put(f"/api/groups/{group.id}", headers=headers, json={
        "slug": group.slug, "name": group.name, "default_interface_style": "journal",
    })
    assert response.status_code == 403
    UserGroup.update(active=False).where(UserGroup.user == viewer.id).execute()
    assert client.get(profile, headers=headers).json["interface_style"] == "classic"


def test_installed_theme_is_discovered_by_profile_and_api(
    app, client, auth_headers, admin_user, tmp_path, monkeypatch, caplog,
):
    static = tmp_path / "static"
    themes = static / "themes"
    shutil.copytree(Path(app.static_folder) / "themes" / "classic", themes / "classic")
    monkeypatch.setattr(app, "static_folder", str(static))
    assert '<option value="brand"' not in client.get("/profile", headers=auth_headers).get_data(as_text=True)
    for name in ("brand", "paper-blue", "broken-label", "INVALID", "x" * 33):
        folder = themes / name
        folder.mkdir()
        (folder / "theme.css").write_text(":root { --md-primary: teal; }")
    (themes / "incomplete").mkdir()
    (themes / "broken-label" / "names.json").write_text("[")
    (themes / "brand" / "names.json").write_text(
        '{"en":"Brand & Co","ru":"Фирменная"}', encoding="utf-8",
    )
    profile = "/api/profile"
    saved = client.put(profile, headers=auth_headers, json={"locale": "ru", "interface_style": "brand"})
    assert saved.status_code == 200
    assert User.get_by_id(admin_user.id).interface_style == "brand"
    html = client.get("/profile", headers=auth_headers).get_data(as_text=True)
    assert '<option value="brand" selected>Фирменная</option>' in html
    assert '<option value="paper-blue">Paper blue</option>' in html
    assert '<option value="broken-label">Broken label</option>' in html
    assert "Ignoring theme labels" in caplog.text
    assert "/static/themes/brand/theme.css?v=" in html
    with client.get("/static/themes/brand/theme.css") as css:
        assert css.status_code == 200
        assert b"--md-primary: teal" in css.data
    spec = client.get("/api/openapi.json", headers=auth_headers).json["paths"][profile]
    choices = spec["put"]["requestBody"]["content"]["application/json"]["schema"]["properties"]
    assert choices["interface_style"]["enum"] == ["classic", "brand", "broken-label", "paper-blue", None]
    for unknown in ("INVALID", "incomplete", "x" * 33):
        assert client.put(profile, headers=auth_headers, json={"interface_style": unknown}).status_code == 400
    client.put(profile, headers=auth_headers, json={"locale": "fr"})
    html = client.get("/profile", headers=auth_headers).get_data(as_text=True)
    assert '<option value="brand" selected>Brand &amp; Co</option>' in html
    (themes / "brand" / "names.json").write_text('{"fr": "Marque"}')
    html = client.get("/profile", headers=auth_headers).get_data(as_text=True)
    assert '<option value="brand" selected>Marque</option>' in html

    # Replacing the stylesheet changes the browser cache key without a restart.
    old_url = next(line for line in html.splitlines() if "/static/themes/brand/theme.css?v=" in line)
    (themes / "brand" / "theme.css").write_text(":root { --md-primary: purple; }")
    html = client.get("/profile", headers=auth_headers).get_data(as_text=True)
    assert "/static/themes/brand/theme.css?v=" in html and old_url not in html

    # Removing a theme falls back without erasing the saved choice.
    (themes / "brand" / "theme.css").unlink()
    assert client.get(profile, headers=auth_headers).json["interface_style"] == "classic"
    assert User.get_by_id(admin_user.id).interface_style == "brand"
    assert client.put(profile, headers=auth_headers, json={"interface_style": "brand"}).status_code == 400


def test_interface_style_migration_preserves_existing_accounts(db):
    migration = import_module("app.migrations.20261209010000_user_interface_style")
    user = create_user(group=create_group())
    User.update(theme="dark").where(User.id == user.id).execute()
    with db.atomic() as tx:
        migration.downgrade()
        legacy_sqlite = isinstance(db, SqliteDatabase) and db.server_version < (3, 35, 0)
        assert column_exists(db, User._meta.table_name, "interface_style") == legacy_sqlite
        migration.upgrade()
        assert User.get_by_id(user.id).interface_style is None
        User.update(interface_style="journal").where(User.id == user.id).execute()
        migration.upgrade()
        stored = User.get_by_id(user.id)
        assert (stored.interface_style, stored.theme) == ("journal", "dark")
        assert UserGroup.select().where(UserGroup.user == user.id).exists()
        tx.rollback()


def test_legacy_sqlite_style_rollback_keeps_memberships(db, monkeypatch):
    if not isinstance(db, SqliteDatabase):
        pytest.skip("SQLite compatibility path")
    migration = import_module("app.migrations.20261209010000_user_interface_style")
    user = create_user(group=create_group())
    User.update(interface_style="journal", theme="light").where(User.id == user.id).execute()
    monkeypatch.setattr(db, "server_version", (3, 34, 1))
    migration.downgrade()
    migration.upgrade()
    stored = User.get_by_id(user.id)
    assert (stored.interface_style, stored.theme) == (None, "light")
    assert UserGroup.select().where(UserGroup.user == user.id).exists()


def test_group_style_migration_preserves_existing_groups(db):
    migration = import_module("app.migrations.20261210010000_group_interface_style")
    group = create_group()
    user = create_user(group=group)
    with db.atomic() as tx:
        migration.downgrade()
        migration.upgrade()
        assert Group.get_by_id(group.id).default_interface_style is None
        Group.update(default_interface_style="console").where(Group.id == group.id).execute()
        migration.upgrade()
        assert Group.get_by_id(group.id).default_interface_style == "console"
        assert UserGroup.select().where(UserGroup.group == group.id, UserGroup.user == user.id).exists()
        tx.rollback()


def test_dark_theme_uses_shared_material_tokens():
    material_css = Path("app/static/css/material.css").read_text(encoding="utf-8")
    dark_css = Path("app/static/themes/classic/theme.css").read_text(encoding="utf-8")

    assert "--surface: var(--md-surface)" in material_css
    assert "--text: var(--md-text)" in material_css
    assert "--card-background: var(--md-surface)" in material_css
    assert "--md-surface: #14213a" in dark_css
    assert "--md-input-bg: #0f172a" in dark_css
    assert "--md-code-bg: #020617" in dark_css

    # First-party page components consume shared tokens instead of being
    # re-declared one-by-one in the dark stylesheet.
    assert ".detail-item" not in dark_css
    assert ".event-item" not in dark_css
    assert ".alert-service-context" not in dark_css
    assert ".impact-path-node" not in dark_css


def test_density_is_a_personal_partial_preference(client, auth_headers, admin_user):
    url = "/api/profile"
    assert client.get(url, headers=auth_headers).json["interface_density"] == "normal"
    assert User.get_by_id(admin_user.id).interface_density is None

    response = client.put(url, headers=auth_headers, json={"interface_density": "compact"})
    assert response.status_code == 200
    assert response.json["interface_density"] == "compact"
    assert b'data-interface-density="compact"' in client.get("/alerts", headers=auth_headers).data
    assert b'data-interface-density="compact"' not in client.get("/login").data

    response = client.put(url, headers=auth_headers, json={"theme": "dark"})
    assert response.json["interface_density"] == "compact"
    for value in ("dense", "", 0, False):
        response = client.put(url, headers=auth_headers, json={"interface_density": value})
        assert response.status_code == 400
    assert User.get_by_id(admin_user.id).interface_density == "compact"

    response = client.put(url, headers=auth_headers, json={"interface_density": None})
    assert response.json["interface_density"] == "normal"
    stored = User.get_by_id(admin_user.id)
    assert (stored.interface_density, stored.theme) == (None, "dark")


@pytest.mark.parametrize("legacy", [False, True])
def test_density_migration_keeps_memberships_and_style(db, monkeypatch, legacy):
    if legacy and not isinstance(db, SqliteDatabase):
        pytest.skip("SQLite compatibility path")
    migration = import_module("app.migrations.20261221010000_user_interface_density")
    user = create_user(group=create_group())
    if legacy:
        monkeypatch.setattr(db, "server_version", (3, 34, 1))
    with db.atomic() as tx:
        User.update(interface_style="console", interface_density="compact").where(
            User.id == user.id
        ).execute()
        migration.downgrade()
        migration.downgrade()
        retained = isinstance(db, SqliteDatabase) and db.server_version < (3, 35, 0)
        assert column_exists(db, User._meta.table_name, "interface_density") == retained
        migration.upgrade()
        assert User.get_by_id(user.id).interface_density is None
        User.update(interface_density="compact").where(User.id == user.id).execute()
        migration.upgrade()
        stored = User.get_by_id(user.id)
        assert (stored.interface_style, stored.interface_density) == ("console", "compact")
        assert UserGroup.select().where(UserGroup.user == user.id).exists()
        tx.rollback()


def test_appearance_controls_have_localized_labels():
    for locale in SUPPORTED_LOCALES:
        folder = Path("app/static/i18n") / locale
        profile = json.loads((folder / "profile.json").read_text(encoding="utf-8"))
        alerts = json.loads((folder / "alerts.json").read_text(encoding="utf-8"))
        for key in ("fields.interface_density", "density.normal", "density.compact", "navigation", "user_menu"):
            assert profile[f"profile.{key}"].strip(), locale
        assert "{time}" in alerts["alerts.checked"]
        assert alerts["alerts.refresh_failed"].strip()

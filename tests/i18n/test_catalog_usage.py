"""Regression tests for the standalone translation checker."""

import json
from pathlib import Path

import pytest

from tools.check_i18n import check, check_usage, read_catalog


def write_catalog(app: Path, locale: str, entries: dict, name: str = "common.json") -> Path:
    """Create one catalog file without loading Flask or applying fallbacks."""
    path = app / "static" / "i18n" / locale / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(entries), encoding="utf-8")
    return path


def test_duplicate_in_one_json_object_is_not_overwritten(tmp_path):
    path = write_catalog(tmp_path, "en", {})
    path.write_text('{"common.close": "Close", "common.close": "Dismiss"}', encoding="utf-8")

    with pytest.raises(ValueError, match=r"common.json.*duplicate common.close"):
        read_catalog(path.parent)


def test_identical_cross_file_duplicate_reports_both_owners(tmp_path):
    entry = {"common.close": "Close"}
    write_catalog(tmp_path, "en", entry)
    path = write_catalog(tmp_path, "en", entry, "groups.json")

    with pytest.raises(ValueError, match=r"groups.json.*duplicate common.close.*common.json"):
        read_catalog(path.parent)


@pytest.mark.parametrize("data", ["[]", '{"a.b": 1}', '{"a.b": ""}', '{"a.b":'])
def test_invalid_catalog_reports_file(tmp_path, data):
    path = write_catalog(tmp_path, "en", {})
    path.write_text(data, encoding="utf-8")
    with pytest.raises(ValueError, match="common.json"):
        read_catalog(path.parent)


def test_catalog_mismatch_is_visible_before_fallback(tmp_path):
    write_catalog(tmp_path, "en", {"a.count": "{count}", "a.title": "Title"})
    write_catalog(tmp_path, "ru", {"a.count": "{number}", "a.extra": "Extra"})
    (tmp_path / "view.js").write_text('const labels = ["a.count", "a.title"]', encoding="utf-8")

    errors = check(tmp_path, set())
    assert len(errors) == 3
    assert any("missing a.title" in error for error in errors)
    assert any("unexpected a.extra" in error for error in errors)
    assert any("placeholders" in error and "a.count" in error for error in errors)


@pytest.mark.parametrize(
    ("filename", "source", "key", "unrelated"),
    [
        (
            "page.html",
            "{{ _('profile.density.' ~ density) }}",
            "profile.density.compact",
            "profile.density.old.help",
        ),
        ("page.html", "{{ _('ds.cmdb_' ~ kind) }}", "ds.cmdb_team", "ds.other"),
        (
            "page.html",
            "{{ _('changes.related_' ~ kind ~ '_help') }}",
            "changes.related_alert_help",
            "changes.related_alert_old",
        ),
        (
            "page.js",
            'i18n.t("status." + item.key + ".label")',
            "status.pending.label",
            "status.pending.old",
        ),
        (
            "pages.py",
            'translate(f"pwa.shortcut.{slug}.name")',
            "pwa.shortcut.alerts.name",
            "pwa.shortcut.alerts.disabled",
        ),
        (
            "health.js",
            "i18n.t(`oncall_health.issues.${code}.${field}`)",
            "oncall_health.issues.conflict.hint",
            "oncall_health.issues.conflict",
        ),
        (
            "router.js",
            'const pageKey = "pages." + page; i18n.t(pageKey + ".title")',
            "pages.alerts.title",
            "pages.alerts.obsolete",
        ),
        (
            "audit.js",
            'i18n.t("audit.action_labels." + action)',
            "audit.action_labels.role.create",
            "audit.other.create",
        ),
        (
            "rules.js",
            'const prefix = "orchestrations.participant."; i18n.t(prefix + result)',
            "orchestrations.participant.busy",
            "orchestrations.other.busy",
        ),
        (
            "services.js",
            'const names = {Reload: "common.reload"}',
            "common.reload",
            "common.load",
        ),
    ],
)
def test_dynamic_keys_and_maps_have_limited_scope(tmp_path, filename, source, key, unrelated):
    (tmp_path / filename).write_text(source, encoding="utf-8")
    errors = check_usage(tmp_path, {key, unrelated}, set())
    assert errors == [f"No translation reference found for {unrelated}"]


@pytest.mark.parametrize("function", ["_", "translate", "i18n.t"])
def test_missing_literal_call_includes_source_location(tmp_path, function):
    path = tmp_path / "view.html"
    path.write_text(f'\n{function}("missing.key", params)', encoding="utf-8")
    assert check_usage(tmp_path, set(), set()) == [f"{path}:2: missing translation missing.key"]


@pytest.mark.parametrize(
    ("source", "pattern"),
    [
        ('i18n.t("status." + status)', "status.*"),
        ('translate(f"pwa.shortcut.{slug}.name")', "pwa.shortcut.*.name"),
    ],
)
def test_missing_dynamic_family_and_commented_out_call(tmp_path, source, pattern):
    path = tmp_path / "view.js"
    path.write_text('// i18n.t("old.key")\n' + source, encoding="utf-8")
    assert check_usage(tmp_path, {"old.key"}, set()) == [
        f"{path}:2: missing translation {pattern}",
        "No translation reference found for old.key",
    ]


@pytest.mark.parametrize(
    ("filename", "opening", "closing"),
    [
        ("page.js", "/*", "*/"),
        ("page.ts", "/*", "*/"),
        ("page.html", "{#", "#}"),
        ("page.jinja", "{#", "#}"),
        ("page.jinja2", "{#-", "-#}"),
    ],
)
def test_block_comments_hide_only_their_contents(tmp_path, filename, opening, closing):
    path = tmp_path / filename
    path.write_text(
        f'i18n.t("before.key"); {opening}\n'
        'i18n.t("old.key"); i18n.t("missing.hidden");\n'
        'i18n.t("status." + status);\n'
        f'{closing} i18n.t("after.key");\n'
        'i18n.t("missing.visible");',
        encoding="utf-8",
    )
    keys = {"before.key", "after.key", "old.key", "status.pending"}
    assert check_usage(tmp_path, keys, set()) == [
        f"{path}:5: missing translation missing.visible",
        "No translation reference found for old.key",
        "No translation reference found for status.pending",
    ]


@pytest.mark.parametrize(
    ("filename", "source"),
    [
        ("view.js", '/* first */ i18n.t("live.key"); /* second */'),
        ("view.js", 'const url = "https://example.test/*"; i18n.t("live.key"); // */'),
        ("view.js", r'const url = /^https?:\/\//; i18n.t("live.key");'),
        ("view.ts", "const marker = `/*`; i18n.t('live.key'); const end = '*/';"),
        ("view.html", '{# first #} {{ _("live.key") }} {# second #}'),
        ("view.html", '<!-- note --> {{ _("live.key") }}'),
        ("view.html", '<!-- {{ _("live.key") }} -->'),
    ],
)
def test_comments_do_not_hide_live_lookups(tmp_path, filename, source):
    (tmp_path / filename).write_text(source, encoding="utf-8")
    assert check_usage(tmp_path, {"live.key"}, set()) == []


def test_jinja_lookups_in_multiline_html_comments_still_run(tmp_path):
    path = tmp_path / "view.html"
    path.write_text(
        '<!-- {{ _("first.key") }}\n'
        '{{ _("missing.key") }}\n'
        '--> {{ _("last.key") }}',
        encoding="utf-8",
    )
    assert check_usage(tmp_path, {"first.key", "last.key"}, set()) == [
        f"{path}:2: missing translation missing.key"
    ]


@pytest.mark.parametrize(
    ("filename", "source"),
    [
        ("view.js", 'const x = 1; // i18n.t("old.key")\ni18n.t("live.key")'),
        ("view.py", '    # translate("old.key")\ntranslate("live.key")'),
    ],
)
def test_line_comments_end_at_newline(tmp_path, filename, source):
    (tmp_path / filename).write_text(source, encoding="utf-8")
    assert check_usage(tmp_path, {"old.key", "live.key"}, set()) == [
        "No translation reference found for old.key"
    ]


def test_catalogs_do_not_count_as_usage_and_pending_list_is_exact(tmp_path):
    entries = {"old.key": "Legacy", "old.new": "Unused", "common.ok": "OK"}
    write_catalog(tmp_path, "en", entries)
    (tmp_path / "view.html").write_text("{{ _('common.ok') }}", encoding="utf-8")
    (tmp_path / "vendor.min.js").write_text('i18n.t("old.new")', encoding="utf-8")

    assert check(tmp_path, {"old.key"}) == ["No translation reference found for old.new"]
    errors = check(tmp_path, {"old.key", "old.new", "common.ok", "deleted.key"})
    assert len(errors) == 2
    assert any("common.ok" in error for error in errors)
    assert any("deleted.key" in error for error in errors)

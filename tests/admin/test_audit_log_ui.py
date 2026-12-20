import json
from pathlib import Path

from app.i18n import SUPPORTED_LOCALES


ROOT = Path(__file__).resolve().parents[2]


def test_audit_log_page_is_registered_in_admin_navigation():
    index = (ROOT / "app/templates/index.html").read_text(encoding="utf-8")
    routes = (ROOT / "app/static/js/core/state.js").read_text(encoding="utf-8")
    router = (ROOT / "app/static/js/core/router.js").read_text(encoding="utf-8")

    assert 'href="/admin/audit-log"' in index
    assert 'id="view-audit-log"' in index
    assert '"/admin/audit-log"' in routes
    assert "hasAuditLogAccess" in router
    assert ".menu-link-audit" in router


def test_audit_log_translations_exist_for_all_supported_locales():
    required_keys = {
        "nav.audit_log",
        "pages.audit-log.title",
        "audit.list.title",
        "audit.filters.group",
        "audit.table.action",
        "audit.details.payload",
        "audit.errors.access_denied",
    }

    actions = (
        "on_call_role.create", "on_call_role.update", "on_call_role.delete",
        "incident.participant_add", "incident.participant_remove",
    )

    for locale in SUPPORTED_LOCALES:
        path = ROOT / "app/static/i18n" / locale / "audit_logs.json"
        payload = json.loads(path.read_text(encoding="utf-8"))
        assert required_keys <= payload.keys()
        labels = {payload[f"audit.action_labels.{action}"].strip() for action in actions}
        assert len(labels) == len(actions), locale
        assert "" not in labels and labels.isdisjoint(actions), locale

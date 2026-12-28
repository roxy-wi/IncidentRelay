import json
from pathlib import Path
from typing import get_args
from urllib.parse import quote

from flask import (
    Blueprint,
    abort,
    current_app,
    make_response,
    redirect,
    render_template,
    request,
    send_from_directory,
)

from app.api.schemas.alerts import AlertClassification
from app.api.schemas.system_settings import settings_properties
from app.i18n import get_current_locale, translate
from app.login import normalize_auth_redirect_target
from app.middleware import load_jwt_user
from app.modules.db import incidents_repo
from app.modules.service_sli import DEFAULT_IMPACT_PRIORITY_SCOPE, IMPACT_SLI_TYPES, PRIORITY_VALUES
from app.services.rbac import can_read_audit_logs
from app.ui_preferences import interface_context


ADVANCED_SETTINGS = {
    name: field for name, field in settings_properties().items() if field["type"] == "integer"
}

pages_bp = Blueprint("pages", __name__)
pages_bp.app_context_processor(interface_context)


@pages_bp.route("/manifest.webmanifest")
def pwa_manifest():
    """Serve a locale-aware PWA manifest with the correct content type."""
    manifest_path = Path(current_app.static_folder) / "manifest.webmanifest"
    payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    locale = get_current_locale()

    payload["lang"] = locale
    payload["description"] = translate("pwa.manifest.description")

    shortcut_keys = ("alerts", "calendar", "services")
    for shortcut, shortcut_key in zip(
        payload.get("shortcuts", []),
        shortcut_keys,
        strict=False,
    ):
        shortcut["name"] = translate(f"pwa.shortcut.{shortcut_key}.name")
        shortcut["short_name"] = translate(
            f"pwa.shortcut.{shortcut_key}.short_name"
        )
        shortcut["description"] = translate(
            f"pwa.shortcut.{shortcut_key}.description"
        )

    screenshot_keys = ("desktop", "mobile")
    for screenshot, screenshot_key in zip(
        payload.get("screenshots", []),
        screenshot_keys,
        strict=False,
    ):
        screenshot["label"] = translate(
            f"pwa.screenshot.{screenshot_key}"
        )

    response = make_response(
        json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    )
    response.mimetype = "application/manifest+json"
    response.headers["Cache-Control"] = "no-cache"
    response.headers["Vary"] = "Cookie, Accept-Language"
    return response


@pages_bp.route("/service-worker.js")
def pwa_service_worker():
    """Serve service worker from app root so it can control the whole app."""
    response = make_response(
        send_from_directory(
            current_app.static_folder,
            "service-worker.js",
            mimetype="application/javascript",
        )
    )
    response.headers["Service-Worker-Allowed"] = "/"
    response.headers["Cache-Control"] = "no-cache"
    return response


@pages_bp.route("/")
@pages_bp.route("/alerts")
@pages_bp.route("/alerts/")
@pages_bp.route("/alerts/<int:alert_id>")
@pages_bp.route("/incidents")
@pages_bp.route("/incidents/")
@pages_bp.route("/incidents/<int:incident_id>")
@pages_bp.route("/changes")
@pages_bp.route("/changes/")
@pages_bp.route("/changes/<uuid:change_uid>")
@pages_bp.route("/rotations")
@pages_bp.route("/rotations/")
@pages_bp.route("/calendar")
@pages_bp.route("/calendar/")
@pages_bp.route("/routes")
@pages_bp.route("/routes/")
@pages_bp.route("/services")
@pages_bp.route("/services/")
@pages_bp.route("/business-services")
@pages_bp.route("/business-services/")
@pages_bp.route("/heartbeats")
@pages_bp.route("/heartbeats/")
@pages_bp.route("/maintenance-windows")
@pages_bp.route("/maintenance-windows/")
@pages_bp.route("/event-orchestration")
@pages_bp.route("/event-orchestration/")
@pages_bp.route("/escalation-policies")
@pages_bp.route("/escalation-policies/")
@pages_bp.route("/notification-policies")
@pages_bp.route("/notification-policies/")
@pages_bp.route("/matcher-presets")
@pages_bp.route("/matcher-presets/")
@pages_bp.route("/priority-policies")
@pages_bp.route("/priority-policies/")
@pages_bp.route("/channels")
@pages_bp.route("/channels/")
@pages_bp.route("/silences")
@pages_bp.route("/silences/")
@pages_bp.route("/teams")
@pages_bp.route("/teams/")
@pages_bp.route("/groups")
@pages_bp.route("/groups/")
@pages_bp.route("/profile")
@pages_bp.route("/profile/")
@pages_bp.route("/admin/users")
@pages_bp.route("/admin/users/")
@pages_bp.route("/admin/audit-log")
@pages_bp.route("/admin/audit-log/")
@pages_bp.route("/admin/sso")
@pages_bp.route("/admin/sso/")
@pages_bp.route("/admin/system-settings")
@pages_bp.route("/admin/system-settings/")
@pages_bp.route("/admin/change-integrations")
@pages_bp.route("/admin/change-integrations/")
@pages_bp.route("/admin/directory-sync")
@pages_bp.route("/admin/directory-sync/")
@pages_bp.route("/login")
def app_page(alert_id=None, incident_id=None, change_uid=None):
    """
    Render the frontend application for direct page URLs.
    """

    user = load_jwt_user()

    if request.path == "/login":
        if user:
            return redirect(normalize_auth_redirect_target(request.args.get("next")))
        return render_template("login_only.html")

    if not user:
        target = normalize_auth_redirect_target(request.full_path.rstrip("?"))
        return redirect(f"/login?next={quote(target, safe='')}")

    normalized_path = request.path.rstrip("/") or "/"

    admin_paths = ("/admin/users", "/groups", "/admin/sso", "/admin/system-settings")
    if normalized_path in admin_paths and not user.is_admin:
        abort(403)

    if normalized_path in {"/admin/change-integrations", "/admin/directory-sync"}:
        from app.services.change_intelligence.management import can_manage_integrations

        if not can_manage_integrations(user):
            abort(403)

    if normalized_path == "/admin/audit-log" and not can_read_audit_logs(user):
        abort(403)

    priorities = {priority.slug: priority.name for priority in incidents_repo.read_priority_catalog()}
    return render_template(
        "index.html",
        advanced_settings=ADVANCED_SETTINGS if user.is_admin else {},
        initial_page=request.path,
        open_p1_enabled="p1" in priorities,
        alert_priorities=priorities,
        initial_alert_id=alert_id,
        alert_classifications=get_args(AlertClassification),
        service_sli_rules={
            "priorities": PRIORITY_VALUES,
            "impact_types": IMPACT_SLI_TYPES,
            "default_impact_scope": DEFAULT_IMPACT_PRIORITY_SCOPE,
        },
    )

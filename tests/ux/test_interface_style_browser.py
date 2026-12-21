"""Verify that the profile controls the look of the full application."""

import json
import os
import shutil
import subprocess
import threading
from pathlib import Path

import pytest
from werkzeug.serving import make_server

from app.login import create_access_token
from tests.alerts.test_alert_resource_links import stored_alert_with_links  # noqa: F401


@pytest.mark.skipif(os.environ.get("INCIDENTRELAY_BROWSER_TESTS") != "1", reason="Enable browser tests")
def test_interface_style_in_browser(app, admin_user, stored_alert_with_links, tmp_path, monkeypatch):  # noqa: F811
    _, group = stored_alert_with_links
    static = tmp_path / "static"
    shutil.copytree(app.static_folder, static)
    theme = static / "themes" / "custom-ink"
    theme.mkdir()
    (theme / "theme.css").write_text(
        ":root { --md-text: #123456; --ir-alert-title-layout: expandable; }\n"
        ':root[data-color-scheme="dark"] { --md-text: #fedcba; }'
    )
    monkeypatch.setattr(app, "static_folder", str(static))
    with make_server("127.0.0.1", 0, app, threaded=True) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            fixture = {
                "baseUrl": f"http://127.0.0.1:{server.server_port}",
                "token": create_access_token(admin_user)[0],
                "groupId": group.id,
                "accessGroup": {"id": group.team.group_id, "name": group.team.group.name},
            }
            result = subprocess.run(
                [shutil.which("node") or "node", "tests/ux/interface_style.browser.js"],
                cwd=Path(__file__).resolve().parents[2],
                env={**os.environ, "INTERFACE_STYLE_FIXTURE": json.dumps(fixture)},
                capture_output=True, text=True, encoding="utf-8", timeout=150,
            )
            assert result.returncode == 0, result.stdout + result.stderr
        finally:
            server.shutdown()
            thread.join(timeout=5)

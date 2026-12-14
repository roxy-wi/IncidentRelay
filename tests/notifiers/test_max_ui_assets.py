"""MAX channel UI and upgrade/cache regressions."""

import hashlib
import json
import os
import re
import shutil
import threading
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from werkzeug.serving import make_server

from app.i18n import SUPPORTED_LOCALES
from app.settings import Config

ROOT = Path(__file__).resolve().parents[2]
MAX_UI_SCRIPTS = ("channels.js", "profile.js", "admin_users.js")


def test_max_channel_labels_exist_in_every_locale():
    required = {
        "channels.type.max", "channels.max.bot_token", "channels.max.chat_id",
        "channels.max.mode", "channels.max.webhook_secret",
        "channels.max.comments", "channels.max.comments_help",
    }
    for locale in SUPPORTED_LOCALES:
        catalog = json.loads((ROOT / f"app/static/i18n/{locale}/channels.json").read_text())
        assert catalog["channels.type.max"] == "MAX"
        assert all(catalog.get(key, "").strip() for key in required), locale


def test_max_page_serves_versioned_scripts_and_settings(client, admin_headers):
    response = client.get("/channels", headers=admin_headers)
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert 'data-channel-config="max"' in html
    assert 'id="cfg-max-bot-token"' in html
    assert 'id="cfg-max-chat-id"' in html
    assert 'id="cfg-max-comments"' in html
    assert 'id="cfg-max-actions"' not in html
    scripts = {
        urlsplit(src).path: urlsplit(src).query
        for src in re.findall(r'<script[^>]+src="([^"]+)"', html)
    }
    for name in MAX_UI_SCRIPTS:
        query = scripts[f"/static/js/pages/{name}"]
        assert parse_qs(query).get("v"), f"{name} can reuse a pre-MAX cached script"
    source = (ROOT / "app/static/js/pages/channels.js").read_bytes().replace(b"\r\n", b"\n")
    assert parse_qs(scripts["/static/js/pages/channels.js"])["v"] == [hashlib.sha256(source).hexdigest()[:12]]


@pytest.mark.skipif(
    os.environ.get("INCIDENTRELAY_BROWSER_TESTS") != "1",
    reason="Enable browser tests and install Python playwright with Chrome",
)
def test_max_settings_survive_pre_upgrade_service_worker_cache(app, admin_headers):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = shutil.which("google-chrome") or shutil.which("chromium")
    if not chrome:
        pytest.skip("Chrome/Chromium is not installed")
    server = make_server("127.0.0.1", 0, app, threaded=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{server.server_port}"
    script = (ROOT / "app/static/js/pages/channels.js").read_text()
    # Model the previous release: no MAX label or form-switching branch.
    old_script = script.replace('        max: "channels.type.max",\n', "").replace(
        '    if (type === "max") {\n'
        '        $(\'[data-channel-config="max"]\').show();\n'
        '        return;\n'
        '    }\n', "",
    )
    worker = (ROOT / "app/static/service-worker.js").read_text()
    version = re.search(r'const IR_PWA_VERSION = "([^"]+)"', worker).group(1)
    try:
        with playwright.sync_playwright() as browser_driver:
            browser = browser_driver.chromium.launch(
                executable_path=chrome, headless=True, args=["--no-sandbox"],
            )
            try:
                context = browser.new_context()
                context.add_cookies([{
                    "name": Config.JWT_COOKIE_NAME,
                    "value": admin_headers["Authorization"].removeprefix("Bearer "),
                    "url": base_url,
                }])
                page = context.new_page()
                page.goto(base_url + "/static/offline.html")
                page.evaluate("""async () => {
                    await navigator.serviceWorker.register("/service-worker.js");
                    await navigator.serviceWorker.ready;
                }""")
                page.wait_for_function("navigator.serviceWorker.controller !== null")
                page.evaluate("""async ({version, script}) => {
                    const cache = await caches.open(version + "-static");
                    await cache.put("/static/js/pages/channels.js", new Response(script, {
                        headers: {"Content-Type": "application/javascript"}
                    }));
                }""", {"version": version, "script": old_script})
                page.goto(base_url + "/channels")
                option = page.locator('#channel-type option[value="max"]')
                option.wait_for(state="attached")
                assert option.text_content() == "MAX"
                page.evaluate("""() => {
                    $("#channel-type").val("max").trigger("change");
                    openAppModal("#channel-form-modal");
                }""")
                page.locator("#cfg-max-bot-token").wait_for(state="visible")
                page.locator("#cfg-max-chat-id").wait_for(state="visible")
                page.fill("#cfg-max-bot-token", "test-token")
                page.fill("#cfg-max-chat-id", "-42")
                payload = page.evaluate("buildChannelConfig()")
                assert payload["bot_token"] == "test-token"
                assert payload["chat_id"] == "-42"
                assert payload["connection_mode"] == "polling"
                assert "actions_enabled" not in payload
                assert payload["comments_enabled"] is False
                page.evaluate("""() => {
                    const config = {...buildChannelConfig(), actions_enabled: false};
                    $("#channel-config-json").val(JSON.stringify(stripVisibleChannelConfig("max", config)));
                    fillChannelFields("max", config);
                }""")
                page.check("#cfg-max-comments")
                edited = page.evaluate("buildChannelConfig()")
                assert edited["comments_enabled"] is True
                assert edited["actions_enabled"] is False
                rendered = page.evaluate("""() => {
                    const item = renderAlertComment({
                        id: 123, body: "<script>alert(1)</script>",
                        source: "max", created_at: "2026-11-25T10:00:00Z",
                        user: {username: "max-responder"}
                    });
                    return {
                        text: item.find(".alert-comment-meta").text(),
                        body: item.find(".alert-comment-body").text(),
                        scripts: item.find("script").length,
                        fallback: renderAlertComment({
                            id: 124, source: "max", author_is_fallback: true,
                            body: "Unknown author", user: {username: "admin"}
                        }).find(".alert-comment-meta").text(),
                        fallbackLabel: i18n.t("alert_details.comments.max_unknown_author")
                    };
                }""")
                assert "MAX" in rendered["text"]
                assert rendered["body"] == "<script>alert(1)</script>"
                assert rendered["scripts"] == 0
                assert rendered["fallbackLabel"] != "alert_details.comments.max_unknown_author"
                assert rendered["fallbackLabel"] in rendered["fallback"]
            finally:
                browser.close()
    finally:
        server.shutdown()
        thread.join(timeout=5)

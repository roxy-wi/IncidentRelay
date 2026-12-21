from datetime import timedelta
import logging
from types import SimpleNamespace

import pytest
from gunicorn.config import Config

from app.modules.gunicorn_logger import WebhookSafeLogger
from app.modules.redaction import REDACTED, redact_string


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (
            "POST /api/integrations/webhook/route-secret?format=json HTTP/1.1",
            f"POST /api/integrations/webhook/{REDACTED}?format=json HTTP/1.1",
        ),
        (
            "password=release-secret",
            f"password={REDACTED}",
        ),
        (
            "new secret=do-not-log-this",
            f"new secret={REDACTED}",
        ),
        (
            "token: abc123",
            f"token: {REDACTED}",
        ),
        (
            "password=one&token=two",
            f"password={REDACTED}&token={REDACTED}",
        ),
        (
            'client_secret="quoted secret"',
            f"client_secret={REDACTED}",
        ),
    ],
)
def test_redact_string_hides_inline_secrets(value, expected):
    assert redact_string(value) == expected


def test_gunicorn_logs_mask_secret_url(tmp_path):
    cfg = Config()
    access_path = tmp_path / "access.log"
    error_path = tmp_path / "error.log"
    cfg.set("accesslog", str(access_path))
    cfg.set("errorlog", str(error_path))
    cfg.set("loglevel", "debug")
    logger = WebhookSafeLogger.__new__(WebhookSafeLogger)
    logger.access_log = logging.Logger("test.access")
    logger.error_log = logging.Logger("test.error")
    logger.setup(cfg)
    url = "/api/integrations/webhook/route-secret"
    environ = {
        "REQUEST_METHOD": "POST", "RAW_URI": url, "PATH_INFO": url,
        "SERVER_PROTOCOL": "HTTP/1.1", "HTTP_REFERER": f"https://example.org{url}",
    }
    logger.access(SimpleNamespace(status="200 OK", headers={}), {}, environ, timedelta())
    logger.debug("POST %s", url)
    try:
        raise ValueError(url)
    except ValueError:
        logger.exception("Error handling request %s", url)

    for path in (access_path, error_path):
        output = path.read_text()
        assert REDACTED in output
        assert "route-secret" not in output
    assert "Traceback" in error_path.read_text()

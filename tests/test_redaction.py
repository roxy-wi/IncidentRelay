from datetime import timedelta
from types import SimpleNamespace

import pytest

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


def test_gunicorn_access_log_masks_secret_url():
    url = "/api/integrations/webhook/route-secret"
    environ = {
        "REQUEST_METHOD": "POST", "RAW_URI": url, "PATH_INFO": url,
        "SERVER_PROTOCOL": "HTTP/1.1", "HTTP_REFERER": f"https://example.org{url}",
    }
    logger = WebhookSafeLogger.__new__(WebhookSafeLogger)
    atoms = logger.atoms(SimpleNamespace(status="200 OK", headers={}), {}, environ, timedelta())
    for key in ("r", "U", "f"):
        assert REDACTED in atoms[key]
        assert "route-secret" not in atoms[key]

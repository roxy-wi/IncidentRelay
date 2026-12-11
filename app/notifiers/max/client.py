"""Small fixed-origin MAX HTTP client; never expose tokens in errors or URLs."""

import hashlib
import json
import re
import time

import requests

from app.settings import Config
from app.modules.redaction import REDACTED, redact_secrets

API_URL = "https://platform-api2.max.ru"


def bot_key(token):
    return hashlib.sha256(token.encode()).hexdigest()


def _reserve_slots(key, destination):
    """Reserve bot and chat slots together across all application processes."""
    from app.modules.common import utc_now
    from app.modules.db import locks_repo
    from app.modules.db.models import AppLock
    from app.services.db_lock import acquire_db_lock, release_db_lock

    slots = [(f"max:api:{key}", 0.05)]
    if destination is not None:
        chat_key = hashlib.sha256(str(destination).encode()).hexdigest()
        slots.append((f"max:chat:{key}:{chat_key}", 0.51))
    gate = f"max:rate:{key}"
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        owner = acquire_db_lock(gate, ttl_seconds=5)
        if not owner:
            time.sleep(0.01)
            continue
        wait = 0
        try:
            now = utc_now()
            rows = AppLock.select().where(AppLock.name.in_([name for name, _ in slots]))
            wait = max([0, *((row.expires_at - now).total_seconds() for row in rows)])
            if wait <= 0:
                for name, interval in slots:
                    locks_repo.touch_lock(name, "max-rate-limit", interval)
                return
        finally:
            release_db_lock(gate, owner)
        time.sleep(min(wait, 0.1))
    raise MaxApiError(429, retry_after=1)


class MaxApiError(RuntimeError):
    def __init__(self, status_code=0, retry_after=60, *, cause=None, detail="", sensitive_value=None):
        self.status_code = status_code
        self.retry_after = min(300, max(1, retry_after))
        self.cause_type = type(cause).__name__ if cause is not None else None
        raw_detail = str(cause) if cause is not None else detail
        lowered = raw_detail.lower()
        self.certificate_verification_failed = (
            "certificate_verify_failed" in lowered or "certificate verify failed" in lowered
        )
        # Mask before truncating; a partial credential must not survive clipping.
        if sensitive_value:
            raw_detail = raw_detail.replace(sensitive_value, REDACTED)
        safe_detail = redact_secrets(raw_detail)
        safe_detail = re.sub(r"://[^/?#\s]*@", f"://{REDACTED}@", safe_detail)
        self.detail = safe_detail[:1000]
        message = "MAX API request failed"
        message += f" (status {status_code})" if status_code else " (no HTTP response)"
        if self.cause_type:
            message += f": {self.cause_type}"
        if self.detail:
            message += f": {self.detail}"
        super().__init__(message)

    @property
    def diagnostics(self):
        """Safe structured details for API responses, audits and worker logs."""
        return {
            "http_status": self.status_code or None,
            "underlying_exception": self.cause_type,
            "certificate_verification_failed": self.certificate_verification_failed,
            "detail": self.detail,
        }


class MaxResponseTooLarge(MaxApiError):
    """The response exceeded the client's bounded read limit."""


class MaxClient:
    def __init__(self, token):
        if not token:
            raise ValueError("MAX bot_token is missing")
        self.token = token
        self.key = bot_key(token)

    def request(self, method, path, *, params=None, body=None, timeout=5, destination=None):
        _reserve_slots(self.key, destination or (params or {}).get("chat_id") or (params or {}).get("user_id"))
        status_code = 0
        try:
            with requests.request(
                method, API_URL + path,
                headers={"Authorization": self.token},
                params=params, json=body, timeout=(5, timeout),
                allow_redirects=False, stream=True, verify=Config.MAX_CA_BUNDLE or True,
            ) as response:
                status_code = response.status_code
                if not 200 <= response.status_code < 300:
                    retry = response.headers.get("Retry-After", "60")
                    raise MaxApiError(response.status_code, int(retry) if retry.isdigit() else 60)
                content = bytearray()
                for chunk in response.iter_content(65536):
                    content.extend(chunk)
                    if len(content) > 1048576:
                        raise MaxResponseTooLarge(status_code, detail="Response exceeded the 1048576-byte size limit.")
                result = json.loads(content)
                if not isinstance(result, dict) or result.get("success") is False:
                    raise MaxApiError(status_code, detail="MAX API returned an unsuccessful or unexpected JSON response.")
                return result
        except (requests.RequestException, ValueError, OSError) as exc:
            # Keep the original type and sanitized explanation, but suppress
            # the raw exception chain, which may include credentials.
            raise MaxApiError(status_code, cause=exc, sensitive_value=self.token) from None

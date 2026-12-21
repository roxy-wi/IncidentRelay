"""Forward Yandex Monium notifications to an IncidentRelay webhook route."""

import hashlib
import json
import os
from http.client import HTTPSConnection
from urllib.parse import urlsplit


STATUS_MAPPING = {
    "ALARM": ("firing", "critical"),
    "WARN": ("firing", "warning"),
    "WARNING": ("firing", "warning"),
    "NO_DATA": ("firing", "warning"),
    "ERROR": ("firing", "critical"),
    "OK": ("resolved", "info"),
}


def _string_map(event, field):
    """Read an optional Monium map without losing sub-alert identity."""
    values = event.get(field)
    if values is None:
        return {}
    if not isinstance(values, dict) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in values.items()
    ):
        raise ValueError(f"{field} must be an object with string values")
    return values


def build_payload(event):
    """Translate a single Monium event into the generic webhook format."""
    if not isinstance(event, dict):
        raise ValueError("Expected a Monium event object")
    alert_id = event.get("alertId")
    if not isinstance(alert_id, str) or not alert_id.strip():
        raise ValueError("alertId is required")
    raw_status = event.get("alertStatus")
    if not isinstance(raw_status, str):
        raise ValueError("alertStatus is required")
    status = raw_status.strip().upper().replace(" ", "_")
    if status not in STATUS_MAPPING:
        raise ValueError("Missing or unsupported alertStatus")
    lifecycle, severity = STATUS_MAPPING[status]

    labels = _string_map(event, "labels")
    annotations = _string_map(event, "annotations")
    # Monium can leave folderId empty. The route token scopes the project.
    identity = json.dumps([alert_id, labels], sort_keys=True, separators=(",", ":"))
    fingerprint = hashlib.sha256(identity.encode("utf-8")).hexdigest()
    name = event.get("alertName")
    title = name.strip() if isinstance(name, str) else ""
    return {
        "external_id": alert_id,
        "fingerprint": f"monium:{fingerprint}",
        "status": lifecycle,
        "severity": severity,
        "title": (title or alert_id)[:255],
        "message": annotations.get("description") or annotations.get("summary") or "",
        "labels": labels,
        "details": {
            "alertStatus": status,
            "folderId": event.get("folderId"),
            "annotations": annotations,
        },
    }


def handler(event, context):
    """Deliver one event or raise so Cloud Functions can report and retry failure."""
    payload = build_payload(event)
    url = urlsplit(os.environ["INCIDENTRELAY_WEBHOOK_URL"])
    if (
        url.scheme != "https"
        or not url.hostname
        or not url.path
        or url.username is not None
        or url.query
        or url.fragment
    ):
        raise ValueError(
            "Set INCIDENTRELAY_WEBHOOK_URL to the full HTTPS webhook endpoint"
        )
    token = os.environ["INCIDENTRELAY_ROUTE_TOKEN"]
    if not token or not token.isascii() or not token.isprintable() or " " in token:
        raise ValueError("Invalid INCIDENTRELAY_ROUTE_TOKEN")

    connection = HTTPSConnection(url.hostname, port=url.port, timeout=10)
    try:
        connection.request(
            "POST",
            url.path,
            body=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
            },
        )
        with connection.getresponse() as response:
            if not 200 <= response.status < 300:
                raise RuntimeError(f"IncidentRelay returned HTTP {response.status}")
            return {"statusCode": response.status}
    finally:
        connection.close()

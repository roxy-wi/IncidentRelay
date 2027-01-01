"""Direct VictoriaMetrics notifications use an expiry instead of a status."""

import hashlib
import json
from datetime import datetime, timezone

from app.services.integrations.normalizers.alertmanager import normalize_alertmanager


def normalize_vmalert(payload):
    """Deduplicate by original labels, excluding annotations and derived links."""
    now = datetime.now(timezone.utc)
    alerts = normalize_alertmanager(payload)
    for alert in alerts:
        item = alert["payload"]
        identity = json.dumps(item["labels"], sort_keys=True, separators=(",", ":"))
        alert["source"] = "vmalert"
        alert["dedup_key"] = hashlib.sha256(identity.encode("ascii")).hexdigest()
        end = item.get("endsAt")
        expired = end and datetime.fromisoformat(end.replace("Z", "+00:00")) <= now
        alert["status"] = "resolved" if expired else "firing"
    return alerts

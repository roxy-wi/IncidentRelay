"""Compact legacy Service Impact JSON in bounded, restartable transactions."""

from collections import Counter

from peewee import fn

from app.db import database_proxy
from app.modules.db.models import ServiceImpactSnapshot, ServiceImpactSnapshotItem
from app.modules.db.transactions import lock_row, write_transaction
from app.services.service_catalog.impact_snapshots import _is_packed_item, _original_item, _pack_item, _same_json


def _json_bytes(field, value):
    return len(field.db_value(value).encode("utf-8"))


def _compact_snapshot(snapshot, *, apply, result):
    original = snapshot.payload
    if not isinstance(original, dict) or not isinstance(original.get("items"), list):
        return

    # Compare complete objects, including optional and unknown keys, before
    # discarding the historical copy. Preserve any independently stored data.
    stored_items = []
    for row in snapshot.items.order_by(ServiceImpactSnapshotItem.id):
        payload = _original_item(row)
        stored_items.append(payload)
        if not isinstance(row.payload, dict) or _is_packed_item(row.payload):
            continue
        packed = _pack_item(row, payload)
        field = ServiceImpactSnapshotItem.payload
        saved = _json_bytes(field, payload) - _json_bytes(field, packed)
        if saved > 0:
            result["rewritten_items"] += 1
            result["json_bytes_saved"] += saved
            if apply:
                row.payload = packed
                row.save(only=[field])

    data = dict(original)
    if _same_json(original["items"], stored_items):
        del data["items"]
    if "summary" in data and _same_json(data["summary"], (snapshot.summary or {}).get("impact_summary")):
        del data["summary"]
    if "filters" in data and _same_json(data["filters"], snapshot.filters):
        del data["filters"]
    if data != original:
        field = ServiceImpactSnapshot.payload
        result["rewritten_snapshots"] += 1
        result["json_bytes_saved"] += _json_bytes(field, original) - _json_bytes(field, data)
        if apply:
            snapshot.payload = data
            snapshot.save(only=[field])


def compact_service_impact_history(*, apply=False, after_id=0, limit=None):
    """Estimate or remove redundant JSON, preserving IDs, sample times and API payloads."""
    if after_id < 0 or (limit is not None and limit <= 0):
        raise ValueError("after-id must be nonnegative and limit must be positive")
    result = Counter(examined=0, rewritten_snapshots=0, rewritten_items=0, json_bytes_saved=0)
    last = after_id
    ceiling = ServiceImpactSnapshot.select(fn.MAX(ServiceImpactSnapshot.id)).scalar() or 0
    while last < ceiling and (limit is None or result["examined"] < limit):
        size = min(100, limit - result["examined"]) if limit is not None else 100
        batch = list(ServiceImpactSnapshot.select(ServiceImpactSnapshot.id).where(
            ServiceImpactSnapshot.id.between(last + 1, ceiling)
        ).order_by(ServiceImpactSnapshot.id).limit(size))
        if not batch:
            break
        for item in batch:
            with write_transaction() if apply else database_proxy.atomic():
                query = ServiceImpactSnapshot.select().where(ServiceImpactSnapshot.id == item.id)
                snapshot = lock_row(query) if apply else query.first()
                if snapshot:
                    _compact_snapshot(snapshot, apply=apply, result=result)
            result["examined"] += 1
            last = item.id
    return {"applied": apply, "last_id": last, **result}

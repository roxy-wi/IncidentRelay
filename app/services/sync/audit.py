"""Audit changes committed by directory and CMDB imports."""

from collections import Counter

from app.services.audit import record_audit


def audit_applied_changes(source, changes, *, scheduled):
    """Record one worker event for applied changes in the import transaction."""
    counts = Counter(
        (row["kind"], row["action"]) for row in changes if row["action"] != "skip"
    )
    if not counts:
        return

    ordered_counts = sorted(counts.items())
    breakdown = [
        {"kind": kind, "action": action, "count": count}
        for (kind, action), count in ordered_counts
    ]
    summary = ", ".join(
        f"{kind.replace('_', ' ')} ({action}): {count}"
        for (kind, action), count in ordered_counts
    )
    record_audit(
        "directory_sync.apply",
        object_type="directory_sync",
        object_id=source.id,
        group_id=source.group_id,
        transport="system",
        message=summary,
        data={
            **source.last_result,
            "changes": counts.total(),
            "breakdown": breakdown,
            "trigger": "scheduled" if scheduled else "manual",
        },
    )

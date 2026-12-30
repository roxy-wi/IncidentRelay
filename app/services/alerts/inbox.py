"""Read access and label suggestions for the alert inbox."""

import json
import math
from collections import Counter

from app.modules.alert_label_query import BARE, INVALID_VALUE, KEY, MAX_LENGTH
from app.modules.db import alerts_repo, teams_repo
from app.services.authorization import AccessDenied
from app.services.rbac import current_user, get_allowed_team_ids, require_team_read

SAMPLE_LIMIT = 200
SUGGESTION_LIMIT = 20


def readable_team_ids(team_id):
    """Check explicit team access or enumerate the caller's current inbox scope."""
    if team_id is not None:
        error = require_team_read(team_id)
        return ([] if error else [team_id]), error
    return get_allowed_team_ids(), None


def _searchable_value(key, value):
    """Preserve scalar text and omit conditions the label parser cannot accept."""
    if isinstance(value, bool):
        text = "true" if value else "false"
    elif isinstance(value, str):
        text = value
    elif isinstance(value, int) or (isinstance(value, float) and math.isfinite(value)):
        text = str(value)
    else:
        return None

    if len(key) + 1 + len(text) > MAX_LENGTH or INVALID_VALUE.search(text):
        return None
    if not BARE.fullmatch(text):
        quoted = json.dumps(text, ensure_ascii=False)
        if len(key) + 1 + len(quoted) > MAX_LENGTH:
            return None
    return text


def _rank_labels(documents, key, prefix):
    """Count once per child and break frequency ties by exact text."""
    counts = Counter()
    for labels in documents:
        if not isinstance(labels, dict):
            continue
        if key is not None:
            value = _searchable_value(key, labels.get(key))
            if value is not None and value.startswith(prefix):
                counts[value] += 1
            continue

        for name, value in labels.items():
            if not name.startswith(prefix) or not KEY.fullmatch(name):
                continue
            if _searchable_value(name, value) is not None:
                counts[name] += 1
    return sorted(counts, key=lambda item: (-counts[item], item))[:SUGGESTION_LIMIT]


def label_suggestions(*, team_id, service_ids, key, prefix):
    """Limit discovery to the active group, including for global administrators."""
    active_group_id = getattr(current_user(), "active_group_id", None)
    if team_id is not None and not teams_repo.active_team_exists(team_id, group_id=active_group_id):
        raise AccessDenied("Access to this team is denied")
    team_ids, error = readable_team_ids(team_id)
    if error:
        raise AccessDenied("Access to this team is denied")
    if not team_ids:
        return []

    documents = alerts_repo.recent_alert_labels(
        team_ids=team_ids, service_ids=service_ids, active_group_id=active_group_id, limit=SAMPLE_LIMIT,
    )
    return _rank_labels(documents, key, prefix)

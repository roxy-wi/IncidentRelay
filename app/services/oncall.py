from app.modules.db import rotations_repo, users_repo
from app.modules.common import as_utc_aware, as_utc_naive, utc_now
from app.modules.db.models import User
from app.services.calendar_service import build_rotation_calendar
from app.services.rotation_schedule import (
    layer_slot_index,
    layer_timezone,
)


def _to_layer_local(now, layer):
    return as_utc_aware(now).astimezone(layer_timezone(layer))


def _parse_hhmm(value):
    hour_raw, minute_raw = value.split(":", 1)
    return int(hour_raw), int(minute_raw)


def _minutes(value):
    hour, minute = _parse_hhmm(value)
    return hour * 60 + minute


def _restriction_matches(restriction, local_dt):
    start = _minutes(restriction.start_time)
    end = _minutes(restriction.end_time)
    current = local_dt.hour * 60 + local_dt.minute
    weekday = local_dt.weekday()

    if start == end:
        # 00:00-00:00 means full day.
        if restriction.weekday is None:
            return True
        return weekday == restriction.weekday

    if start < end:
        if restriction.weekday is not None and weekday != restriction.weekday:
            return False
        return start <= current < end

    # Overnight window, for example Monday 18:00-09:00.
    # It matches Monday evening and Tuesday morning.
    if restriction.weekday is None:
        return current >= start or current < end

    next_weekday = (restriction.weekday + 1) % 7

    return (
        weekday == restriction.weekday
        and current >= start
    ) or (
        weekday == next_weekday
        and current < end
    )


def is_layer_active_now(layer, now):
    if not layer.enabled or layer.deleted:
        return False

    restrictions = rotations_repo.list_rotation_layer_restrictions(layer.id)
    if not restrictions:
        return True

    local_dt = _to_layer_local(now, layer)

    return any(_restriction_matches(item, local_dt) for item in restrictions)


def get_scheduled_oncall_user_for_layer(layer, now=None):
    """Return scheduled user for one layer."""

    now = as_utc_naive(now or utc_now())

    members = rotations_repo.list_rotation_layer_members(
        layer.id,
        active_only=True,
        at=now,
        include_inactive_users=False,
    )
    if not members:
        return None

    slot = layer_slot_index(layer, now)
    if slot is None:
        return None

    return members[slot % len(members)].user


def get_active_rotation_layer(rotation, now=None):
    """Return highest-priority active layer for a rotation."""

    if not rotation or not rotation.enabled or rotation.deleted:
        return None

    now = as_utc_naive(now or utc_now())

    layers = rotations_repo.list_rotation_layers(
        rotation.id,
        enabled_only=True,
    )

    for layer in layers:
        if not is_layer_active_now(layer, now):
            continue

        if get_scheduled_oncall_user_for_layer(layer, now):
            return layer

    return None


def get_scheduled_oncall_user(rotation, now=None):
    """Return scheduled user from active rotation layer."""
    if not rotation or not rotation.enabled or rotation.deleted:
        return None

    now = as_utc_naive(now or utc_now())

    layer = get_active_rotation_layer(rotation, now)
    if not layer:
        from app.services.sync.directory.runtime import scheduled_user, source_for
        if source_for("rotation", rotation.id):
            return scheduled_user(rotation, now)
        return None

    return get_scheduled_oncall_user_for_layer(layer, now)


def get_current_oncall_user(rotation, now=None):
    """Return effective on-call user.

    Rotation override still wins over all layers.
    """
    if not rotation or not rotation.enabled or rotation.deleted:
        return None

    now = as_utc_naive(now or utc_now())

    override = rotations_repo.get_active_override(rotation.id, now)

    if override:
        return override.user

    from app.services.sync.directory.runtime import current_user, source_for
    source = source_for("rotation", rotation.id)
    if source and not get_active_rotation_layer(rotation, now):
        return current_user(rotation, source, now)

    return get_scheduled_oncall_user(rotation, now)


def current_coverage(rotations, at):
    """Keep schedule context for each duty, including simultaneous assignments."""
    coverage = {}
    for rotation in rotations:
        user = get_current_oncall_user(rotation, at)
        if user and user.active and not user.deleted:
            people = coverage.setdefault(rotation.on_call_role, {})
            people.setdefault(user.id, []).append(rotation)
    return coverage


def current_users_by_role(team_id, roles, at=None):
    """Resolve each requested duty at one instant across the team's active rotations."""
    slugs = set(roles)
    if not team_id or not slugs:
        return {slug: set() for slug in slugs}
    rotations = rotations_repo.list_rotations(team_id=team_id, enabled_only=True)
    coverage = current_coverage(
        (rotation for rotation in rotations if rotation.on_call_role in slugs),
        as_utc_naive(at or utc_now()),
    )
    return {slug: set(coverage.get(slug, {})) for slug in slugs}


def next_coverage(rotations, group_id, at, until):
    """Find all eligible people starting at the earliest boundary strictly after at."""
    candidates = []
    for rotation in rotations:
        for event in build_rotation_calendar(rotation, at, until, eligible_only=True):
            start = as_utc_naive(event["start"])
            if start > at and not event.get("unavailable"):
                candidates.append((start, event["user_id"], rotation))
    if not candidates:
        return None, {}
    ids = {user_id for _, user_id, _ in candidates}
    eligible = users_repo.build_users_by_group_ids_query([group_id]).where(User.id.in_(ids))
    active = {user.id for user in eligible}
    first = min((start for start, uid, _ in candidates if uid in active), default=None)
    people = {}
    for start, user_id, rotation in candidates:
        if start == first and user_id in active:
            people.setdefault(user_id, []).append(rotation)
    return first, people


def coverage_person(user, rotations):
    """Serialize a person once with every matching schedule."""
    return {
        "id": user.id, "username": user.username, "display_name": user.display_name,
        "rotations": [{"id": item.id, "name": item.name, "timezone": item.timezone}
                      for item in rotations],
    }


def get_next_rotation_user(rotation, current_user=None, now=None):
    """Return next user in the active layer."""

    if not rotation or not rotation.enabled or rotation.deleted:
        return None

    now = as_utc_naive(now or utc_now())

    layer = get_active_rotation_layer(rotation, now)
    if not layer:
        from app.services.sync.directory.runtime import next_scheduled_user, source_for
        if source_for("rotation", rotation.id):
            return next_scheduled_user(rotation, now, current_user)
        return None

    members = rotations_repo.list_rotation_layer_members(
        layer.id,
        active_only=True,
        at=now,
        include_inactive_users=False,
    )

    if not members:
        return None

    if not current_user:
        return members[0].user

    for index, member in enumerate(members):
        if member.user.id == current_user.id:
            return members[(index + 1) % len(members)].user

    return members[0].user

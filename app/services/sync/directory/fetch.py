"""Collect and validate a complete snapshot before changing any IR resources."""

from collections import Counter
from datetime import datetime, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from email_validator import EmailNotValidError, validate_email

from app.modules.common import utc_now
from app.services.sync.directory.config import SyncError, map_fields, path_value


def identity(value, label):
    """Require an opaque nonempty stable identity without truncation."""
    if not isinstance(value, (str, int)) or isinstance(value, bool):
        raise SyncError(f"{label}: a stable ID is required")
    value = str(value).strip()
    if not value or len(value) > 255:
        raise SyncError(f"{label}: ID must contain 1–255 characters")
    return value


def instant(value):
    """Require an explicit timezone and store normalized UTC timestamps."""
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            raise ValueError("Timezone missing")
        return parsed.astimezone(timezone.utc).replace(tzinfo=None)
    except (TypeError, AttributeError, ValueError) as error:
        raise SyncError("Mapped timestamps must be ISO 8601 with a timezone") from error


def iso(value):
    return value.isoformat() + "Z"


def window(config, now=None):
    now = now or utc_now()
    start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    month = start.month - 1 + config.horizon_months
    end = start.replace(year=start.year + month // 12, month=month % 12 + 1)
    return {"from": iso(start), "to": iso(end)}


def collection(data, definition):
    values = path_value(data, definition.path)
    if not isinstance(values, list) or not all(isinstance(item, dict) for item in values):
        raise SyncError(f"Collection {definition.path} is missing or is not an array")
    return [(item, map_fields(item, definition.fields)) for item in values]


def flag(value):
    if value is None:
        return False
    if not isinstance(value, bool):
        raise SyncError("Boolean mappings must resolve to JSON true or false")
    return value


def read_members(client, team, detail, source, context):
    """Use the duty roster for legacy teams without a backing source."""
    config = client.config
    responsible = None
    if config.responsible:
        contact = path_value(detail, config.responsible.path)
        if contact:
            responsible = map_fields(contact, config.responsible.fields)
    if config.member_source == "shifts":
        return [], responsible
    if config.member_source == "source" and (source.get("type") or source.get("id")):
        data = client.request("source_members", {
            **context, "source_type": identity(source.get("type"), "source type"),
            "source_id": identity(source.get("id"), "source team"),
        })
        result = path_value(data, config.operations["source_members"].items)
        leader = path_value(result, config.source_leader_path)
        if leader:
            responsible = map_fields(leader, config.source_members.fields)
            if not responsible.get("id"):
                raise SyncError("source_members: missing leader ID")
        return collection(result, config.source_members), responsible
    if config.member_source == "source":
        team["roster_fallback"] = True
    return collection(detail, config.members), responsible


def shift_groups(client, teams, context):
    """Yield the same per-team records for individual and grouped requests."""
    config = client.config
    size = config.shift_batch_size
    if not size:
        for team_id in teams:
            yield team_id, client.records("shifts", {**context, "team_id": team_id})
        return

    ids = list(teams)
    for start in range(0, len(ids), size):
        batch = ids[start:start + size]
        records = client.records("batch_shifts", {**context, "team_ids": batch})
        by_team = {}
        for row in records:
            key = identity(path_value(row, config.batch_team_path), "batch team")
            if key not in batch or key in by_team:
                raise SyncError("batch_shifts: unexpected or duplicate team in response")
            shifts = path_value(row, config.batch_shifts_path)
            if not isinstance(shifts, list) or not all(isinstance(item, dict) for item in shifts):
                raise SyncError("batch_shifts: expected a shifts array for each team")
            by_team[key] = shifts
        if len(by_team) != len(batch):
            raise SyncError("batch_shifts: response is missing a requested team")
        for key in batch:
            yield key, by_team[key]


def read_schedules(detail, team, config, schedules):
    """Bind schedules by schedule ID and use the parent rotation for names and roles."""
    team["schedules"] = []
    for number, (raw, schedule) in enumerate(collection(detail, config.schedules), 1):
        schedule["id"] = identity(schedule.get("id"), "schedule")
        if schedule["id"] in schedules:
            raise SyncError("Duplicate schedule ID in API response")
        schedules.add(schedule["id"])
        duty = map_fields(raw, config.rotation_fields)
        rotation_name = duty.get("name")
        if rotation_name and (not isinstance(rotation_name, str) or len(rotation_name) > 255):
            if config.use_rotation_names:
                raise SyncError("Rotation name must contain 1–255 characters")
            rotation_name = None
        if duty.get("id"):
            schedule["rotation_id"] = identity(duty["id"], "rotation")
            schedule["rotation_name"] = rotation_name or schedule.get("name") or schedule["id"]
        name = rotation_name if config.use_rotation_names else None
        schedule["name"] = name or schedule.get("name") or f"{team['name']} / {number}"
        if not isinstance(schedule["name"], str) or len(schedule["name"]) > 255:
            raise SyncError("Schedule name must contain 1–255 characters")
        schedule["timezone"] = schedule.get("timezone") or "UTC"
        try:
            ZoneInfo(schedule["timezone"])
        except (ZoneInfoNotFoundError, TypeError) as error:
            raise SyncError("Unknown schedule timezone") from error
        team["schedules"].append(schedule)

    if config.use_rotation_names:
        # One named duty may cover multiple schedules. Keep names stable across reordering.
        counts = Counter(item["name"] for item in team["schedules"])
        for item in team["schedules"]:
            if counts[item["name"]] > 1:
                suffix = " / " + item["id"]
                item["name"] = item["name"][:max(0, 255 - len(suffix))] + suffix[-255:]


def fetch_snapshot(client):
    """Fetch teams, all referenced people, schedules and concrete shifts."""
    config = client.config
    context = window(config)
    teams, people, schedules, shifts = {}, {}, set(), set()

    def person(raw, team_id):
        key = identity(raw.get("id"), "person")
        previous = people.get(key, {})
        merged = {**previous, **{k: v for k, v in raw.items() if v is not None}}
        merged.update(id=key, team_id=team_id, inactive=flag(raw.get("inactive")) or previous.get("inactive", False))
        people[key] = merged
        return key

    for raw in client.records("teams", context):
        if config.team_filter and not path_value(raw, config.team_filter):
            continue
        team = map_fields(raw, config.team_fields)
        team_id = identity(team.get("id"), "team")
        if team_id in teams:
            raise SyncError("Duplicate team ID in API response")
        team["id"] = team_id
        team_context = {**context, "team_id": team_id}
        detail = raw
        if "team" in config.operations:
            response = client.request("team", team_context)
            detail = path_value(response, config.operations["team"].items)
            if not isinstance(detail, dict):
                raise SyncError("team: expected an object")
            team.update(map_fields(detail, config.detail_fields))
        if not team.get("name") or len(str(team["name"])) > 255:
            raise SyncError("Team name is missing or too long")
        if not isinstance(team["name"], str):
            raise SyncError("Team name must be a string")
        team["enabled"] = flag(team.get("enabled", True))
        source = map_fields(detail, config.team_source_fields)
        if source.get("type") == "cmdb_support_team" and source.get("id"):
            object_id = str(source["id"]).strip()
            if len(object_id) <= 20 and object_id.isdecimal() and int(object_id) > 0:
                team["cmdb_id"] = str(int(object_id))
        members, responsible = read_members(client, team, detail, source, team_context)
        team["members"] = [person(member, team_id) for _, member in members]
        team["responsible"] = None
        if responsible and responsible.get("id"):
            if config.member_source == "shifts":
                team["responsible"] = identity(responsible["id"], "responsible person")
            else:
                team["responsible"] = person(responsible, team_id)
        read_schedules(detail, team, config, schedules)
        teams[team_id] = team

    for team_id, records in shift_groups(client, teams, context):
        team = teams[team_id]
        own_schedules = {item["id"] for item in team["schedules"]}
        team["shifts"] = []
        for raw_shift in records:
            shift = map_fields(raw_shift, config.shift_fields)
            shift["id"] = identity(shift.get("id"), "shift")
            shift["schedule_id"] = identity(shift.get("schedule_id"), "shift schedule")
            if shift["id"] in shifts or shift["schedule_id"] not in own_schedules:
                raise SyncError("Duplicate shift ID or unknown schedule")
            shifts.add(shift["id"])
            start, end = instant(shift.get("start")), instant(shift.get("end"))
            if end <= start or start >= instant(context["to"]) or end <= instant(context["from"]):
                raise SyncError("Shift interval is invalid or outside the requested window")
            shift.update(start=iso(start), end=iso(end),
                         unavailable=flag(shift.get("unavailable")) or flag(shift.get("inactive")))
            shift["user_id"] = person({"id": shift.get("user_id"), "inactive": flag(shift.get("inactive"))}, team_id)
            shift["replacements"] = []
            replacement_ids = set()
            for _, replacement in collection(raw_shift, config.replacements):
                replacement["id"] = identity(replacement.get("id"), "replacement")
                if replacement["id"] in replacement_ids:
                    raise SyncError("Duplicate replacement ID")
                replacement_ids.add(replacement["id"])
                rs, re = instant(replacement.get("start")), instant(replacement.get("end"))
                if rs < start or re > end or re <= rs:
                    raise SyncError("Replacement must lie inside its shift")
                try:
                    if isinstance(replacement.get("precedence"), (bool, float)):
                        raise ValueError("Non-integer precedence")
                    replacement["precedence"] = int(replacement["precedence"])
                except (KeyError, TypeError, ValueError) as error:
                    raise SyncError("Replacement precedence must be an integer") from error
                replacement.update(start=iso(rs), end=iso(re), inactive=flag(replacement.get("inactive")))
                replacement["user_id"] = person({"id": replacement.get("user_id"), "inactive": replacement["inactive"]}, team_id)
                shift["replacements"].append(replacement)
            team["shifts"].append(shift)
        if config.member_source == "shifts":
            participants = {shift["user_id"] for shift in team["shifts"]}
            participants.update(replacement["user_id"] for shift in team["shifts"]
                                for replacement in shift["replacements"])
            team["members"] = sorted(participants)
            if team["responsible"] not in participants:
                team["responsible"] = None

    profiles = {}
    if "user" in config.operations and config.user_fetch == "all":
        for record in client.records("user", context):
            profile = map_fields(record, config.user_fields)
            key = identity(profile.get("id"), "profile")
            if key in profiles:
                raise SyncError("Duplicate user profile ID")
            profiles[key] = profile
    for person_id, user in people.items():
        if "user" in config.operations:
            if config.user_fetch == "all":
                if person_id not in profiles:
                    raise SyncError("A referenced person is missing from the user directory")
                user.update({key: value for key, value in profiles[person_id].items() if value is not None})
            else:
                user.update(fetch_profile(client, person_id, user["team_id"], context))
        email = str(user.get("email") or "").strip().lower()
        try:
            email = validate_email(email, check_deliverability=False).normalized.lower()
        except EmailNotValidError as error:
            raise SyncError("Every referenced person needs a valid email for identity matching") from error
        user["email"] = email
        user["inactive"] = flag(user.get("inactive"))
    emails = [user["email"] for user in people.values()]
    if len(emails) != len(set(emails)):
        raise SyncError("Different external people share the same email")
    return {**context, "teams": list(teams.values()), "users": list(people.values())}


def fetch_profile(client, person_id, team_id, context):
    """Fetch one profile without assuming a specific endpoint or response envelope."""
    config = client.config
    op = config.operations["user"]
    person_context = {**context, "user_id": person_id, "team_id": team_id}
    data = client.request("user", person_context)
    record = path_value(data, op.items)
    if isinstance(record, list):
        if len(record) != 1:
            raise SyncError("user: expected exactly one profile")
        record = record[0]
    if not isinstance(record, dict):
        raise SyncError("user: profile is missing")
    profile = map_fields(record, config.user_fields)
    if profile.get("id") and identity(profile["id"], "profile") != person_id:
        raise SyncError("user: profile ID does not match the requested person")
    return {key: value for key, value in profile.items() if value is not None and (key != "name" or value)}


def map_current_status(record, fields, item_number):
    """Validate mapped duty status with actionable, value-free diagnostics."""
    expected = "Expected active, gap, unavailable or ambiguous."
    context = f"current: response item {item_number}: current_fields.status"
    if "status" not in fields:
        raise SyncError(f"{context} is not configured. Add a status field mapping. {expected}")

    spec = fields["status"]
    try:
        status = map_fields(record, {"status": spec})["status"]
    except (SyncError, AttributeError, TypeError) as error:
        raise SyncError(
            f"{context} has an invalid mapping. Use a field path or an object with "
            f"path and a values lookup object. {expected}"
        ) from error

    supported = {"active", "gap", "unavailable", "ambiguous"}
    if isinstance(status, str) and status in supported:
        return status

    missing = object()
    path = spec if isinstance(spec, str) else None
    if isinstance(spec, dict) and "value" not in spec:
        path = spec.get("path")
    if path is not None:
        raw_status = path_value(record, path, default=missing)
        if raw_status is missing and (isinstance(spec, str) or "default" not in spec):
            raise SyncError(
                f"{context} path was not found. Paths are relative to each record selected "
                f"by operations.current.items; check the response nesting. {expected}"
            )
        if (isinstance(spec, dict) and isinstance(spec.get("values"), dict)
                and str(raw_status) not in spec["values"] and "default" not in spec):
            raise SyncError(
                f"{context}.values has no entry for the returned value. Add an explicit "
                f"mapping for the external enum; lookup keys are case-sensitive. {expected}"
            )

    if status is None:
        reason = "resolved to null. Check the source field and any values/default mapping."
    elif not isinstance(status, str):
        kind = {bool: "boolean", int: "number", float: "number", dict: "object", list: "array"}.get(
            type(status), "non-string value",
        )
        reason = (f"must resolve to a string, but received a JSON {kind}. "
                  "Select the status field inside the returned record.")
    elif not status.strip():
        reason = "resolved to an empty string. Check the source field and any default mapping."
    elif status.strip().lower() in supported:
        # Only echo a known IR status, never arbitrary values from the response.
        canonical = status.strip().lower()
        reason = (f"differs from '{canonical}' only in case or surrounding whitespace. "
                  f"Map the external value explicitly to '{canonical}' using values.")
    else:
        reason = "resolved to an unsupported string. Map the external enum using current_fields.status.values."
    raise SyncError(f"{context} {reason} {expected} Response values are omitted.")


def fetch_current(client, schedule_ids):
    """Match every requested slot and isolate invalid statuses to their own rows."""
    result = []
    size = 1 if client.config.current_fetch == "per_schedule" else 500
    for start in range(0, len(schedule_ids), size):
        ids = schedule_ids[start:start + size]
        if client.config.current_fetch == "per_schedule":
            data = client.request("current", {"schedule_id": ids[0], "schedule_ids": ids})
            value = path_value(data, client.config.operations["current"].items)
            rows = value if isinstance(value, list) else [value]
        else:
            rows = client.records("current", {"schedule_ids": ids})
        if not all(isinstance(row, dict) for row in rows):
            raise SyncError("current: operations.current.items must select an object or an array of objects")
        fields = {key: value for key, value in client.config.current_fields.items() if key != "status"}
        mapped = [map_fields(row, fields) for row in rows]
        returned = [identity(item.get("id"), "current schedule") for item in mapped]
        if len(returned) != len(set(returned)) or set(returned) != set(ids):
            raise SyncError("current: response must include every requested schedule exactly once")
        for item_number, (raw, row) in enumerate(zip(rows, mapped, strict=True), start + 1):
            row["id"] = identity(row.get("id"), "current schedule")
            try:
                row["status"] = map_current_status(raw, client.config.current_fields, item_number)
            except SyncError as error:
                # Keep identity/coverage validation strict; only a known schedule
                # can be marked failed without affecting other assignments.
                row["_status_error"] = error
                continue
            if row["status"] == "active":
                row["user_id"] = identity(row.get("user_id"), "current person")
            if row.get("valid_until"):
                instant(row["valid_until"])
        result.extend(mapped)
    return result

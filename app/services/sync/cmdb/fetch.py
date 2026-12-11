"""Read complete Assets snapshots without holding database transactions."""

from app.services.sync.directory.config import SyncError


def selected_record(record, definitions, selectors, coordinator_selector=None):
    """Discard avatars, nested profiles and unselected attributes between pages."""
    attributes = []
    for attribute in record["attributes"]:
        if not isinstance(attribute, dict):
            raise SyncError("Jira Assets returned an invalid attribute")
        key = object_id(attribute.get("objectTypeAttributeId"))
        name = definitions.get(key, {}).get("name")
        required = key in selectors or name in selectors
        if not required and (not coordinator_selector or coordinator_selector not in (key, name)):
            continue
        values = attribute.get("objectAttributeValues")
        if not isinstance(values, list) or any(not isinstance(value, dict) for value in values):
            if not required:
                # Let the optional coordinator reader report this row and continue.
                attributes.append({"objectTypeAttributeId": key, "objectAttributeValues": None})
                continue
            raise SyncError("Jira Assets returned invalid attribute values")
        compact_values = []
        for value in values:
            compact = {"value": value.get("value")}
            for field, keys in (("referencedObject", ("id", "label", "name", "archived")), ("status", ("name",))):
                if isinstance(value.get(field), dict):
                    compact[field] = {key: value[field].get(key) for key in keys}
            compact_values.append(compact)
        attributes.append({"objectTypeAttributeId": key, "objectAttributeValues": compact_values})
    return {**{key: record.get(key) for key in ("id", "label", "objectKey", "archived")}, "attributes": attributes}


def object_id(value):
    """Normalize IDs without accepting booleans, floats or arbitrary response text."""
    if (isinstance(value, bool) or not isinstance(value, (int, str)) or len(str(value)) > 20
            or not str(value).isdecimal() or int(value) < 1):
        raise SyncError("Jira Assets returned an invalid object or attribute ID")
    return str(int(value))


def read_collection(client, kind, selectors, coordinator_selector=None):
    """Honor Jira's total count even when the server caps the requested page size."""
    records, definitions, seen = [], {}, set()
    expected_total = None
    for page in range(1, client.config.max_pages + 1):
        response = client.request(kind, {}, {
            "page": page, "resultPerPage": client.config.page_size,
            # AQL is opaque user input, not a directory request template.
            client.config.query_parameter: getattr(client.config, kind).query,
        })
        if not isinstance(response, dict) or not isinstance(response.get("objectEntries"), list):
            raise SyncError(f"{kind}: expected an Assets objectEntries array")
        total = response.get("totalFilterCount")
        if type(total) is not int or not 0 <= total <= 100000:
            raise SyncError(f"{kind}: missing or invalid totalFilterCount; cannot verify a complete import")
        if response.get("pageNumber", page) != page or (expected_total is not None and total != expected_total):
            raise SyncError(f"{kind}: pagination changed during import; retry the preview")
        expected_total = total
        attributes = response.get("objectTypeAttributes", [])
        if not isinstance(attributes, list):
            raise SyncError(f"{kind}: invalid attribute definitions")
        for definition in attributes:
            if not isinstance(definition, dict) or not isinstance(definition.get("name"), str):
                raise SyncError(f"{kind}: invalid attribute definition")
            key = object_id(definition.get("id"))
            compact = {"id": key, "name": definition["name"], "type": definition.get("type"),
                       "reference_type_id": definition.get("referenceObjectTypeId")}
            if key in definitions and definitions[key] != compact:
                raise SyncError(f"{kind}: attribute definitions changed during import")
            definitions[key] = compact
        batch = response["objectEntries"]
        for record in batch:
            if not isinstance(record, dict):
                raise SyncError(f"{kind}: expected an Assets object")
            key = object_id(record.get("id"))
            if key in seen:
                raise SyncError(f"{kind}: repeated object ID in pagination; no changes were applied")
            if not isinstance(record.get("attributes"), list):
                raise SyncError(f"{kind}: attributes are missing; enable includeAttributes")
            seen.add(key)
            records.append(selected_record(record, definitions, selectors, coordinator_selector))
        if len(records) == total:
            return records, definitions
        if not batch or len(records) > total:
            raise SyncError(f"{kind}: incomplete or inconsistent pagination; no changes were applied")
    raise SyncError(f"{kind}: pagination limit reached; no changes were applied")


def attribute_values(record, definitions, selector):
    """Resolve a configured attribute using ID or its exact schema name."""
    if not selector:
        return []
    matches = []
    for attribute in record["attributes"]:
        if not isinstance(attribute, dict):
            raise SyncError("Jira Assets returned an invalid attribute")
        key = object_id(attribute.get("objectTypeAttributeId"))
        if key == selector or definitions.get(key, {}).get("name") == selector:
            matches.append(attribute)
    if len(matches) > 1:
        raise SyncError("Attribute name is ambiguous; select its numeric ID")
    if not matches:
        return []
    values = matches[0].get("objectAttributeValues")
    if not isinstance(values, list) or any(not isinstance(value, dict) for value in values):
        raise SyncError("Jira Assets returned invalid attribute values")
    return values


def scalar(record, definitions, selector):
    """Read text, object labels or status names without guessing their semantics."""
    values = attribute_values(record, definitions, selector)
    if len(values) > 1:
        raise SyncError("A scalar catalog field contains multiple values; select a single-value attribute")
    if not values:
        return None
    value = values[0]
    if isinstance(value.get("referencedObject"), dict):
        result = value["referencedObject"].get("label")
    elif isinstance(value.get("status"), dict):
        result = value["status"].get("name")
    else:
        result = value.get("value")
    if result is None:
        return None
    if not isinstance(result, (str, int, float, bool)):
        raise SyncError("Jira Assets returned a non-scalar field value")
    return str(result).strip()


def references(record, definitions, selector):
    """Return stable IDs and display names for explicitly selected references."""
    result = []
    for value in attribute_values(record, definitions, selector):
        ref = value.get("referencedObject")
        if not isinstance(ref, dict):
            raise SyncError("The team or relationship field must reference Assets objects")
        key = object_id(ref.get("id"))
        name = str(ref.get("label") or ref.get("name") or "").strip()
        reference = {"id": key, "name": name[:255] or key}
        if ref.get("archived") is True:
            reference["archived"] = True
        if not name:
            reference["name_missing"] = True
        result.append(reference)
    return result


def fetch_snapshot(client, *, inspect_only=False):
    """Normalize only selected catalog fields; never retain arbitrary CMDB profiles."""
    snapshot = {
        "services": [], "business_services": [], "attributes": {}, "team_catalog": [], "issues": [], "warnings": [],
    }
    teams = {}
    coordinator_teams = {}
    archived_coordinator_ids = set()
    archived_team_ids = set()
    referenced_dependency_ids = set()
    archived_object_ids = set()
    for kind in ("services", "business_services"):
        selection = getattr(client.config, kind)
        selectors = {field: value for field, value in selection.model_dump().items() if field.endswith("_attribute") and value}
        if kind == client.config.relationship_side and client.config.relationship_attribute:
            selectors["relationship_attribute"] = client.config.relationship_attribute
        dependency_attribute = client.config.dependency_attribute if kind == "services" else None
        if dependency_attribute:
            selectors["dependency_attribute"] = dependency_attribute
        coordinator_field = client.config.coordinator_team_attribute if kind == "services" else None
        records, definitions = read_collection(client, kind, set(selectors.values()), coordinator_field)
        if coordinator_field and records:
            matches = [field for field in definitions.values() if coordinator_field in (field["id"], field["name"])]
            if not matches or any(field["type"] != 1 for field in matches):
                snapshot["warnings"].append(
                    f"services: coordinator field {coordinator_field!r} is missing or is not an object reference"
                )
                coordinator_field = None
        snapshot["attributes"][kind] = sorted(definitions.values(), key=lambda item: (item["name"], item["id"]))
        if dependency_attribute and any(field["type"] != 1 for field in definitions.values()
                                        if dependency_attribute in (field["id"], field["name"])):
            snapshot["issues"].append(f"services: dependency field {dependency_attribute!r} must reference Assets objects")
            dependency_attribute = None
        known_names = {definition["name"] for definition in definitions.values()}
        for field, selector in selectors.items():
            if records and selector not in definitions and selector not in known_names:
                if field == "owner_team_attribute":
                    snapshot["warnings"].append(f"{kind}: owner field {selector!r} was not found in the returned schema")
                else:
                    snapshot["issues"].append(
                        f"{kind}: configured {field} was not found in the returned schema; load and select the field again"
                    )
        for record in records:
            key = object_id(record["id"])
            if record.get("archived") is True:
                archived_object_ids.add(key)
                continue
            try:
                owners = references(record, definitions, selection.owner_team_attribute)
            except SyncError as error:
                if not inspect_only:
                    raise
                # Discovery must expose the schema needed to fix a bad mapping.
                # Preserve an actionable issue rather than discarding the error.
                snapshot["issues"].append(f"{kind} object {key}: {error}")
                owners = []
            for owner in owners:
                if owner.get("archived"):
                    archived_team_ids.add(owner["id"])
                elif owner["id"] not in teams or not owner.get("name_missing"):
                    teams[owner["id"]] = owner
            row = {"id": key, "owner_ids": [owner["id"] for owner in owners]}
            if coordinator_field:
                try:
                    coordinators = references(record, definitions, coordinator_field)
                except SyncError as error:
                    snapshot["warnings"].append(f"Service {key}: invalid coordinator team reference: {error}")
                    coordinators = []
                row["coordinator_ids"] = [ref["id"] for ref in coordinators]
                for ref in coordinators:
                    if ref.get("archived"):
                        archived_coordinator_ids.add(ref["id"])
                    elif ref["id"] not in coordinator_teams or not ref.get("name_missing"):
                        coordinator_teams[ref["id"]] = ref
            snapshot[kind].append(row)
            if inspect_only:
                continue
            name = scalar(record, definitions, selection.name_attribute) if selection.name_attribute else record.get("label")
            if not isinstance(name, str) or not name.strip() or len(name.strip()) > 255:
                raise SyncError(f"{kind}: object {key} has no usable name (maximum 255 characters)")
            description = scalar(record, definitions, selection.description_attribute)
            if not description:
                description = scalar(record, definitions, selection.fallback_description_attribute)
            if description and len(description) > 5000:
                raise SyncError(f"{kind}: object {key} description exceeds 5000 characters")
            row.update(key=str(record.get("objectKey") or key), name=name.strip(), fields={}, references=[])
            if selection.description_attribute or selection.fallback_description_attribute:
                row["fields"]["description"] = description
            for field, mapping in (("environment", client.config.environment_values),
                                   ("criticality", client.config.criticality_values if kind == "services"
                                    else client.config.business_criticality_values)):
                selector = getattr(selection, field + "_attribute")
                if field == "environment" and kind != "services":
                    continue
                if selector:
                    value = scalar(record, definitions, selector)
                    if value is not None:
                        mapped = mapping.get(value)
                        if mapped is None:
                            snapshot["issues"].append(f"{kind} object {key}: configure a mapping for {field} value {value[:80]!r}")
                        else:
                            row["fields"][field] = mapped
            row["cmdb_status"] = scalar(record, definitions, selection.status_attribute)
            if kind == client.config.relationship_side:
                row["references"] = [ref["id"] for ref in references(record, definitions, client.config.relationship_attribute)]
            if dependency_attribute:
                dependencies = references(record, definitions, dependency_attribute)
                row["dependencies"] = [ref["id"] for ref in dependencies]
                referenced_dependency_ids.update(row["dependencies"])
                archived_object_ids.update(ref["id"] for ref in dependencies if ref.get("archived"))
    if {row["id"] for row in snapshot["services"]} & {row["id"] for row in snapshot["business_services"]}:
        raise SyncError("Service and business-service queries overlap; select disjoint object sets")
    # Some references contain only an ID. Honor an archive flag seen anywhere in the snapshot.
    for key in archived_team_ids:
        teams.pop(key, None)
    for key in archived_team_ids | archived_coordinator_ids:
        coordinator_teams.pop(key, None)
    for kind in ("services", "business_services"):
        for row in snapshot[kind]:
            referenced_dependency_ids.discard(row["id"])
            owners = [key for key in row.pop("owner_ids") if key in teams]
            if len(owners) > 1:
                snapshot["issues"].append(f"{kind} object {row['id']} has multiple CMDB teams in the owner field. Select one owner.")
            if not inspect_only:
                row["team_id"] = owners[0] if len(owners) == 1 else None
            coordinator_ids = set(row.pop("coordinator_ids", ())).intersection(coordinator_teams)
            if len(coordinator_ids) == 1:
                coordinator_id = coordinator_ids.pop()
                row["coordinator_team_id"] = coordinator_id
                if coordinator_id not in teams:
                    teams[coordinator_id] = {**coordinator_teams[coordinator_id], "coordinator_only": True}
            elif coordinator_ids:
                snapshot["warnings"].append(f"Service {row['id']}: multiple coordinator teams; select a single reference")
    snapshot["team_catalog"] = sorted(teams.values(), key=lambda team: (team["name"], team["id"]))
    snapshot["external_dependency_ids"] = sorted(referenced_dependency_ids - archived_object_ids)
    return snapshot

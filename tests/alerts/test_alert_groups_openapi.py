from app.api.openapi.spec import build_openapi_spec
from app.modules.alert_label_query import parse_label_query


def _json_schema(operation):
    return operation["responses"]["200"]["content"]["application/json"]["schema"]


def test_openapi_alerts_are_documented_as_groups():
    spec = build_openapi_spec()

    operation = spec["paths"]["/api/alert-groups"]["get"]

    parameters = {param["name"]: param["schema"] for param in operation["parameters"]}
    assert parameters["search_mode"]["enum"] == ["labels"]
    assert parameters["search"]["maxLength"] == 300
    assert operation["operationId"] == "listAlertGroups"
    assert operation["security"] == [{"bearerAuth": []}]

    schema = _json_schema(operation)
    item_schema = schema["properties"]["items"]["items"]

    assert item_schema["properties"]["type"]["enum"] == ["alert_group"]
    assert "alert_count" in item_schema["properties"]
    assert "firing_count" in item_schema["properties"]
    assert "resolved_count" in item_schema["properties"]


def test_label_search_examples_use_the_api_syntax():
    paths = build_openapi_spec()["paths"]
    listing = paths["/api/alert-groups"]["get"]
    params = {item["name"]: item["schema"] for item in listing["parameters"]}
    assert params["search_mode"]["example"] == "labels"
    assert parse_label_query(params["search"]["example"])
    suggestions = paths["/api/alert-groups/label-suggestions"]["get"]
    params = {item["name"]: item["schema"] for item in suggestions["parameters"]}
    prefix = params["prefix"]["example"]
    assert params["key"]["example"] == "env"
    assert all(value.startswith(prefix) for value in _json_schema(suggestions)["example"]["items"])


def test_incident_draft_queue_and_decisions_are_documented():
    paths = build_openapi_spec()["paths"]
    listing = paths["/api/alert-groups"]["get"]
    assert "incident_draft" in {param["name"] for param in listing["parameters"]}
    assert "has_incident_draft" in _json_schema(listing)["properties"]["items"]["items"]["properties"]
    detail = paths["/api/alert-groups/{alert_id}"]["get"]
    assert _json_schema(detail)["properties"]["incident_draft"]["properties"]["id"]["format"] == "uuid"
    roles = _json_schema(detail)["properties"]["incident_draft"]["properties"]["participant_roles"]
    assert set(roles["items"]["enum"]) == {"commander", "responder", "communications"}
    for action in ("confirm", "dismiss"):
        operation = paths["/api/alert-groups/{alert_id}/incident-drafts/{draft_id}/" + action]["post"]
        assert operation["security"] == [{"bearerAuth": []}]
        assert "409" in operation["responses"]
        assert ("requestBody" in operation) == (action == "confirm")
        assert "incident_id" in _json_schema(operation)["properties"]


def test_openapi_alert_group_detail_contains_child_alerts():
    spec = build_openapi_spec()

    operation = spec["paths"]["/api/alert-groups/{alert_id}"]["get"]

    assert operation["operationId"] == "getAlertGroup"
    assert operation["security"] == [{"bearerAuth": []}]

    schema = _json_schema(operation)
    properties = schema["properties"]

    assert properties["type"]["enum"] == ["alert_group"]
    assert "alerts" in properties
    assert properties["alerts"]["items"]["properties"]["type"]["enum"] == ["alert"]


def test_openapi_alert_group_merge_endpoint():
    spec = build_openapi_spec()

    operation = spec["paths"][
        "/api/alert-groups/{target_group_id}/merge"
    ]["post"]

    assert operation["operationId"] == "mergeAlertGroups"
    assert operation["security"] == [{"bearerAuth": []}]

    request_schema = operation["requestBody"]["content"]["application/json"]["schema"]

    assert request_schema["required"] == ["source_group_ids"]
    assert request_schema["properties"]["source_group_ids"]["type"] == "array"


def test_openapi_alert_list_supports_multi_value_filters():
    spec = build_openapi_spec()

    parameters = {
        parameter["name"]: parameter
        for parameter in spec["paths"]["/api/alert-groups"]["get"]["parameters"]
    }

    assert parameters["status"]["schema"]["type"] == "array"
    assert parameters["status"]["explode"] is True
    assert parameters["severity"]["schema"]["type"] == "array"
    assert parameters["service_id"]["schema"]["type"] == "array"
    classifications = parameters["classification"]["schema"]["items"]["enum"]
    result = _json_schema(spec["paths"]["/api/alert-groups"]["get"])
    outcome = result["properties"]["items"]["items"]["properties"]["classification"]
    assert outcome["nullable"] is True
    assert set(classifications) == (set(outcome["enum"]) - {None}) | {"none", "review_required"}
    assert result["properties"]["items"]["items"]["properties"]["review_required"]["type"] == "boolean"


def test_openapi_has_alerts_tag_for_group_lifecycle():
    spec = build_openapi_spec()

    tags = {tag["name"]: tag for tag in spec["tags"]}

    assert "alerts" in tags
    assert "alert groups" in tags["alerts"]["description"].lower()


def test_openapi_alert_comment_schema_keeps_validation_constraints():
    from app.api.openapi.endpoints.alerts import alert_comment_schema

    schema = alert_comment_schema()
    properties = schema["properties"]

    assert properties["body"]["minLength"] == 1
    assert properties["body"]["maxLength"] == 5000
    assert properties["user"]["nullable"] is True
    assert properties["user"]["properties"]["email"]["format"] == "email"
    assert properties["alert_id"]["nullable"] is True
    assert "edited" in properties


def test_openapi_alert_events_documents_optional_pagination():
    spec = build_openapi_spec()
    operation = spec["paths"]["/api/alert-groups/{alert_id}/events"]["get"]
    parameters = {item["name"]: item for item in operation["parameters"]}

    assert parameters["page"]["schema"]["minimum"] == 1
    assert parameters["page_size"]["schema"]["maximum"] == 100
    schema = _json_schema(operation)
    assert len(schema["oneOf"]) == 2


def test_openapi_alert_group_detail_exposes_event_pagination():
    spec = build_openapi_spec()
    operation = spec["paths"]["/api/alert-groups/{alert_id}"]["get"]
    schema = _json_schema(operation)
    parameters = {item["name"]: item for item in operation["parameters"]}

    assert "events_pagination" in schema["properties"]
    assert parameters["events_page"]["schema"]["minimum"] == 1
    assert parameters["events_page_size"]["schema"]["maximum"] == 100


def test_openapi_documents_recent_alert_group_activity():
    spec = build_openapi_spec()
    operation = spec["paths"]["/api/alert-groups/activity"]["get"]

    assert operation["operationId"] == "listAlertGroupActivity"
    parameters = {item["name"]: item for item in operation["parameters"]}
    assert parameters["limit"]["schema"]["maximum"] == 25
    assert parameters["team_id"]["schema"]["minimum"] == 1

    schema = _json_schema(operation)
    item = schema["properties"]["items"]["items"]
    assert "alert_group" in item["properties"]
    assert "event_type" in item["properties"]


def test_openapi_documents_alert_analytics():
    spec = build_openapi_spec()
    operation = spec["paths"]["/api/alert-groups/analytics"]["get"]

    assert operation["operationId"] == "getAlertAnalytics"
    assert operation["security"] == [{"bearerAuth": []}]

    parameters = {item["name"]: item for item in operation["parameters"]}
    assert parameters["team_id"]["schema"]["minimum"] == 1
    assert parameters["days"]["schema"]["maximum"] == 365
    assert parameters["limit"]["schema"]["maximum"] == 50

    schema = _json_schema(operation)
    assert schema["properties"]["version"]["enum"] == [1]
    assert "top_noisy" in schema["properties"]
    assert "oldest_unresolved" in schema["properties"]
    assert "attention" in schema["properties"]
    assert "lifecycle_by_day" in schema["properties"]["series"]["properties"]

    attention = schema["properties"]["attention"]["properties"]
    resolved_health = attention["resolved_without_ack_by_alert"]["items"]
    resolved_health_properties = resolved_health["properties"]

    assert "alertname" in resolved_health_properties
    assert "resolved_groups" in resolved_health_properties
    assert "resolved_without_ack" in resolved_health_properties
    assert "rate" in resolved_health_properties
    assert "median_lifetime_seconds" in resolved_health_properties

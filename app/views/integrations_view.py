import hmac
import logging

from flask import Blueprint, jsonify, request
from peewee import DoesNotExist

from app.api.schemas.integrations import (
    AlertmanagerWebhookSchema,
    AwsSnsEnvelopeSchema,
    AzureMonitorWebhookSchema,
    CloudRuSmnEnvelopeSchema,
    DatadogWebhookSchema,
    NewRelicWebhookSchema,
    NagiosWebhookSchema,
    GenericWebhookSchema,
    GoogleCloudMonitoringWebhookSchema,
    GrafanaWebhookSchema,
    OpenSearchWebhookSchema,
    KibanaWebhookSchema,
    LibreNMSWebhookSchema,
    RmonWebhookSchema,
    SentryWebhookSchema,
    UptimeKumaWebhookSchema,
    YandexMoniumWebhookSchema,
    ZabbixWebhookSchema,
)
from app.api.schemas.vmalert import VMAlertBatch
from app.services.serializers.alerts import serialize_alert_processing_result
from app.settings import Config
from app.modules.db import channels_repo, users_repo, alerts_repo, routes_repo
from app.services.alerts.actions import acknowledge_alert, resolve_alert
from app.services.alerts.review_policy import ClassificationRequired
from app.services.alerts.shelving import shelve_alert_group, unshelve_alert_group
from app.services.alerts.lifecycle import upsert_alert
from app.services.authorization import require_intake_route
from app.services.routing.routing import find_route_for_alert
from app.services.integrations.auth import (
    authenticate_route_token,
    get_basic_route_token,
    require_alert_token,
)
from app.services.integrations.google_cloud_monitoring import process_google_monitoring_alert
from app.services.metrics import record_alert_received
from app.services.integrations.normalizers.registry import normalize_for_source
from app.services.integrations.normalizers.webhook import is_pagerduty_events_v2
from app.services.validation import make_error_response, validate_body
from app.notifiers.voice.loader import create_voice_provider
from app.modules.db.models import UserNotificationDelivery
from app.services.integrations.sentry import validate_sentry_route_signature
from app.services.integrations.cloud_ru_smn import (
    CloudRuSmnError,
    confirm_cloud_ru_smn_subscription,
    validate_cloud_ru_smn_message,
)
from app.services.integrations.aws_sns import (
    AwsSnsError,
    confirm_aws_sns_subscription,
    validate_aws_sns_message,
)
from app.notifiers.mattermost.actions import mattermost_callback_secret, verify_mattermost_action_signature
from app.services.channel_config import uses_mattermost_bot_api
from app.notifiers.slack.actions import (
    SlackActionError,
    handle_slack_action,
)
from app.modules.common import utc_now
from app.services.rbac import can_respond_team

integrations_bp = Blueprint("integrations_api", __name__)


@integrations_bp.post("/vmalert/api/v2/alerts")
@require_alert_token()
def vmalert_webhook():
    """Accept the API v2 array posted directly by vmalert's notifier."""
    route = getattr(request, "current_intake_route", None)
    if route and route.source != "vmalert":
        return make_error_response("route_source_mismatch", "Route source must be vmalert.", 400)
    batch, error = validate_body(VMAlertBatch)
    if error:
        return error
    payload = batch.normalization_payload()
    return process_incoming_alerts(normalize_for_source("vmalert", payload))


@integrations_bp.route("/alertmanager", methods=["POST"])
@require_alert_token()
def alertmanager_webhook():
    """
    Receive alerts from Prometheus Alertmanager.
    """

    payload, error = validate_body(AlertmanagerWebhookSchema)
    if error:
        return error
    return process_incoming_alerts(
        normalize_for_source("alertmanager", payload.model_dump())
    )


@integrations_bp.route("/grafana", methods=["POST"])
@require_alert_token()
def grafana_webhook():
    """Receive alerts from Grafana Alerting."""
    payload, error = validate_body(GrafanaWebhookSchema)
    if error:
        return error

    return process_incoming_alerts(
        normalize_for_source("grafana", payload.model_dump())
    )


def _search_alerting_webhook(source, schema):
    """Shared route-token and JSON intake for search-engine alerting sources."""
    intake_route = getattr(request, "current_intake_route", None)
    if intake_route and intake_route.source != source:
        return make_error_response(
            error="route_source_mismatch",
            message=f"Route source must be {source}.",
            status_code=400,
        )

    payload, error = validate_body(schema)
    if error:
        return error

    return process_incoming_alerts(
        normalize_for_source(
            source,
            payload.model_dump(exclude_none=True),
            route_config={"route_id": intake_route.id if intake_route else None},
        )
    )


@integrations_bp.route("/opensearch", methods=["POST"])
@require_alert_token()
def opensearch_webhook():
    """Receive per-trigger OpenSearch Alerting custom webhook notifications."""
    return _search_alerting_webhook("opensearch", OpenSearchWebhookSchema)


@integrations_bp.route("/kibana", methods=["POST"])
@require_alert_token()
def kibana_webhook():
    """Receive per-alert Kibana Alerting Webhook connector notifications."""
    return _search_alerting_webhook("kibana", KibanaWebhookSchema)


@integrations_bp.route("/datadog", methods=["POST"])
@require_alert_token()
def datadog_webhook():
    """Receive alerts from the Datadog Webhooks integration."""

    intake_route = getattr(request, "current_intake_route", None)

    if intake_route and intake_route.source != "datadog":
        return make_error_response(
            error="route_source_mismatch",
            message="Route source must be datadog.",
            status_code=400,
        )

    payload, error = validate_body(DatadogWebhookSchema)
    if error:
        return error

    return process_incoming_alerts(
        normalize_for_source("datadog", payload.model_dump(exclude_none=True))
    )


@integrations_bp.route("/new-relic", methods=["POST"])
@require_alert_token()
def new_relic_webhook():
    """Receive alerts from New Relic Alerts Workflows."""

    intake_route = getattr(request, "current_intake_route", None)

    if intake_route and intake_route.source != "new_relic":
        return make_error_response(
            error="route_source_mismatch",
            message="Route source must be new_relic.",
            status_code=400,
        )

    payload, error = validate_body(NewRelicWebhookSchema)
    if error:
        return error

    return process_incoming_alerts(
        normalize_for_source(
            "new_relic",
            payload.model_dump(exclude_none=True),
        )
    )


@integrations_bp.route("/google-cloud-monitoring", methods=["POST"])
def google_cloud_monitoring_webhook():
    """Receive Cloud Monitoring notifications authenticated by their route."""
    token = get_basic_route_token()
    route = authenticate_route_token(token) if token else None
    if route is None:
        return (
            jsonify({"error": "A valid Basic route credential is required."}),
            401,
            {"WWW-Authenticate": 'Basic realm="IncidentRelay"'},
        )
    if route.source != "google_cloud_monitoring":
        return make_error_response(
            error="route_source_mismatch",
            message="Route source must be google_cloud_monitoring.",
            status_code=400,
        )
    payload, error = validate_body(GoogleCloudMonitoringWebhookSchema)
    if error:
        return error

    events = normalize_for_source(
        "google_cloud_monitoring", payload.model_dump(exclude_unset=True),
        route_config={"route_id": route.id},
    )
    return process_incoming_alerts(events, process_alert=process_google_monitoring_alert)


@integrations_bp.route("/azure-monitor", methods=["POST"])
@require_alert_token(allow_basic_route_token=True)
def azure_monitor_webhook():
    """Receive Azure Monitor Common Alert Schema notifications."""

    intake_route = getattr(request, "current_intake_route", None)

    if intake_route and intake_route.source != "azure_monitor":
        return make_error_response(
            error="route_source_mismatch",
            message="Route source must be azure_monitor.",
            status_code=400,
        )

    payload, error = validate_body(AzureMonitorWebhookSchema)
    if error:
        return error

    return process_incoming_alerts(
        normalize_for_source(
            "azure_monitor",
            payload.model_dump(exclude_none=True),
        )
    )


def _process_nagios_lifecycle(alert_data):
    """Handle Nagios notification types that are not normal trigger/recovery."""

    action = alert_data.get("lifecycle_action")
    dedup_key = alert_data.get("dedup_key")
    intake_route = getattr(request, "current_intake_route", None)

    if action == "ignore":
        return jsonify({
            "status": "ignored",
            "notification_type": (
                (alert_data.get("labels") or {}).get(
                    "nagios_notification_type"
                )
            ),
            "dedup_key": dedup_key,
        }), 202

    if action != "acknowledge":
        return process_incoming_alerts([alert_data])

    if intake_route is None:
        intake_route = find_route_for_alert(alert_data)
    if intake_route is None:
        return jsonify({"status": "ignored", "reason": "matching_alert_not_found"}), 200
    require_intake_route(intake_route)
    existing_alert = alerts_repo.find_existing_alert(
        source="nagios",
        dedup_key=dedup_key,
        route_id=intake_route.id,
    )

    if not existing_alert or not existing_alert.group:
        return jsonify({
            "status": "ignored",
            "reason": "matching_alert_not_found",
            "dedup_key": dedup_key,
        }), 200

    group = acknowledge_alert(
        existing_alert.group.id, source="integration", intake_route=intake_route,
    )
    return jsonify({
        "status": "acknowledged",
        "dedup_key": dedup_key,
        "alert_id": existing_alert.id,
        "group_id": group.id,
    }), 200


@integrations_bp.route("/cloud-ru/<int:route_id>", methods=["POST"])
def cloud_ru_smn_webhook(route_id):
    """Receive signed Cloud.ru Advanced SMN / Cloud Eye notifications."""
    try:
        route = routes_repo.get_route(route_id)
    except DoesNotExist:
        return make_error_response(
            error="not_found",
            message="Cloud.ru route was not found.",
            status_code=404,
        )

    if route.source != "cloud_ru":
        return make_error_response(
            error="route_source_mismatch",
            message="Route source must be cloud_ru.",
            status_code=400,
        )

    if not route.enabled or route.deleted:
        return make_error_response(
            error="route_disabled",
            message="Cloud.ru route is disabled.",
            status_code=403,
        )

    if not route.team or route.team.deleted or not route.team.active:
        return make_error_response(
            error="route_team_inactive",
            message="Cloud.ru route team is inactive.",
            status_code=403,
        )

    if route.team.group and (route.team.group.deleted or not route.team.group.active):
        return make_error_response(
            error="route_group_inactive",
            message="Cloud.ru route group is inactive.",
            status_code=403,
        )

    payload, error = validate_body(CloudRuSmnEnvelopeSchema)
    if error:
        return error

    envelope = payload.model_dump(exclude_none=True)

    header_type = request.headers.get("X-SMN-MESSAGE-TYPE")
    header_message_id = request.headers.get("X-SMN-MESSAGE-ID")
    header_topic_urn = request.headers.get("X-SMN-TOPIC-URN")

    if header_type and header_type != envelope["type"]:
        return make_error_response(
            error="cloud_ru_smn_header_mismatch",
            message="Cloud.ru SMN message type header does not match the payload.",
            status_code=400,
        )
    if header_message_id and header_message_id != envelope["message_id"]:
        return make_error_response(
            error="cloud_ru_smn_header_mismatch",
            message="Cloud.ru SMN message ID header does not match the payload.",
            status_code=400,
        )
    if header_topic_urn and header_topic_urn != envelope["topic_urn"]:
        return make_error_response(
            error="cloud_ru_smn_header_mismatch",
            message="Cloud.ru SMN Topic URN header does not match the payload.",
            status_code=400,
        )

    cloud_config = dict((route.integration_config or {}).get("cloud_ru") or {})
    expected_topic_urn = str(cloud_config.get("topic_urn") or "").strip()

    try:
        validate_cloud_ru_smn_message(envelope, expected_topic_urn)

        if envelope["type"] == "SubscriptionConfirmation":
            confirm_cloud_ru_smn_subscription(envelope.get("subscribe_url"))
            return jsonify({"status": "subscription_confirmed"}), 200

        if envelope["type"] == "UnsubscribeConfirmation":
            return jsonify({"status": "unsubscribe_confirmed"}), 200
    except CloudRuSmnError as exc:
        return make_error_response(
            error=exc.code,
            message=exc.message,
            status_code=exc.status_code,
        )

    request.current_intake_route = route
    request.current_auth_type = "cloud_ru_smn_signature"

    return process_incoming_alerts(
        normalize_for_source("cloud_ru", envelope)
    )


@integrations_bp.route("/nagios", methods=["POST"])
@require_alert_token()
def nagios_webhook():
    """Receive host and service notifications from Nagios Core/XI."""

    intake_route = getattr(request, "current_intake_route", None)

    if intake_route and intake_route.source != "nagios":
        return make_error_response(
            error="route_source_mismatch",
            message="Route source must be nagios.",
            status_code=400,
        )

    payload, error = validate_body(NagiosWebhookSchema)
    if error:
        return error

    normalized = normalize_for_source(
        "nagios",
        payload.model_dump(exclude_none=True),
    )[0]
    return _process_nagios_lifecycle(normalized)


@integrations_bp.route("/rmon", methods=["POST"])
@require_alert_token()
def rmon_webhook():
    """Receive alerts from RMON."""

    payload, error = validate_body(RmonWebhookSchema)

    if error:
        return error

    return process_incoming_alerts(
        normalize_for_source("rmon", payload.model_dump())
    )


@integrations_bp.route("/aws-sns/<int:route_id>", methods=["POST"])
def aws_sns_webhook(route_id):
    """Receive signed Amazon SNS and CloudWatch notifications."""
    try:
        route = routes_repo.get_route(route_id)
    except DoesNotExist:
        return make_error_response(
            error="not_found",
            message="AWS SNS route was not found.",
            status_code=404,
        )

    if route.source != "aws_sns":
        return make_error_response(
            error="route_source_mismatch",
            message="Route source must be aws_sns.",
            status_code=400,
        )

    if not route.enabled or route.deleted:
        return make_error_response(
            error="route_disabled",
            message="AWS SNS route is disabled.",
            status_code=403,
        )

    if not route.team or route.team.deleted or not route.team.active:
        return make_error_response(
            error="route_team_inactive",
            message="AWS SNS route team is inactive.",
            status_code=403,
        )

    if route.team.group and (route.team.group.deleted or not route.team.group.active):
        return make_error_response(
            error="route_group_inactive",
            message="AWS SNS route group is inactive.",
            status_code=403,
        )

    payload, error = validate_body(
        AwsSnsEnvelopeSchema
    )

    if error:
        return error

    envelope = payload.model_dump(
        by_alias=True,
        exclude_none=True,
    )

    header_type = request.headers.get(
        "x-amz-sns-message-type"
    )
    header_topic_arn = request.headers.get(
        "x-amz-sns-topic-arn"
    )

    if header_type and header_type != envelope["Type"]:
        return make_error_response(
            error="aws_sns_header_mismatch",
            message=(
                "Amazon SNS message type header "
                "does not match the payload."
            ),
            status_code=400,
        )

    if (
            header_topic_arn
            and header_topic_arn != envelope["TopicArn"]
    ):
        return make_error_response(
            error="aws_sns_header_mismatch",
            message=(
                "Amazon SNS Topic ARN header "
                "does not match the payload."
            ),
            status_code=400,
        )

    integration_config = (
            route.integration_config or {}
    )
    aws_sns_config = dict(
        integration_config.get("aws_sns") or {}
    )
    expected_topic_arn = str(
        aws_sns_config.get("topic_arn") or ""
    ).strip()

    try:
        validate_aws_sns_message(
            envelope,
            expected_topic_arn,
        )

        if envelope["Type"] == (
                "SubscriptionConfirmation"
        ):
            confirm_aws_sns_subscription(
                envelope["SubscribeURL"],
                expected_topic_arn,
            )

            return jsonify({
                "status": "confirmed",
                "message_id": envelope["MessageId"],
                "topic_arn": envelope["TopicArn"],
            })

        if envelope["Type"] == (
                "UnsubscribeConfirmation"
        ):
            return jsonify({
                "status": "unsubscribed",
                "message_id": envelope["MessageId"],
                "topic_arn": envelope["TopicArn"],
            })
    except AwsSnsError as exc:
        return make_error_response(
            error=exc.code,
            message=exc.message,
            status_code=exc.status_code,
        )

    request.current_intake_route = route
    request.current_auth_type = "aws_sns_signature"

    return process_incoming_alerts(
        normalize_for_source("aws_sns", envelope)
    )


@integrations_bp.route("/zabbix", methods=["POST"])
@require_alert_token()
def zabbix_webhook():
    """
    Receive alerts from Zabbix.
    """

    payload, error = validate_body(ZabbixWebhookSchema)
    if error:
        return error
    return process_incoming_alerts(
        normalize_for_source("zabbix", payload.model_dump())
    )


def _pagerduty_events_success(dedup_key):
    """Return the standard successful Events API v2 response shape."""

    return jsonify({
        "status": "success",
        "message": "Event processed",
        "dedup_key": dedup_key,
    }), 202


def _process_pagerduty_events_v2(alert_data):
    """Process one PagerDuty Events API v2-compatible webhook event."""

    action = alert_data.get("lifecycle_action")
    dedup_key = alert_data.get("dedup_key")
    intake_route = getattr(request, "current_intake_route", None)

    if not intake_route or intake_route.source != "webhook":
        return make_error_response(
            error="route_source_mismatch",
            message="PagerDuty routing_key must belong to a webhook route.",
            status_code=400,
        )

    if action == "trigger":
        response, status_code = process_incoming_alerts([alert_data])

        if status_code >= 400:
            return response, status_code

        return _pagerduty_events_success(dedup_key)

    existing_alert = alerts_repo.find_existing_alert(
        source="webhook",
        dedup_key=dedup_key,
        route_id=intake_route.id,
    )

    if existing_alert and existing_alert.group:
        group_id = existing_alert.group.id

        if action == "acknowledge":
            acknowledge_alert(group_id, source="integration", intake_route=intake_route)
        elif action == "resolve":
            resolve_alert(group_id, source="integration", intake_route=intake_route, source_driven=True)

    logging.getLogger("oncall.alerts").info(
        "PagerDuty Events API v2 lifecycle event processed",
        extra={
            "extra": {
                "event_type": "pagerduty_events_api_v2",
                "event_action": action,
                "dedup_key": dedup_key,
                "route_id": intake_route.id,
                "matched_alert_id": existing_alert.id if existing_alert else None,
                "matched_group_id": (
                    existing_alert.group.id
                    if existing_alert and existing_alert.group
                    else None
                ),
            }
        },
    )

    # PagerDuty accepts follow-up events asynchronously. Keep unknown or
    # already-resolved dedup keys as successful no-ops for compatibility.
    return _pagerduty_events_success(dedup_key)


@integrations_bp.route("/webhook", methods=["POST"])
@require_alert_token(allow_json_routing_key=True)
def generic_webhook():
    """Receive generic or PagerDuty Events API v2-compatible alerts."""
    return _process_generic_webhook()


@integrations_bp.post("/webhook/<route_token>", strict_slashes=False)
def generic_webhook_by_token(route_token):
    """Receive webhook alerts from senders that can only configure a URL."""
    if not authenticate_route_token(route_token):
        return jsonify({"error": "Route intake token is required"}), 401

    return _process_generic_webhook(route_token=route_token)


def _process_generic_webhook(*, route_token=None):
    payload, error = validate_body(GenericWebhookSchema)
    if error:
        return error

    if route_token is not None and payload.routing_key is not None:
        if not hmac.compare_digest(payload.routing_key.encode(), route_token.encode()):
            return jsonify({"error": "Conflicting route intake tokens"}), 401

    raw_payload = payload.normalization_payload()
    normalized_alerts = normalize_for_source("webhook", raw_payload)

    if is_pagerduty_events_v2(raw_payload):
        return _process_pagerduty_events_v2(normalized_alerts[0])

    return process_incoming_alerts(normalized_alerts)


@integrations_bp.route("/yandex-monium", methods=["POST"])
def yandex_monium_webhook():
    """Receive events forwarded by a project's Monium Cloud Function."""
    route = authenticate_route_token()
    if route is None:
        return jsonify({"error": "Route intake token is required"}), 401
    if route.source != "yandex_monium":
        return make_error_response(
            error="route_source_mismatch",
            message="Route source must be yandex_monium.",
            status_code=400,
        )

    payload, error = validate_body(YandexMoniumWebhookSchema)
    if error:
        return error
    return process_incoming_alerts(normalize_for_source("yandex_monium", payload.model_dump()))


@integrations_bp.route("/uptime-kuma", methods=["POST"])
@require_alert_token()
def uptime_kuma_webhook():
    """Receive standard Uptime Kuma Webhook notifications."""

    intake_route = getattr(request, "current_intake_route", None)

    if intake_route and intake_route.source != "uptime_kuma":
        return make_error_response(
            error="route_source_mismatch",
            message="Route source must be uptime_kuma.",
            status_code=400,
        )

    payload, error = validate_body(UptimeKumaWebhookSchema)
    if error:
        return error

    return process_incoming_alerts(
        normalize_for_source(
            "uptime_kuma",
            payload.model_dump(exclude_none=True),
        )
    )


@integrations_bp.route("/sentry/<int:route_id>", methods=["POST"])
def sentry_webhook(route_id):
    """Receive signed webhooks from Sentry Internal Integration."""
    try:
        route = routes_repo.get_route(route_id)
    except DoesNotExist:
        return jsonify({
            "error": "route_not_found",
            "message": "Sentry route was not found",
        }), 404

    if route.source != "sentry":
        return jsonify({
            "error": "route_source_mismatch",
            "message": "Route source must be sentry",
        }), 400

    if not route.enabled or route.deleted:
        return jsonify({
            "error": "route_disabled",
            "message": "Sentry route is disabled",
        }), 403

    if not route.team or route.team.deleted or not route.team.active:
        return jsonify({
            "error": "route_team_inactive",
            "message": "Sentry route team is inactive",
        }), 403

    if route.team.group and (
            route.team.group.deleted or not route.team.group.active
    ):
        return jsonify({
            "error": "route_group_inactive",
            "message": "Sentry route group is inactive",
        }), 403

    raw_body = request.get_data(cache=True)

    signature_error, status_code = validate_sentry_route_signature(
        route,
        raw_body,
        request.headers,
    )

    if signature_error:
        return jsonify(signature_error), status_code

    payload, error = validate_body(SentryWebhookSchema)
    if error:
        return error

    request.current_intake_route = route
    request.current_auth_type = "sentry_signature"

    return process_incoming_alerts(
        normalize_for_source(
            "sentry",
            payload.model_dump(),
            headers=dict(request.headers),
            route_config=route.integration_config or {},
        )
    )


@integrations_bp.route("/librenms", methods=["POST"])
@require_alert_token()
def librenms_webhook():
    """Receive alerts from LibreNMS API transport."""
    payload, error = validate_body(LibreNMSWebhookSchema)

    if error:
        return error

    return process_incoming_alerts(
        normalize_for_source("librenms", payload.model_dump())
    )


def process_incoming_alerts(normalized_alerts, *, process_alert=None):
    """
    Store normalized alerts and return created, updated, ignored or failed records.

    Routing decisions are intentionally delegated to upsert_alert(), because
    upsert_alert() creates an explain trace for both successful and stopped
    processing paths.
    """
    items = []
    intake_route = getattr(request, "current_intake_route", None)

    process_alert = process_alert or upsert_alert
    for alert_data in normalized_alerts:
        source = alert_data.get("source")

        if intake_route:
            # The route intake token is the routing boundary.
            # Alerts submitted with this token are forced to this route,
            # which already defines team, rotation and notification channels.
            alert_data["forced_route_id"] = intake_route.id
            alert_data["forced_team_id"] = intake_route.team.id
            alert_data["team_slug"] = intake_route.team.slug

        # A personal API token can route each item in a batch differently.
        # Count every received item once, including failures before routing.
        result = None
        try:
            result = process_alert(alert_data)
        finally:
            record_alert_received(
                source, route=intake_route or getattr(result, "matched_route", None),
            )

        item = serialize_alert_processing_result(
            result,
            status=alert_data.get("status") or "firing",
            routing_error=alert_data.get("routing_error"),
        )

        items.append(item)

    logging.getLogger("oncall.alerts").info(
        "incoming alerts processed",
        extra={
            "extra": {
                "event_type": "alert_intake",
                "source": normalized_alerts[0].get("source") if normalized_alerts else None,
                "alerts_count": len(normalized_alerts),
                "route_id": intake_route.id if intake_route else None,
                "team_id": intake_route.team.id if intake_route else None,
                "results": items,
            }
        },
    )

    return jsonify(items), _incoming_alerts_status_code(items)


def _incoming_alerts_status_code(items):
    if not items:
        return 200

    has_group = any(item.get("group_id") for item in items)

    has_failure = any(
        item.get("processing_status") == "failed"
        or item.get("outcome") == "routing_failed"
        for item in items
    )

    has_stopped = any(
        item.get("processing_status") == "stopped"
        for item in items
    )

    if has_failure and has_group:
        return 207

    if has_failure:
        return 400

    if has_stopped and not has_group:
        return 202

    return 200


@integrations_bp.route("/mattermost/actions", methods=["POST"])
def mattermost_action():
    """Handle authenticated and authorized Mattermost alert actions."""

    payload = request.json or {}
    context = payload.get("context") or {}
    alert_id = context.get("alert_id")
    channel_id = context.get("channel_id")
    action = context.get("action")
    signature = context.get("signature")

    if not alert_id or not channel_id or action not in {"acknowledge", "resolve", "shelve", "unshelve"}:
        return jsonify({"ephemeral_text": "Invalid action payload"}), 400

    try:
        channel = channels_repo.get_channel(int(channel_id))
        alert_group = alerts_repo.get_alert_group(int(alert_id))
    except (DoesNotExist, TypeError, ValueError):
        return jsonify({"ephemeral_text": "Action rejected"}), 403

    config = channel.config or {}
    if channel.channel_type != "mattermost" or not uses_mattermost_bot_api(config):
        return jsonify({"ephemeral_text": "Action rejected"}), 403

    if not verify_mattermost_action_signature(
        mattermost_callback_secret(config),
        signature,
        action,
        alert_id,
        channel_id,
    ):
        return jsonify({"ephemeral_text": "Action rejected"}), 403

    if (
        not alert_group.team_id
        or not channel.team_id
        or int(channel.team_id) != int(alert_group.team_id)
    ):
        return jsonify({"ephemeral_text": "Action rejected"}), 403

    mattermost_user_id = str(payload.get("user_id") or "").strip()
    user = users_repo.get_user_by_mattermost_id(mattermost_user_id)

    if not user or not can_respond_team(user, alert_group.team_id):
        return jsonify({"ephemeral_text": "Action rejected"}), 403

    if action == "acknowledge":
        alert = acknowledge_alert(int(alert_id), user_id=user.id, source="mattermost")
        text = f"Alert #{alert.id} acknowledged"
    elif action == "resolve":
        try:
            alert = resolve_alert(int(alert_id), user_id=user.id, source="mattermost")
        except ClassificationRequired:
            return jsonify({"ephemeral_text": ClassificationRequired.user_message})
        text = f"Alert #{alert.id} resolved"
    elif action == "shelve":
        alert, _ = shelve_alert_group(
            int(alert_id),
            user_id=user.id,
            duration_seconds=3600,
            source="mattermost",
        )
        text = f"Alert #{alert.id} shelved for 1 hour"
    else:
        alert, _ = unshelve_alert_group(
            int(alert_id),
            user_id=user.id,
            source="mattermost",
        )
        text = f"Alert #{alert.id} unshelved"

    return jsonify({
        "ephemeral_text": text,
        "skip_slack_parsing": True,
    })


@integrations_bp.route("/slack/actions", methods=["POST"])
def slack_action():
    """Handle Slack Block Kit alert actions."""
    raw_body = request.get_data(cache=True)

    try:
        result = handle_slack_action(
            raw_body=raw_body,
            timestamp=request.headers.get(
                "X-Slack-Request-Timestamp"
            ),
            signature=request.headers.get(
                "X-Slack-Signature"
            ),
        )
    except SlackActionError as exc:
        return jsonify(
            {
                "error": exc.error,
                "message": exc.message,
            }
        ), exc.status_code

    return jsonify(result)


@integrations_bp.route("/voice/rule-callback/<int:delivery_id>", methods=["POST"])
def voice_rule_callback(delivery_id):
    """Handle voice callbacks without placing credentials in the URL."""
    expected_secret = str(Config.VOICE_CALLBACK_SECRET or "")
    authorization = str(request.headers.get("Authorization") or "")
    provided_secret = (
        authorization[7:]
        if authorization.startswith("Bearer ")
        else str(request.headers.get("X-IncidentRelay-Callback-Secret") or "")
    )

    if (
        not expected_secret
        or not provided_secret
        or not hmac.compare_digest(provided_secret, expected_secret)
    ):
        return jsonify({"error": "voice callback rejected"}), 403

    delivery = UserNotificationDelivery.get_or_none(
        UserNotificationDelivery.id == delivery_id
    )

    if not delivery:
        return jsonify({"error": "notification delivery was not found"}), 404

    # A voice callback must never act on a delivery created for email/push.
    if delivery.method != "voice_call":
        return jsonify({"error": "delivery is not a voice call"}), 403

    payload = request.get_json(silent=True)

    if payload is None:
        payload = request.form.to_dict(flat=True)

    provider = create_voice_provider(
        Config.VOICE_PROVIDER,
        Config.VOICE_PROVIDER_CONFIG,
    )

    events = provider.parse_callback(
        payload=payload or {},
        headers=dict(request.headers),
        raw_body=request.get_data(),
        query_args=request.args.to_dict(flat=True),
    )

    if not events:
        return jsonify({"status": "ignored", "events": 0})

    processed = []

    for event in events:
        processed.append(
            _process_voice_rule_callback_event(delivery, event)
        )

    return jsonify(
        {
            "status": "processed",
            "events": processed,
        }
    )


def _process_voice_rule_callback_event(delivery, event):
    """Record a voice callback and execute only authorized group actions."""
    delivery.provider_status = event.status
    delivery.provider_payload = event.raw
    delivery.updated_at = utc_now()
    delivery.save(only=[
        UserNotificationDelivery.provider_status,
        UserNotificationDelivery.provider_payload,
        UserNotificationDelivery.updated_at,
    ])

    # UserNotificationDelivery owns an AlertGroup, not a child Alert.
    group = delivery.group
    user = delivery.user
    action = None

    if event.action in {"acknowledge", "resolve"}:
        action = event.action
    elif event.digit:
        action = {
            "1": "acknowledge",
            "2": "resolve",
        }.get(str(event.digit))

    authorized = bool(
        user
        and user.active
        and not user.deleted
        and group
        and group.team_id
        and can_respond_team(user, group.team_id)
    )
    rejection_reason = "access_denied" if action and not authorized else None

    alerts_repo.create_alert_event(
        group_id=group.id,
        event_type=f"voice_{event.event_type}",
        message=_voice_rule_event_message(delivery, event, action),
        user_id=user.id if user else None,
    )

    if rejection_reason:
        logging.getLogger("oncall.alerts").warning(
            "unauthorized voice callback action skipped",
            extra={"extra": {
                "event_type": "voice_action_rejected",
                "delivery_id": delivery.id,
                "alert_group_id": group.id,
                "user_id": getattr(user, "id", None),
                "action": action,
            }},
        )
    elif action == "acknowledge":
        acknowledge_alert(group.id, user_id=user.id, source="voice")
    elif action == "resolve":
        try:
            resolve_alert(group.id, user_id=user.id, source="voice")
        except ClassificationRequired:
            rejection_reason = "classification_required"

    return {
        "call_id": event.call_id,
        "event_type": event.event_type,
        "status": event.status,
        "digit": event.digit,
        "action": None if rejection_reason else action,
        "action_rejected": rejection_reason is not None,
        "rejection_reason": rejection_reason,
        "alert_group_id": group.id,
        "delivery_id": delivery.id,
    }


def _voice_rule_event_message(delivery, event, action):
    parts = [
        f"Voice notification rule delivery #{delivery.id}",
        f"event={event.event_type}",
    ]

    if event.status:
        parts.append(f"status={event.status}")

    if event.digit:
        parts.append(f"digit={event.digit}")

    if action:
        parts.append(f"action={action}")

    return ", ".join(parts)

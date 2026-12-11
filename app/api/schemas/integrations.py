from typing import Annotated, Any, Dict, List, Literal

from pydantic import BeforeValidator, ConfigDict, Field, model_validator

from app.api.schemas.base import ApiModel
from app.services.integrations.normalizers.slack import slack_webhook_fields


def _empty_dict_if_none(value):
    """Treat explicit JSON null like an omitted optional mapping."""
    return {} if value is None else value


StringPayloadMap = Annotated[
    dict[str, str],
    BeforeValidator(_empty_dict_if_none),
]
PayloadMap = Annotated[
    Dict[str, Any],
    BeforeValidator(_empty_dict_if_none),
]


class AlertmanagerAlertSchema(ApiModel):
    """
    Validate one Alertmanager alert.
    """

    model_config = ConfigDict(extra="ignore")

    status: str = "firing"
    labels: StringPayloadMap = Field(default_factory=dict)
    annotations: StringPayloadMap = Field(default_factory=dict)
    startsAt: str | None = None
    endsAt: str | None = None
    generatorURL: str | None = None
    fingerprint: str | None = None


class AlertmanagerWebhookSchema(ApiModel):
    """
    Validate Alertmanager webhook payload.
    """

    model_config = ConfigDict(extra="ignore")

    receiver: str | None = None
    status: str = "firing"
    alerts: list[AlertmanagerAlertSchema]
    groupLabels: StringPayloadMap = Field(default_factory=dict)
    commonLabels: StringPayloadMap = Field(default_factory=dict)
    commonAnnotations: StringPayloadMap = Field(default_factory=dict)
    externalURL: str | None = None
    version: str | None = None
    groupKey: str | None = None
    truncatedAlerts: int | None = None
    generatorURL: str | None = None
    silenceURL: str | None = None
    dashboardURL: str | None = None
    panelURL: str | None = None


class GrafanaAlertSchema(ApiModel):
    """Validate one Grafana Alerting alert instance."""

    model_config = ConfigDict(extra="allow")

    status: str = "firing"
    labels: PayloadMap = Field(default_factory=dict)
    annotations: PayloadMap = Field(default_factory=dict)

    startsAt: str | None = None
    endsAt: str | None = None

    generatorURL: str | None = None
    fingerprint: str | None = None
    silenceURL: str | None = None
    dashboardURL: str | None = None
    panelURL: str | None = None

    values: PayloadMap = Field(default_factory=dict)
    valueString: str | None = None


class GrafanaWebhookSchema(ApiModel):
    """Validate a Grafana Alerting webhook payload."""

    model_config = ConfigDict(extra="allow")

    receiver: str | None = None
    status: str = "firing"
    orgId: int | str | None = None

    alerts: List[GrafanaAlertSchema] = Field(min_length=1)

    groupLabels: PayloadMap = Field(default_factory=dict)
    commonLabels: PayloadMap = Field(default_factory=dict)
    commonAnnotations: PayloadMap = Field(default_factory=dict)

    externalURL: str | None = None
    version: str | None = None
    groupKey: str | None = None
    truncatedAlerts: int | None = None

    title: str | None = None
    state: str | None = None
    message: str | None = None


class OpenSearchWebhookSchema(ApiModel):
    """Custom OpenSearch Alerting action JSON (not a raw search response)."""

    model_config = ConfigDict(extra="allow")

    monitor_id: str | int | None = None
    trigger_id: str | int | None = None
    monitor: PayloadMap = Field(default_factory=dict)
    trigger: PayloadMap = Field(default_factory=dict)
    ctx: PayloadMap = Field(default_factory=dict)
    labels: PayloadMap = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_identity(self):
        data = self.model_dump(exclude_none=True)
        from app.services.integrations.normalizers.search_alerting_common import provider_value
        if not provider_value(data, "monitor_id", ("monitor", "id"), ("ctx", "monitor", "id")):
            raise ValueError("OpenSearch payload requires monitor_id")
        if not provider_value(data, "trigger_id", ("trigger", "id"), ("ctx", "trigger", "id")):
            raise ValueError("OpenSearch payload requires trigger_id")
        return self


class KibanaWebhookSchema(ApiModel):
    """One Kibana per-alert webhook, not an aggregate alert summary."""

    model_config = ConfigDict(extra="allow")

    rule_id: str | int | None = None
    alert_id: str | int | None = None
    rule: PayloadMap = Field(default_factory=dict)
    alert: PayloadMap = Field(default_factory=dict)
    labels: PayloadMap = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_identity(self):
        data = self.model_dump(exclude_none=True)
        from app.services.integrations.normalizers.search_alerting_common import provider_value
        if not provider_value(data, "rule_id", ("rule", "id")):
            raise ValueError("Kibana payload requires rule_id")
        if not provider_value(data, "alert_id", ("alert", "id")):
            raise ValueError("Kibana payload requires alert_id")
        return self


class ZabbixWebhookSchema(ApiModel):
    """Validate Zabbix webhook payload at envelope level."""

    # Zabbix media types are often customized with additional macro fields.
    # Keep known fields typed, but allow extra parameters to pass through
    # to the normalizer.
    model_config = ConfigDict(extra="allow")

    event_id: str | None = None
    eventid: str | None = None

    trigger_id: str | None = None
    triggerid: str | None = None

    title: str | None = None
    subject: str | None = None
    name: str | None = None
    event_name: str | None = None
    trigger_name: str | None = None
    problem_name: str | None = None

    message: str | None = None
    description: str | None = None
    opdata: str | None = None

    severity: str | None = None
    event_severity: str | None = None
    trigger_severity: str | None = None

    status: str | None = None
    event_status: str | None = None

    team: str | None = None

    host: str | None = None
    host_name: str | None = None
    hostname: str | None = None

    labels: PayloadMap = Field(default_factory=dict)

    # Can be a dict, a Zabbix EVENT.TAGSJSON array, or sometimes a raw string.
    tags: Any = None
    event_tag: Any = None
    event_tags: Any = None
    tags_json: Any = None

    fingerprint: str | None = None

    event_link: str | None = None
    event_url: str | None = None
    problem_url: str | None = None
    trigger_url: str | None = None
    zabbix_url: str | None = None

    @model_validator(mode="after")
    def validate_not_empty(self):
        has_identity = bool(
            self.event_id
            or self.eventid
            or self.trigger_id
            or self.triggerid
            or self.fingerprint
        )

        has_content = bool(
            self.title
            or self.subject
            or self.name
            or self.event_name
            or self.trigger_name
            or self.problem_name
            or self.message
            or self.description
            or self.opdata
            or self.event_link
            or self.event_url
            or self.problem_url
            or self.trigger_url
        )

        has_labels = bool(self.labels or self.tags)

        if not (has_identity or has_content or has_labels):
            raise ValueError(
                "Zabbix webhook payload must contain at least one of: "
                "event_id, trigger_id, fingerprint, title, subject, "
                "event_name, trigger_name, problem_name, message, description, "
                "opdata, labels or tags"
            )

        return self


class DatadogWebhookSchema(ApiModel):
    """Validate a Datadog Webhooks integration payload."""

    # Datadog payloads are user-configurable. Keep the common IncidentRelay
    # template fields typed while preserving any additional Datadog variables.
    model_config = ConfigDict(extra="allow")

    title: str | None = None
    alert_title: str | None = None
    event_title: str | None = None
    message: str | None = None
    text_only_msg: str | None = None
    event_msg: str | None = None

    alert_id: str | int | None = None
    event_id: str | int | None = None
    id: str | int | None = None
    alert_cycle_key: str | None = None
    aggreg_key: str | None = None
    alert_transition: str | None = None
    alert_type: str | None = None
    alert_priority: str | None = None
    alert_scope: str | None = None

    hostname: str | None = None
    link: str | None = None
    tags: Any = None
    labels: PayloadMap = Field(default_factory=dict)
    team: str | None = None

    @model_validator(mode="after")
    def validate_not_empty(self):
        payload = self.model_dump(exclude_none=True)

        # model_dump includes default empty labels. Ignore it when deciding
        # whether the sender supplied any useful content.
        if payload.get("labels") == {}:
            payload.pop("labels", None)

        if not payload:
            raise ValueError(
                "Datadog webhook payload must contain at least one field"
            )

        return self


class GoogleMonitoringIncidentSchema(ApiModel):
    """Fields used from a version 1.2 Cloud Monitoring incident."""

    model_config = ConfigDict(extra="allow")

    incident_id: str = Field(min_length=1)
    scoping_project_id: str = Field(min_length=1)
    state: Literal["open", "closed"]
    policy_name: str | None = None
    condition_name: str | None = None
    summary: str | None = None
    severity: str | None = None
    resource: dict[str, Any] | None = None
    resource_display_name: str | None = None
    resource_name: str | None = None
    url: str | None = None


class GoogleCloudMonitoringWebhookSchema(ApiModel):
    """Validate a direct Cloud Monitoring webhook, not a Pub/Sub envelope."""

    model_config = ConfigDict(extra="allow")

    version: Literal["1.2"]
    incident: GoogleMonitoringIncidentSchema


class AzureMonitorWebhookSchema(ApiModel):
    """Validate Azure Monitor Common Alert Schema payload."""

    model_config = ConfigDict(extra="allow")

    schemaId: str
    data: Dict[str, Any]

    @model_validator(mode="after")
    def validate_common_alert_schema(self):
        schema_id = str(self.schemaId or "").strip()

        if schema_id.lower() != "azuremonitorcommonalertschema":
            raise ValueError(
                "Azure Monitor Common Alert Schema is required"
            )

        essentials = self.data.get("essentials")

        if not isinstance(essentials, dict):
            raise ValueError(
                "Azure Monitor payload must contain data.essentials"
            )

        if not (
            str(essentials.get("alertId") or "").strip()
            or str(essentials.get("alertRule") or "").strip()
        ):
            raise ValueError(
                "Azure Monitor essentials must contain "
                "alertId or alertRule"
            )

        if not str(
            essentials.get("monitorCondition") or ""
        ).strip():
            raise ValueError(
                "Azure Monitor essentials must contain "
                "monitorCondition"
            )

        return self


class CloudRuSmnEnvelopeSchema(ApiModel):
    """Validate a Cloud.ru SMN HTTP/HTTPS message envelope."""

    model_config = ConfigDict(extra="allow")

    type: str = Field(
        pattern=r"^(Notification|SubscriptionConfirmation|UnsubscribeConfirmation)$"
    )
    message_id: str = Field(min_length=1)
    topic_urn: str = Field(min_length=1)
    message: Any
    timestamp: str = Field(min_length=1)
    signature_version: str = Field(pattern=r"^[vV]1$")
    signature: str = Field(min_length=1)
    signing_cert_url: str = Field(min_length=1)
    subject: str | None = None
    subscribe_url: str | None = None
    unsubscribe_url: str | None = None

    @model_validator(mode="after")
    def validate_confirmation_fields(self):
        if self.type in {"SubscriptionConfirmation", "UnsubscribeConfirmation"}:
            if not str(self.subscribe_url or "").strip():
                raise ValueError("subscribe_url is required for SMN confirmation messages")
        return self


class NewRelicWebhookSchema(ApiModel):
    """Validate a New Relic Alerts Workflows webhook payload."""

    # Workflow webhook templates are customizable. Keep well-known fields typed
    # and preserve additional New Relic variables for normalization/routing.
    model_config = ConfigDict(extra="allow")

    issue_id: str | int | None = None
    issueId: str | int | None = None
    title: str | None = None
    issue_title: str | None = None
    issueTitle: str | None = None
    message: str | None = None
    description: str | None = None
    state: str | None = None
    status: str | None = None
    priority: str | None = None
    severity: str | None = None
    issue_url: str | None = None
    issuePageUrl: str | None = None
    condition_name: str | None = None
    policy_name: str | None = None
    entity_guid: str | None = None
    entity_name: str | None = None
    entity_type: str | None = None
    labels: PayloadMap = Field(default_factory=dict)
    tags: Any = None
    team: str | None = None
    accumulations: PayloadMap = Field(default_factory=dict)
    entitiesData: PayloadMap = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_not_empty(self):
        payload = self.model_dump(exclude_none=True)
        for key in ("labels", "accumulations", "entitiesData"):
            if payload.get(key) == {}:
                payload.pop(key, None)

        if not payload:
            raise ValueError(
                "New Relic webhook payload must contain at least one field"
            )

        return self


class NagiosWebhookSchema(ApiModel):
    """Validate a Nagios Core/XI host or service notification payload."""

    model_config = ConfigDict(extra="allow")

    notification_type: str | None = None
    host_name: str | None = None
    hostname: str | None = None
    host_alias: str | None = None
    host_address: str | None = None
    host_state: str | None = None
    host_output: str | None = None
    long_host_output: str | None = None
    service_description: str | None = None
    service_state: str | None = None
    service_output: str | None = None
    long_service_output: str | None = None
    state_type: str | None = None
    event_link: str | None = None
    team: str | None = None
    labels: PayloadMap = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_host_identity(self):
        payload = self.model_dump(exclude_none=True)
        canonical = {
            str(key).strip().lower().replace("-", "_"): value
            for key, value in payload.items()
        }

        host = (
            canonical.get("host_name")
            or canonical.get("hostname")
            or canonical.get("host")
        )
        if not str(host or "").strip():
            raise ValueError(
                "Nagios webhook payload must contain host_name or hostname"
            )

        return self


class UptimeKumaWebhookSchema(ApiModel):
    """Validate the standard Uptime Kuma Webhook payload."""

    model_config = ConfigDict(extra="allow")

    heartbeat: Dict[str, Any] | None = None
    monitor: Dict[str, Any] | None = None
    msg: str | None = None

    # Optional IncidentRelay extensions for custom Uptime Kuma webhook bodies.
    title: str | None = None
    message: str | None = None
    severity: str | None = None
    status: str | int | None = None
    team: str | None = None
    labels: PayloadMap = Field(default_factory=dict)
    event_link: str | None = None
    monitor_url: str | None = None
    monitor_id: str | int | None = None
    monitor_type: str | None = None
    name: str | None = None

    @model_validator(mode="after")
    def validate_not_empty(self):
        if not (
            self.heartbeat
            or self.monitor
            or str(self.msg or "").strip()
            or str(self.message or "").strip()
            or str(self.title or "").strip()
        ):
            raise ValueError(
                "Uptime Kuma webhook payload must contain heartbeat, monitor or msg"
            )

        return self


class YandexMoniumWebhookSchema(ApiModel):
    """Accept the normalized event produced by the Monium Cloud Function."""

    title: str = Field(min_length=1, max_length=255)
    external_id: str = Field(min_length=1)
    fingerprint: str = Field(pattern=r"^monium:[0-9a-f]{64}$")
    status: Literal["firing", "resolved"]
    severity: Literal["critical", "warning", "info"]
    message: str = ""
    labels: StringPayloadMap = Field(default_factory=dict)
    details: PayloadMap = Field(default_factory=dict)


class GenericWebhookSchema(ApiModel):
    """Validate generic or PagerDuty Events API v2-compatible payloads."""

    # Generic senders frequently add custom fields. PagerDuty Events API v2
    # also has nested payload, links, images and client metadata. Preserve all
    # of them in the raw alert payload instead of silently dropping them.
    model_config = ConfigDict(extra="allow")

    # IncidentRelay generic webhook fields.
    title: str | None = Field(default=None, min_length=1, max_length=255)
    message: str | None = None
    severity: str | None = None
    status: str | None = None
    team: str | None = None
    labels: PayloadMap = Field(default_factory=dict)
    fingerprint: str | None = None
    external_id: str | None = None

    event_link: str | None = None
    event_url: str | None = None
    alert_url: str | None = None
    source_url: str | None = None
    dashboard_url: str | None = None
    runbook_url: str | None = None

    # PagerDuty Events API v2-compatible fields. The route intake token is
    # supplied as routing_key when this format is used.
    routing_key: str | None = None
    event_action: str | None = None
    dedup_key: str | None = None
    payload: Dict[str, Any] | None = None
    links: List[Dict[str, Any]] = Field(default_factory=list)
    images: List[Dict[str, Any]] = Field(default_factory=list)
    client: str | None = None
    client_url: str | None = None

    @model_validator(mode="before")
    @classmethod
    def parse_slack_message(cls, data):
        if not isinstance(data, dict) or data.get("event_action") or data.get("title") is not None:
            return data
        if not any(key in data for key in ("text", "attachments", "blocks")):
            return data
        defaults = slack_webhook_fields(data)
        result = {**defaults, **data}
        result["title"] = defaults.get("title")
        if "labels" in defaults and isinstance(data.get("labels"), dict):
            result["labels"] = {**defaults["labels"], **data["labels"]}
        return result

    @model_validator(mode="after")
    def validate_supported_format(self):
        action = str(self.event_action or "").strip().lower()

        if action:
            if action not in {"trigger", "acknowledge", "resolve"}:
                raise ValueError(
                    "event_action must be trigger, acknowledge or resolve"
                )

            if not str(self.routing_key or "").strip():
                raise ValueError(
                    "routing_key is required for PagerDuty Events API v2 payloads"
                )

            if action in {"acknowledge", "resolve"}:
                if not str(self.dedup_key or "").strip():
                    raise ValueError(
                        "dedup_key is required for acknowledge and resolve events"
                    )
                return self

            event_payload = self.payload or {}
            missing = [
                key
                for key in ("summary", "source", "severity")
                if not str(event_payload.get(key) or "").strip()
            ]

            if missing:
                raise ValueError(
                    "PagerDuty trigger payload is missing required fields: "
                    + ", ".join(missing)
                )

            severity = str(event_payload.get("severity") or "").strip().lower()
            if severity not in {"critical", "error", "warning", "info"}:
                raise ValueError(
                    "PagerDuty payload.severity must be critical, error, warning or info"
                )

            return self

        if not str(self.title or "").strip():
            raise ValueError(
                "Webhook payload must contain a title, a Slack message with text, "
                "or a PagerDuty Events API v2 event_action"
            )

        return self


class RmonWebhookSchema(ApiModel):
    """Validate an RMON alert payload."""

    model_config = ConfigDict(extra="allow")

    title: str = Field(min_length=1, max_length=255)
    message: str | None = None
    severity: str | None = None
    status: str | None = None

    fingerprint: str | None = None
    external_id: str | int | None = None

    team: str | None = None
    labels: PayloadMap = Field(default_factory=dict)

    runbook: str | None = None
    runbook_url: str | None = None
    event_link: str | None = None

    rmon_name: str | None = None

    check_id: str | int | None = None
    multi_check_id: str | int | None = None
    state_id: str | int | None = None

    check_name: str | None = None
    check_type: str | None = None
    target: str | None = None

    agent: str | None = None
    region: str | None = None
    country: str | None = None


class SentryWebhookSchema(ApiModel):
    """Validate Sentry integration webhook payload."""

    model_config = ConfigDict(extra="allow")

    action: str | None = None
    actor: Dict[str, Any] | None = None
    installation: Dict[str, Any] | None = None
    data: PayloadMap = Field(default_factory=dict)


class LibreNMSWebhookSchema(ApiModel):
    """Validate LibreNMS API transport payload."""

    model_config = ConfigDict(extra="allow")

    id: str | int | None = None
    uid: str | None = None
    alert_id: str | int | None = None
    alert_uid: str | None = None
    external_id: str | int | None = None

    title: str | None = None
    subject: str | None = None
    name: str | None = None
    rule: str | None = None

    message: str | None = None
    msg: str | None = None
    description: str | None = None
    alert_notes: str | None = None

    state: str | int | None = None
    status: str | None = None
    severity: str | None = None

    hostname: str | None = None
    display: str | None = None
    sysName: str | None = None
    device_id: str | int | None = None
    ip: str | None = None
    os: str | None = None
    type: str | None = None
    hardware: str | None = None
    version: str | None = None
    location: str | None = None

    timestamp: str | None = None
    elapsed: str | None = None
    proc: str | None = None

    team: str | None = None
    labels: PayloadMap = Field(default_factory=dict)

    fingerprint: str | None = None
    event_link: str | None = None
    event_url: str | None = None
    alert_url: str | None = None
    source_url: str | None = None
    device_url: str | None = None
    librenms_url: str | None = None

    faults: Any = None
    contacts: Any = None
    applications: Any = None

    @model_validator(mode="after")
    def validate_not_empty(self):
        has_identity = bool(
            self.external_id
            or self.id
            or self.uid
            or self.alert_id
            or self.alert_uid
            or self.fingerprint
        )
        has_content = bool(
            self.title
            or self.subject
            or self.name
            or self.rule
            or self.message
            or self.msg
            or self.description
            or self.hostname
            or self.display
            or self.sysName
        )
        has_labels = bool(self.labels)

        if not (has_identity or has_content or has_labels):
            raise ValueError(
                "LibreNMS webhook payload must contain at least one of: "
                "id, uid, alert_id, title, name, rule, message, msg, "
                "description, hostname, display, sysName, fingerprint or labels"
            )

        return self


class AwsSnsEnvelopeSchema(ApiModel):
    """Validate an Amazon SNS HTTP/HTTPS message envelope."""

    model_config = ConfigDict(
        extra="allow",
        populate_by_name=True,
    )

    message_type: str = Field(
        alias="Type",
        pattern=(
            r"^(Notification|SubscriptionConfirmation|"
            r"UnsubscribeConfirmation)$"
        ),
    )
    message_id: str = Field(
        alias="MessageId",
        min_length=1,
    )
    topic_arn: str = Field(
        alias="TopicArn",
        min_length=1,
    )
    message: str = Field(
        alias="Message",
    )
    timestamp: str = Field(
        alias="Timestamp",
        min_length=1,
    )
    signature_version: str = Field(
        alias="SignatureVersion",
        pattern=r"^[12]$",
    )
    signature: str = Field(
        alias="Signature",
        min_length=1,
    )
    signing_cert_url: str = Field(
        alias="SigningCertURL",
        min_length=1,
    )

    subject: str | None = Field(
        default=None,
        alias="Subject",
    )
    token: str | None = Field(
        default=None,
        alias="Token",
    )
    subscribe_url: str | None = Field(
        default=None,
        alias="SubscribeURL",
    )
    unsubscribe_url: str | None = Field(
        default=None,
        alias="UnsubscribeURL",
    )
    message_attributes: PayloadMap = Field(
        default_factory=dict,
        alias="MessageAttributes",
    )

    @model_validator(mode="after")
    def validate_confirmation_fields(self):
        if self.message_type in {
            "SubscriptionConfirmation",
            "UnsubscribeConfirmation",
        }:
            if not self.token:
                raise ValueError(
                    "Token is required for an SNS confirmation message"
                )

            if not self.subscribe_url:
                raise ValueError(
                    "SubscribeURL is required for an SNS confirmation message"
                )

        return self

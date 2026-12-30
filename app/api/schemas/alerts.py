from datetime import timedelta, timezone
from typing import Annotated, Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import (
    AwareDatetime, Field, PrivateAttr, StringConstraints, ValidationInfo, field_validator, model_validator,
)
from pydantic_core import PydanticCustomError

from app.api.schemas.base import ApiModel
from app.modules.alert_label_query import KEY, MAX_LENGTH, Expression, LabelQueryError, parse_label_query
from app.modules.db.alert_search import parse_label_search
from app.modules.db.query_filters import normalize_filter_values
from app.services.alerts.review_policy import AlertClassification


class AlertReviewVersion(ApiModel):
    version: int = Field(ge=0)


class AlertClassificationUpdate(AlertReviewVersion):
    classification: AlertClassification
    note: str | None = Field(default=None, max_length=5000)
    canonical_group_id: int | None = Field(default=None, gt=0)
    incident_id: int | None = Field(default=None, gt=0)
    create_incident: bool = False

    @model_validator(mode="after")
    def check_target(self):
        if self.classification == "duplicate":
            if self.create_incident or (self.canonical_group_id is None) == (self.incident_id is None):
                raise ValueError("Select exactly one canonical AlertGroup or Incident")
        elif self.classification == "incident":
            if self.canonical_group_id or self.create_incident == (self.incident_id is not None):
                raise ValueError("Choose an existing Incident or create one")
        elif self.canonical_group_id or self.incident_id or self.create_incident:
            raise ValueError("A target applies only to incident or duplicate classification")
        return self


class AlertActivityQuerySchema(ApiModel):
    """Filters for the cross-group recent activity feed."""

    team_id: int | None = Field(default=None, ge=1)
    limit: int = Field(default=6, ge=1, le=25)


class AnalyticsTimezoneQuery(ApiModel):
    """Validate the timezone used for analytics and its drill-down."""

    timezone: str = Field(default="UTC", min_length=1, max_length=64)

    @field_validator("timezone")
    @classmethod
    def valid_timezone(cls, value):
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as error:
            raise ValueError("Unknown IANA timezone") from error
        return value


class AlertAnalyticsQuerySchema(AnalyticsTimezoneQuery):
    """Validate Alert Analytics v1 query parameters."""

    team_id: int | None = Field(default=None, ge=1)
    days: int = Field(default=30, ge=1, le=365)
    limit: int = Field(default=10, ge=1, le=50)


class AlertAnalyticsSelectionQuerySchema(AnalyticsTimezoneQuery):
    """Select the exact records behind a period metric or heatmap cell."""

    team_id: int | None = Field(default=None, ge=1)
    since: AwareDatetime
    until: AwareDatetime
    metric: Literal[
        "alert_groups", "occurrences", "ack_rate", "mtta", "mttr", "resolved_without_ack"
    ]
    alertname: (
        Annotated[str, StringConstraints(strip_whitespace=False, min_length=1, max_length=5000)]
        | None
    ) = None
    weekday: int | None = Field(default=None, ge=0, le=6)
    hour: int | None = Field(default=None, ge=0, le=23)
    page: int = Field(default=1, ge=1, le=1000000)
    page_size: int = Field(default=25, ge=1, le=100)

    @field_validator("since", "until", mode="before")
    @classmethod
    def iso_timestamp(cls, value):
        if not isinstance(value, str) or "T" not in value:
            raise ValueError("Use an ISO timestamp with a timezone")
        return value

    @model_validator(mode="after")
    def valid_selection(self):
        if not timedelta(0) < self.until - self.since <= timedelta(days=365):
            raise ValueError("Select a positive window of at most 365 days")
        if (self.weekday is None) != (self.hour is None):
            raise ValueError("Supply both weekday and hour")
        if self.weekday is not None and self.metric != "alert_groups":
            raise ValueError("Heatmap cells select newly created alert groups")
        if self.alertname is not None and self.metric != "occurrences":
            raise ValueError("Alert names select saved occurrences")
        self.since = self.since.astimezone(timezone.utc).replace(tzinfo=None)
        self.until = self.until.astimezone(timezone.utc).replace(tzinfo=None)
        return self


class AlertEventListQuerySchema(ApiModel):
    """Pagination for alert event history."""

    page: int = Field(default=1, ge=1)
    page_size: int = Field(default=50, ge=1, le=100)


class AlertDetailQuerySchema(ApiModel):
    """Optional event pagination embedded in alert-group details."""

    events_page: int | None = Field(default=None, ge=1)
    events_page_size: int | None = Field(default=None, ge=1, le=100)


class AlertLabelSuggestionsQuerySchema(ApiModel):
    """Validate exact, case-sensitive label prefixes without trimming values."""

    team_id: int | None = Field(default=None, ge=1, le=2**63 - 1)
    service_id: list[Annotated[int, Field(ge=1, le=2**63 - 1)]] = Field(default_factory=list)
    key: Annotated[str, StringConstraints(strip_whitespace=False, max_length=MAX_LENGTH)] | None = None
    prefix: Annotated[str, StringConstraints(strip_whitespace=False, max_length=MAX_LENGTH)] = ""

    @field_validator("service_id", mode="before")
    @classmethod
    def repeated_services(cls, value):
        return value if isinstance(value, list) else [value]

    @field_validator("key")
    @classmethod
    def valid_label_key(cls, value):
        if value is not None and not KEY.fullmatch(value):
            raise ValueError("Invalid label key")
        return value


class AlertListQuerySchema(ApiModel):
    """Validate alert group list query parameters."""

    team_id: int | None = Field(default=None, ge=1)
    status: list[str] = Field(default_factory=list)
    source: list[str] = Field(default_factory=list)
    severity: list[str] = Field(default_factory=list)
    priority: list[str] = Field(default_factory=list)
    classification: list[AlertClassification | Literal["none", "review_required"]] = Field(default_factory=list)
    service_id: list[int] = Field(default_factory=list)
    service_slug: str | None = Field(default=None, min_length=1, max_length=120)
    service_status: str | None = Field(default=None, min_length=1, max_length=120)
    service_criticality: str | None = Field(default=None, min_length=1, max_length=120)
    search_mode: Literal["labels"] | None = None
    search: str | None = Field(default=None, max_length=MAX_LENGTH)
    _label_query: Expression | None = PrivateAttr(default=None)
    assigned_to_me: bool = False
    involvement: Literal["assigned", "responder", "stakeholder", "any"] | None = None
    shelved: bool = False
    incident_draft: bool = False
    page: int = Field(default=1, ge=1)
    page_size: int = Field(default=25, ge=1, le=100)
    sort: str = Field(
        default="activity",
        pattern=r"^(id|status|title|severity|priority|team|assignee|created|last_seen|activity|reminders)$",
    )
    order: str = Field(default="desc", pattern=r"^(asc|desc)$")
    include_merged: bool = False

    @field_validator("classification", mode="before")
    @classmethod
    def normalize_classifications(cls, value: Any) -> list[str]:
        """Accept repeated or comma-separated outcomes, like the other inbox filters."""
        return normalize_filter_values(value)

    @field_validator("search")
    @classmethod
    def validate_label_search(cls, value: str | None, info: ValidationInfo) -> str | None:
        """Keep legacy quoted values separate from compound expressions."""
        if info.data.get("search_mode") is None:
            parse_label_search(value)
        return value

    @model_validator(mode="after")
    def parse_expression(self):
        """Validate once and keep the parsed tree out of the public schema."""
        if self.search_mode == "labels":
            try:
                self._label_query = parse_label_query(self.search or "")
            except LabelQueryError as error:
                raise PydanticCustomError(
                    "label_query", "Invalid label expression",
                    {"code": error.code, "position": error.position},
                ) from error
        return self

    @property
    def label_query(self) -> Expression | None:
        return self._label_query

    @field_validator("status", "source", "severity", "priority", mode="before")
    @classmethod
    def normalize_string_list(cls, value: Any) -> list[str]:
        if value is None or value == "":
            return []

        values = value if isinstance(value, list) else [value]
        result = []

        for item in values:
            item = str(item).strip()
            if item:
                result.append(item)

        return result

    @field_validator("service_id", mode="before")
    @classmethod
    def normalize_int_list(cls, value: Any) -> list[int]:
        if value is None or value == "":
            return []

        values = value if isinstance(value, list) else [value]
        result = []

        for item in values:
            if item is None or item == "":
                continue
            result.append(int(item))

        return result


class AlertGroupCreateSchema(ApiModel):
    """Validate explicit manual AlertGroup creation."""

    team_id: int = Field(ge=1)
    service_id: int | None = Field(default=None, ge=1)
    title: str = Field(min_length=1, max_length=500)
    message: str | None = Field(default=None, max_length=5000)
    severity: str = Field(default="critical", pattern=r"^(critical|high|medium|low|warning|info)$")
    priority: str | None = Field(default=None, pattern=r"^p[1-5]$")
    notify: bool = True

    @field_validator("title", "message", mode="before")
    @classmethod
    def strip_text(cls, value):
        if value is None:
            return value
        return str(value).strip()


class AlertShelveSchema(ApiModel):
    """Validate one temporary AlertGroup shelf request."""

    duration_seconds: int = Field(default=3600, ge=60, le=604800)
    reason: str | None = Field(default=None, max_length=1000)

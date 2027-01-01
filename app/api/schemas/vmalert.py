"""Alertmanager API v2 batches emitted by VictoriaMetrics vmalert."""

from typing import Annotated

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, RootModel, field_validator, model_validator


class VMAlertItem(BaseModel):
    """Validate a notifier item without trimming label values used for identity."""

    model_config = ConfigDict(extra="ignore")

    labels: dict[str, str] = Field(min_length=1)
    annotations: dict[str, str] = Field(default_factory=dict)
    startsAt: AwareDatetime | None = None
    endsAt: AwareDatetime | None = None
    generatorURL: str | None = None

    @field_validator("labels")
    @classmethod
    def check_labels(cls, labels):
        if not labels.get("alertname", "").strip() or "" in labels:
            raise ValueError("Expected named labels and a non-empty alertname")
        return labels

    @field_validator("startsAt", "endsAt", mode="before")
    @classmethod
    def check_timestamp(cls, value):
        if value is not None and (not isinstance(value, str) or "T" not in value):
            raise ValueError("Expected an RFC 3339 timestamp")
        return value

    @model_validator(mode="after")
    def check_interval(self):
        if self.startsAt and self.endsAt and self.endsAt < self.startsAt:
            raise ValueError("endsAt precedes startsAt")
        return self


class VMAlertBatch(RootModel[Annotated[list[VMAlertItem], Field(min_length=1, max_length=1000)]]):
    """Validate the entire array before routing its first item."""

    def normalization_payload(self):
        """Adapt the native array to the shared object-based normalizer registry."""
        return {"alerts": self.model_dump(mode="json", exclude_none=True)}

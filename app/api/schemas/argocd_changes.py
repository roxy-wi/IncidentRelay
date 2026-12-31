"""Bounded Argo CD Notifications sync payloads."""

from datetime import datetime
from typing import Annotated, Literal

from pydantic import Field, field_validator, model_validator

from app.api.schemas.change_events import ChangeEventInput, Name, StrictInput

Namespace = Annotated[str, Field(max_length=63, pattern=r"^[a-z0-9]([-a-z0-9]*[a-z0-9])?$")]
Application = Annotated[str, Field(max_length=253, pattern=r"^[a-z0-9]([-a-z0-9.]*[a-z0-9])?$")]


class ArgoCDSync(StrictInput):
    """Report one operation phase without sending manifests or repository credentials."""

    namespace: Namespace
    application: Application
    uid: Name
    phase: Literal["Running", "Succeeded", "Failed", "Error"]
    started_at: datetime
    finished_at: datetime | None = None
    revision: Name | None = None
    application_url: Annotated[str, Field(max_length=2048)] | None = None

    @field_validator("started_at", "finished_at", mode="before")
    @classmethod
    def timestamp(cls, value):
        return ChangeEventInput.event_time(value) if value is not None else None

    @field_validator("application_url")
    @classmethod
    def safe_url(cls, value):
        return ChangeEventInput.safe_url(value)

    @model_validator(mode="after")
    def check_phase(self):
        if (self.phase == "Running") != (self.finished_at is None):
            raise ValueError("Only completed syncs require finished_at")
        if self.finished_at and self.finished_at < self.started_at:
            raise ValueError("Sync ended before it started")
        return self

    def change_event(self, source, mapping, change_id, event_id):
        """Keep deployment outcome independent of subsequent application health."""
        lifecycle = {
            "Running": "change.started", "Succeeded": "change.succeeded",
            "Failed": "change.failed", "Error": "change.failed",
        }
        body = {
            "schema_version": 1,
            "source": source.source,
            "owner_team_id": source.owner_team_id,
            "change_id": change_id,
            "event_id": event_id,
            "kind": "deployment",
            "event_type": lifecycle[self.phase],
            "occurred_at": (self.finished_at or self.started_at).isoformat(),
            "environment": mapping["environment"],
            "title": f"Argo CD / {self.namespace}/{self.application}",
            "changed_service_ids": mapping["service_ids"],
            "details": self.model_dump(mode="json", exclude={"application_url"}, exclude_none=True),
        }
        if self.application_url:
            body["external_url"] = self.application_url
        return ChangeEventInput.model_validate(body)

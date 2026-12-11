from typing import Annotated, Any, ClassVar, Dict, Literal

from pydantic import Field, StringConstraints, model_validator

from app.api.schemas.base import ApiModel
from app.notifiers.types import (
    CHANNEL_TYPE_PATTERN,
    LARK_CHANNEL,
    SLACK_CHANNEL,
    WEBHOOK_STYLE_CHANNELS,
)
from app.notifiers.email.email_templates import normalize_email_html_template
from app.notifiers.email.recipients import normalize_email_recipient_config
from app.services.channel_config import (
    CHANNEL_SECRET_PLACEHOLDER,
    contains_channel_secret_placeholder,
)
from app.services.severity import normalize_severity_list


class ChannelBaseSchema(ApiModel):
    """Base schema for notification channel input."""

    allow_secret_placeholders: ClassVar[bool] = False

    team_id: int | None = Field(default=None, ge=1)
    template_id: int | None = Field(default=None, ge=1)
    name: str = Field(min_length=2, max_length=120)
    channel_type: str = Field(pattern=CHANNEL_TYPE_PATTERN)
    config: Dict[str, Any] = Field(default_factory=dict)
    enabled: bool = True

    @model_validator(mode="after")
    def validate_config(self):
        """Validate channel-specific config fields."""
        config = dict(self.config or {})

        try:
            notify_on_severities = normalize_severity_list(
                config.get("notify_on_severities")
            )
        except ValueError as exc:
            raise ValueError(f"channel notify_on_severities {exc}") from exc

        if notify_on_severities:
            config["notify_on_severities"] = notify_on_severities
        else:
            config.pop("notify_on_severities", None)

        if self.channel_type == "telegram":
            bot_token = str(config.get("bot_token") or "").strip()
            chat_id = str(config.get("chat_id") or "").strip()

            if not bot_token or not chat_id:
                raise ValueError("telegram channel requires bot_token and chat_id")

            if (
                bot_token != CHANNEL_SECRET_PLACEHOLDER
                and ":" not in bot_token
            ):
                raise ValueError("telegram bot_token must contain ':'")

            config["bot_token"] = bot_token
            config["chat_id"] = chat_id

        if self.channel_type == "max":
            import re

            for key in ("bot_token", "chat_id"):
                config[key] = str(config.get(key) or "").strip()
                if not config[key]:
                    raise ValueError(f"max channel requires {key}")
            if not re.fullmatch(r"-?[1-9]\d{0,18}", config["chat_id"]):
                raise ValueError("max chat_id must be a non-zero numeric ID")
            mode = config.get("connection_mode", "polling")
            if mode not in {"polling", "webhook"}:
                raise ValueError("max connection_mode must be polling or webhook")
            config["connection_mode"] = mode
            for key in ("actions_enabled", "polling_enabled", "comments_enabled"):
                if key in config and not isinstance(config[key], bool):
                    raise ValueError(f"max {key} must be a boolean")
            if mode == "webhook":
                secret = str(config.get("webhook_secret") or "").strip()
                if secret != CHANNEL_SECRET_PLACEHOLDER and not re.fullmatch(r"[A-Za-z0-9_-]{32,256}", secret):
                    raise ValueError("max webhook_secret requires 32-256 letters, digits, '_' or '-'")
                config["webhook_secret"] = secret
            else:
                config.pop("webhook_secret", None)

        if self.channel_type == SLACK_CHANNEL:
            configured_mode = str(config.get("mode") or "").strip()

            if configured_mode:
                mode = configured_mode
            elif config.get("bot_token") or config.get("channel_id"):
                mode = "bot_api"
            else:
                mode = "webhook"

            if mode not in {"bot_api", "webhook"}:
                raise ValueError(
                    "slack mode must be bot_api or webhook"
                )

            config["mode"] = mode

            if mode == "bot_api":
                connection_mode = str(
                    config.get("connection_mode") or "http"
                ).strip()

                if connection_mode not in {"http", "socket_mode"}:
                    raise ValueError(
                        "slack connection_mode must be http or socket_mode"
                    )

                config["connection_mode"] = connection_mode

                required = ["bot_token", "channel_id"]
                if connection_mode == "socket_mode":
                    required.append("app_token")
                else:
                    required.append("signing_secret")

                missing = [
                    name
                    for name in required
                    if not str(config.get(name) or "").strip()
                ]

                if missing:
                    raise ValueError(
                        "slack Bot API mode requires: "
                        + ", ".join(missing)
                    )

                bot_token = str(config["bot_token"]).strip()
                if (
                    bot_token != CHANNEL_SECRET_PLACEHOLDER
                    and not bot_token.startswith("xoxb-")
                ):
                    raise ValueError(
                        "slack bot_token must start with 'xoxb-'"
                    )

                config["bot_token"] = bot_token
                config["channel_id"] = str(
                    config["channel_id"]
                ).strip()

                if connection_mode == "socket_mode":
                    app_token = str(config["app_token"]).strip()
                    if (
                        app_token != CHANNEL_SECRET_PLACEHOLDER
                        and not app_token.startswith("xapp-")
                    ):
                        raise ValueError(
                            "slack app_token must start with 'xapp-'"
                        )
                    config["app_token"] = app_token
                    config.pop("signing_secret", None)
                else:
                    config["signing_secret"] = str(
                        config["signing_secret"]
                    ).strip()
                    config.pop("app_token", None)

                config.pop("webhook_url", None)

            else:
                webhook_url = str(
                    config.get("webhook_url") or ""
                ).strip()

                if not webhook_url:
                    raise ValueError(
                        "slack webhook mode requires webhook_url"
                    )

                config["webhook_url"] = webhook_url
                for key in (
                    "bot_token",
                    "channel_id",
                    "connection_mode",
                    "app_token",
                    "signing_secret",
                ):
                    config.pop(key, None)

        if self.channel_type in WEBHOOK_STYLE_CHANNELS and not config.get("webhook_url"):
            raise ValueError(f"{self.channel_type} channel requires webhook_url")

        if self.channel_type == LARK_CHANNEL:
            webhook_url = str(
                config.get("webhook_url") or ""
            ).strip()
            if not webhook_url:
                raise ValueError("lark channel requires webhook_url")
            config["webhook_url"] = webhook_url
            signing_secret = str(
                config.get("signing_secret") or ""
            ).strip()
            if signing_secret:
                config["signing_secret"] = signing_secret
            else:
                config.pop("signing_secret", None)

        if self.channel_type == "mattermost":
            secret = config.get("callback_secret")
            if secret is not None and not isinstance(secret, str):
                raise ValueError("mattermost callback_secret must be a string")
            if not (secret or "").strip():
                config.pop("callback_secret", None)
            mode = config.get("mode") or ("bot_api" if config.get("api_url") else "webhook")
            if mode == "bot_api":
                missing = [
                    name
                    for name in ["api_url", "bot_token", "channel_id"]
                    if not config.get(name)
                ]
                if missing:
                    raise ValueError(
                        f"mattermost Bot API mode requires: {', '.join(missing)}"
                    )
            if mode == "webhook" and not config.get("webhook_url"):
                raise ValueError("mattermost webhook mode requires webhook_url")

        if self.channel_type == "email":
            normalize_email_recipient_config(config)
            html_template = normalize_email_html_template(config.get("html_template"))
            if html_template:
                config["html_template"] = html_template
            else:
                config.pop("html_template", None)

        if (
            not self.allow_secret_placeholders
            and contains_channel_secret_placeholder(self.channel_type, config)
        ):
            raise ValueError(
                "channel secret placeholders are only valid during updates"
            )

        self.config = config
        return self


class ChannelCreateSchema(ChannelBaseSchema):
    """Validate notification channel creation input."""


class NotificationTemplateDraft(ApiModel):
    team_id: int = Field(ge=1)
    kind: Literal["message", "json"] = "message"
    subject: str = Field(default="", max_length=8192)
    body: Annotated[str, StringConstraints(strip_whitespace=False)] | dict | list


class NotificationTemplateInput(NotificationTemplateDraft):
    name: str = Field(min_length=1, max_length=120)
    enabled: bool = True
    version: int = Field(default=0, ge=0)


class NotificationTemplatePreview(NotificationTemplateDraft):
    alert_group_id: int | None = Field(default=None, ge=1)
    channel_id: int | None = Field(default=None, ge=1)
    channel_type: str | None = Field(default=None, pattern=CHANNEL_TYPE_PATTERN)
    email_recipient_mode: Literal["assignee", "fixed", "fallback"] | None = None
    event_type: str = Field(default="notification", min_length=1, max_length=64)


class ChannelUpdateSchema(ChannelBaseSchema):
    """Validate notification channel update input."""

    allow_secret_placeholders: ClassVar[bool] = True

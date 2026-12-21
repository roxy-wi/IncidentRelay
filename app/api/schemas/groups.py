from typing import Optional

from pydantic import Field, field_validator

from app.api.schemas.base import ApiModel
from app.api.schemas.limits import (
    DESCRIPTION_MAX_LENGTH,
    NAME_MAX_LENGTH,
    NAME_MIN_LENGTH,
    ROLE_MAX_LENGTH,
    SLUG_MAX_LENGTH,
    SLUG_MIN_LENGTH,
)
from app.api.schemas.roles import GROUP_ROLE_PATTERN, GROUP_VIEWER_ROLE
from app.ui_preferences import validate_interface_style


class GroupCreateSchema(ApiModel):
    """Group creation request."""

    slug: str = Field(
        min_length=SLUG_MIN_LENGTH,
        max_length=SLUG_MAX_LENGTH,
        pattern=r"^[a-z0-9][a-z0-9_-]*$",
    )
    name: str = Field(min_length=NAME_MIN_LENGTH, max_length=NAME_MAX_LENGTH)
    description: Optional[str] = Field(
        default=None,
        max_length=DESCRIPTION_MAX_LENGTH,
    )
    active: bool = True
    default_interface_style: str | None = Field(default=None, max_length=32)

    _check_style = field_validator("default_interface_style")(validate_interface_style)


class GroupUpdateSchema(GroupCreateSchema):
    """Group update request."""

    coordinator_role_id: Optional[int] = Field(default=None, ge=1)


class UserGroupAddSchema(ApiModel):
    """Group membership request.

    Adding an existing user to a group changes group boundaries and must stay
    global-admin only in the view layer.
    """

    user_id: int = Field(ge=1)
    role: str = Field(
        default=GROUP_VIEWER_ROLE,
        max_length=ROLE_MAX_LENGTH,
        pattern=GROUP_ROLE_PATTERN,
    )
    active: bool = True


class UserGroupUpdateSchema(ApiModel):
    """Group membership update request."""

    role: str = Field(
        default=GROUP_VIEWER_ROLE,
        max_length=ROLE_MAX_LENGTH,
        pattern=GROUP_ROLE_PATTERN,
    )
    active: bool = True

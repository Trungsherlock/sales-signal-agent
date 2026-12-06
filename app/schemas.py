from datetime import UTC, datetime
from typing import Annotated, Literal

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
)

Identifier = Annotated[
    str, StringConstraints(strict=True, min_length=1, max_length=200, pattern=r"\S")
]


class EventProperties(BaseModel):
    # Preserve additional source facts in both the stored properties and the canonical hash.
    model_config = ConfigDict(extra="allow")


class LimitHitProperties(EventProperties):
    feature: Identifier
    limit: Annotated[int, Field(strict=True, gt=0)]
    period: Identifier


class InvitationProperties(EventProperties):
    invite_id: Identifier


class FeatureProperties(EventProperties):
    feature: Identifier


class EventInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    event_id: Identifier
    account_id: Identifier
    user_id: Identifier
    occurred_at: AwareDatetime

    @field_validator("occurred_at")
    @classmethod
    def normalize_utc(cls, value: datetime) -> datetime:
        return value.astimezone(UTC)


class LimitHitEvent(EventInput):
    event_type: Literal["plan_limit_hit"]
    properties: LimitHitProperties


class InvitedEvent(EventInput):
    event_type: Literal["teammate_invited"]
    properties: InvitationProperties


class JoinedEvent(EventInput):
    event_type: Literal["teammate_joined"]
    properties: InvitationProperties


class FeatureEvent(EventInput):
    event_type: Literal["feature_used"]
    properties: FeatureProperties


ProductEvent = Annotated[
    LimitHitEvent | InvitedEvent | JoinedEvent | FeatureEvent,
    Field(discriminator="event_type"),
]


class EventReceipt(BaseModel):
    event_id: str
    status: Literal["accepted", "duplicate"]

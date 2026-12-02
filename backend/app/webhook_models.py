from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, SecretStr


class WebhookSetting(BaseModel):
    configured: bool
    hostname: str | None


class WebhookSettingUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)
    destination: SecretStr | None = Field(max_length=2048)


class RetryWebhook(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    attempt_count: int = Field(ge=1)


class WebhookDelivery(BaseModel):
    delivery_id: UUID
    transition: Literal["AUTO_QUALIFIED", "APPROVED"]
    status: Literal["QUEUED", "SENDING", "DELIVERED", "FAILED", "NOT_CONFIGURED"]
    hostname: str | None
    attempt_count: int
    created_at: datetime
    last_attempt_at: datetime | None
    finished_at: datetime | None
    http_status: int | None
    error: str | None

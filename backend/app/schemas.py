import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator


class LoginRequest(BaseModel):
    email: str
    password: str


class UserResponse(BaseModel):
    id: uuid.UUID
    email: str

    model_config = ConfigDict(from_attributes=True)


class MonitorCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    url: str = Field(min_length=8, max_length=2048)
    expected_status: int = Field(default=200, ge=100, le=599)
    interval_seconds: int = Field(default=60, ge=60, le=3600)
    timeout_seconds: int = Field(default=5, ge=2, le=30)
    enabled: bool = True

    @field_validator("name")
    @classmethod
    def clean_name(cls, value: str) -> str:
        result = value.strip()
        if not result:
            raise ValueError("Name is required")
        return result

    @field_validator("expected_status")
    @classmethod
    def no_redirect_expectation(cls, value: int) -> int:
        if 300 <= value <= 399:
            raise ValueError("Redirect statuses are not supported in V1")
        return value


class MonitorPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    url: str | None = Field(default=None, min_length=8, max_length=2048)
    expected_status: int | None = Field(default=None, ge=100, le=599)
    interval_seconds: int | None = Field(default=None, ge=60, le=3600)
    timeout_seconds: int | None = Field(default=None, ge=2, le=30)
    enabled: bool | None = None

    @field_validator("name")
    @classmethod
    def clean_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        result = value.strip()
        if not result:
            raise ValueError("Name is required")
        return result

    @field_validator("expected_status")
    @classmethod
    def no_redirect_expectation(cls, value: int | None) -> int | None:
        if value is not None and 300 <= value <= 399:
            raise ValueError("Redirect statuses are not supported in V1")
        return value


class MonitorResponse(BaseModel):
    id: uuid.UUID
    owner_id: uuid.UUID
    name: str
    url: str
    expected_status: int
    interval_seconds: int
    timeout_seconds: int
    enabled: bool
    current_state: str
    failure_streak: int
    success_streak: int
    next_run_at: datetime | None
    last_checked_at: datetime | None
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class CheckResponse(BaseModel):
    id: uuid.UUID
    monitor_id: uuid.UUID
    checked_at: datetime
    success: bool
    duration_ms: int | None
    http_status: int | None
    error_type: str | None
    error_summary: str | None

    model_config = ConfigDict(from_attributes=True)


class CheckPage(BaseModel):
    items: list[CheckResponse]
    page: int
    page_size: int
    total: int


class NotificationResponse(BaseModel):
    id: uuid.UUID
    event_type: str
    delivery_state: str
    attempts: int
    next_attempt_at: datetime | None
    sent_at: datetime | None
    error_summary: str | None

    model_config = ConfigDict(from_attributes=True)


class IncidentResponse(BaseModel):
    id: uuid.UUID
    monitor_id: uuid.UUID
    started_at: datetime
    detected_at: datetime
    recovered_at: datetime | None
    recovery_confirmed_at: datetime | None
    duration_ms: int | None
    state: str
    closure_reason: str | None
    notifications: list[NotificationResponse]


class IncidentPage(BaseModel):
    items: list[IncidentResponse]
    page: int
    page_size: int
    total: int

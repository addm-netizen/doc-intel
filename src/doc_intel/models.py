"""Job record model (spec §7.3)."""

from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel, Field
from ulid import ULID

JobStatus = Literal["queued", "processing", "succeeded", "failed"]
Output = Literal["chunks", "markdown", "both"]
TERMINAL: frozenset[str] = frozenset({"succeeded", "failed"})


def utcnow() -> datetime:
    return datetime.now(UTC)


def new_job_id() -> str:
    return f"job_{ULID()}"


class JobError(BaseModel):
    code: str
    message: str


class WebhookState(BaseModel):
    status: Literal["none", "pending", "delivered", "gave_up"] = "pending"
    attempts: int = 0
    last_error: str | None = None


class Job(BaseModel):
    job_id: str
    status: JobStatus
    filename: str
    size_bytes: int
    metadata: dict = Field(default_factory=dict)
    webhook_url: str = ""
    created_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None
    total_pages: int | None = None
    duration_ms: int | None = None
    error: JobError | None = None
    webhook: WebhookState = Field(default_factory=WebhookState)
    idempotency_key: str | None = None
    kind: str = "pdf"  # pdf, zip, xlsx, xls, docx, doc, odt, image
    output: Output | None = None  # None = a /v1/jobs job

    @property
    def is_terminal(self) -> bool:
        return self.status in TERMINAL

    def with_fields(self, **fields) -> "Job":
        return Job.model_validate({**self.model_dump(), **fields})

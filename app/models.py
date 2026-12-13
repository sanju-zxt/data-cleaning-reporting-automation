"""Pydantic schemas. FROZEN."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class HealthResponse(BaseModel):
    status: str = "ok"
    version: str = "1.0.0"
    jobs: int = 0


class JobSummary(BaseModel):
    id: str
    name: str
    source: str
    raw_count: int | None = None
    clean_count: int | None = None
    quality_before: float | None = None
    quality_after: float | None = None
    created_at: str | None = None


class JobDetail(JobSummary):
    raw_columns: list[str] = Field(default_factory=list)
    clean_columns: list[str] = Field(default_factory=list)
    quality_before_json: dict[str, Any] | None = None
    quality_after_json: dict[str, Any] | None = None
    audit: list[dict[str, Any]] = Field(default_factory=list)
    report_html_path: str | None = None
    report_xlsx_path: str | None = None


class PreviewResponse(BaseModel):
    side: Literal["raw", "clean"]
    columns: list[str]
    rows: list[dict[str, Any]]
    total: int
    limit: int


class UploadResponse(BaseModel):
    job: JobSummary


class MessageResponse(BaseModel):
    detail: str

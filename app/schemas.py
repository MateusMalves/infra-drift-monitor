from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field

NAME_PATTERN = r"^[a-z0-9][a-z0-9._-]{0,127}$"


class ResourceCreate(BaseModel):
    name: str = Field(pattern=NAME_PATTERN)
    kind: str = Field(min_length=1, max_length=64)
    environment: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,31}$")
    owner: str | None = Field(default=None, max_length=128)
    desired_config: dict[str, Any] = Field(default_factory=dict)
    ignore_paths: list[str] = Field(default_factory=list, max_length=100)
    critical_paths: list[str] = Field(default_factory=list, max_length=100)


class ResourcePatch(BaseModel):
    expected_version: int = Field(ge=1)
    owner: str | None = Field(default=None, max_length=128)
    desired_config: dict[str, Any] | None = None
    ignore_paths: list[str] | None = Field(default=None, max_length=100)
    critical_paths: list[str] | None = Field(default=None, max_length=100)


class ResourceOut(BaseModel):
    id: int
    name: str
    kind: str
    environment: str
    owner: str | None
    desired_config: dict[str, Any]
    ignore_paths: list[str]
    critical_paths: list[str]
    version: int
    open_drift_count: int
    created_at: datetime
    updated_at: datetime


class SnapshotCreate(BaseModel):
    source: str = Field(min_length=1, max_length=64)
    external_id: str = Field(min_length=1, max_length=128)
    observed_config: dict[str, Any]
    observed_at: datetime


class DriftOut(BaseModel):
    id: int
    resource_id: int
    snapshot_id: int | None
    path: str
    change_type: str
    desired_value: Any
    observed_value: Any
    severity: str
    status: str
    first_seen_at: datetime
    last_seen_at: datetime
    acknowledged_by: str | None
    acknowledged_at: datetime | None
    resolved_at: datetime | None


class SnapshotOut(BaseModel):
    id: int
    resource_id: int
    source: str
    external_id: str
    observed_config: dict[str, Any]
    fingerprint: str
    status: str
    drift_count: int
    observed_at: datetime
    received_at: datetime
    replayed: bool = False
    drifts: list[DriftOut] = Field(default_factory=list)


class AcknowledgeIn(BaseModel):
    acknowledged_by: str = Field(min_length=1, max_length=128)

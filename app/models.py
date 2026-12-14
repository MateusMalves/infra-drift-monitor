from datetime import UTC, datetime

from sqlalchemy import JSON, DateTime, ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base


def utcnow() -> datetime:
    return datetime.now(UTC)


class Resource(Base):
    """An infrastructure resource with a declared desired configuration."""

    __tablename__ = "resources"
    __table_args__ = (
        UniqueConstraint("name", "environment", name="uq_resource_name_env"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(128), index=True)
    kind: Mapped[str] = mapped_column(String(64), index=True)
    environment: Mapped[str] = mapped_column(String(32), index=True)
    owner: Mapped[str | None] = mapped_column(String(128), nullable=True)
    desired_config: Mapped[dict] = mapped_column(JSON, default=dict)
    ignore_paths: Mapped[list] = mapped_column(JSON, default=list)
    critical_paths: Mapped[list] = mapped_column(JSON, default=list)
    version: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )

    snapshots: Mapped[list["Snapshot"]] = relationship(
        back_populates="resource", cascade="all, delete-orphan"
    )
    drift_events: Mapped[list["DriftEvent"]] = relationship(
        back_populates="resource", cascade="all, delete-orphan"
    )


class Snapshot(Base):
    """One observed configuration reported by a collector.

    Idempotency key is (resource, source, external_id): collectors retry,
    and a retry must not create a second snapshot or re-open drift events.
    """

    __tablename__ = "snapshots"
    __table_args__ = (
        UniqueConstraint(
            "resource_id", "source", "external_id", name="uq_snapshot_source_external"
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    resource_id: Mapped[int] = mapped_column(
        ForeignKey("resources.id", ondelete="CASCADE"), index=True
    )
    source: Mapped[str] = mapped_column(String(64))
    external_id: Mapped[str] = mapped_column(String(128))
    observed_config: Mapped[dict] = mapped_column(JSON, default=dict)
    fingerprint: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16))  # in_sync | drift
    drift_count: Mapped[int] = mapped_column(Integer, default=0)
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow
    )

    resource: Mapped[Resource] = relationship(back_populates="snapshots")


class DriftEvent(Base):
    """Lifecycle of one drifting path: open -> acknowledged -> resolved.

    An event is resolved automatically when a later snapshot (or a desired
    config update) no longer shows drift at that path. If the same path
    drifts again afterwards, a new event is created so history is kept.
    """

    __tablename__ = "drift_events"

    id: Mapped[int] = mapped_column(primary_key=True)
    resource_id: Mapped[int] = mapped_column(
        ForeignKey("resources.id", ondelete="CASCADE"), index=True
    )
    snapshot_id: Mapped[int | None] = mapped_column(
        ForeignKey("snapshots.id", ondelete="SET NULL"), nullable=True
    )
    path: Mapped[str] = mapped_column(String(512), index=True)
    change_type: Mapped[str] = mapped_column(String(16))
    desired_value: Mapped[object] = mapped_column(JSON, nullable=True)
    observed_value: Mapped[object] = mapped_column(JSON, nullable=True)
    severity: Mapped[str] = mapped_column(String(16), index=True)
    status: Mapped[str] = mapped_column(String(16), default="open", index=True)
    first_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow
    )
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow
    )
    acknowledged_by: Mapped[str | None] = mapped_column(String(128), nullable=True)
    acknowledged_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    resolved_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    resource: Mapped[Resource] = relationship(back_populates="drift_events")

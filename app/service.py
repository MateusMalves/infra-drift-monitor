"""Drift reconciliation: turn a diff into DriftEvent lifecycle changes."""

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.diff import diff_configs
from app.models import DriftEvent, Resource, Snapshot, utcnow

ACTIVE_STATUSES = ("open", "acknowledged")


def reconcile(
    db: Session, resource: Resource, snapshot: Snapshot
) -> list[DriftEvent]:
    """Reconcile active drift events against one observed snapshot.

    - drift still present: update last_seen/values, keep acknowledgement;
    - drift gone: resolve the event (acknowledged ones too);
    - new drift: open a new event.
    Returns the events that are active after reconciliation.
    """
    drifts = diff_configs(
        resource.desired_config or {},
        snapshot.observed_config or {},
        resource.ignore_paths or [],
        resource.critical_paths or [],
    )
    now = utcnow()
    active = {
        event.path: event
        for event in db.scalars(
            select(DriftEvent).where(
                DriftEvent.resource_id == resource.id,
                DriftEvent.status.in_(ACTIVE_STATUSES),
            )
        )
    }
    current_paths = set()
    result: list[DriftEvent] = []
    for drift in drifts:
        current_paths.add(drift.path)
        event = active.get(drift.path)
        if event is None:
            event = DriftEvent(
                resource_id=resource.id,
                snapshot_id=snapshot.id,
                path=drift.path,
                change_type=drift.change_type,
                desired_value=drift.desired_value,
                observed_value=drift.observed_value,
                severity=drift.severity,
                status="open",
                first_seen_at=now,
                last_seen_at=now,
            )
            db.add(event)
        else:
            event.snapshot_id = snapshot.id
            event.change_type = drift.change_type
            event.desired_value = drift.desired_value
            event.observed_value = drift.observed_value
            event.severity = drift.severity
            event.last_seen_at = now
        result.append(event)
    for path, event in active.items():
        if path not in current_paths:
            event.status = "resolved"
            event.resolved_at = now
    snapshot.drift_count = len(drifts)
    snapshot.status = "drift" if drifts else "in_sync"
    db.flush()
    return result

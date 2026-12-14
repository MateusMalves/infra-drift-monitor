from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import settings
from app.db import get_db
from app.diff import canonical_fingerprint
from app.models import DriftEvent, Resource, Snapshot, utcnow
from app.schemas import (
    AcknowledgeIn,
    DriftOut,
    ResourceCreate,
    ResourceOut,
    ResourcePatch,
    SnapshotCreate,
    SnapshotOut,
)
from app.service import ACTIVE_STATUSES, reconcile

router = APIRouter()

MAX_FUTURE_SKEW = timedelta(minutes=5)


def require_api_key(x_api_key: str | None = Header(default=None)) -> None:
    if settings.admin_api_key and x_api_key != settings.admin_api_key:
        raise HTTPException(status_code=401, detail="invalid or missing X-API-Key")


def _open_drift_count(db: Session, resource_id: int) -> int:
    return db.scalar(
        select(func.count())
        .select_from(DriftEvent)
        .where(
            DriftEvent.resource_id == resource_id,
            DriftEvent.status.in_(ACTIVE_STATUSES),
        )
    ) or 0


def _resource_out(db: Session, resource: Resource) -> ResourceOut:
    return ResourceOut(
        id=resource.id,
        name=resource.name,
        kind=resource.kind,
        environment=resource.environment,
        owner=resource.owner,
        desired_config=resource.desired_config or {},
        ignore_paths=resource.ignore_paths or [],
        critical_paths=resource.critical_paths or [],
        version=resource.version,
        open_drift_count=_open_drift_count(db, resource.id),
        created_at=resource.created_at,
        updated_at=resource.updated_at,
    )


def _drift_out(event: DriftEvent) -> DriftOut:
    return DriftOut(
        id=event.id,
        resource_id=event.resource_id,
        snapshot_id=event.snapshot_id,
        path=event.path,
        change_type=event.change_type,
        desired_value=event.desired_value,
        observed_value=event.observed_value,
        severity=event.severity,
        status=event.status,
        first_seen_at=event.first_seen_at,
        last_seen_at=event.last_seen_at,
        acknowledged_by=event.acknowledged_by,
        acknowledged_at=event.acknowledged_at,
        resolved_at=event.resolved_at,
    )


def _get_resource(db: Session, resource_id: int) -> Resource:
    resource = db.get(Resource, resource_id)
    if resource is None:
        raise HTTPException(status_code=404, detail="resource not found")
    return resource


@router.get("/health")
def health() -> dict:
    return {"status": "ok"}


@router.post(
    "/resources",
    response_model=ResourceOut,
    status_code=201,
    dependencies=[Depends(require_api_key)],
)
def create_resource(body: ResourceCreate, db: Session = Depends(get_db)):
    resource = Resource(**body.model_dump())
    db.add(resource)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=409,
            detail="resource with this name already exists in environment",
        ) from None
    db.refresh(resource)
    return _resource_out(db, resource)


@router.get("/resources", response_model=list[ResourceOut])
def list_resources(
    environment: str | None = None,
    kind: str | None = None,
    has_open_drift: bool | None = None,
    db: Session = Depends(get_db),
):
    stmt = select(Resource).order_by(Resource.environment, Resource.name)
    if environment:
        stmt = stmt.where(Resource.environment == environment)
    if kind:
        stmt = stmt.where(Resource.kind == kind)
    resources = list(db.scalars(stmt))
    out = [_resource_out(db, r) for r in resources]
    if has_open_drift is not None:
        out = [r for r in out if (r.open_drift_count > 0) is has_open_drift]
    return out


@router.get("/resources/{resource_id}", response_model=ResourceOut)
def get_resource(resource_id: int, db: Session = Depends(get_db)):
    return _resource_out(db, _get_resource(db, resource_id))


@router.patch(
    "/resources/{resource_id}",
    response_model=ResourceOut,
    dependencies=[Depends(require_api_key)],
)
def patch_resource(
    resource_id: int, body: ResourcePatch, db: Session = Depends(get_db)
):
    resource = _get_resource(db, resource_id)
    if body.expected_version != resource.version:
        raise HTTPException(
            status_code=409,
            detail=f"version conflict: current version is {resource.version}",
        )
    data = body.model_dump(exclude={"expected_version"}, exclude_unset=True)
    for field, value in data.items():
        setattr(resource, field, value)
    resource.version += 1
    resource.updated_at = utcnow()
    db.flush()
    # A desired-config change takes effect immediately: re-evaluate the
    # latest observation instead of waiting for the next collector run.
    latest = db.scalar(
        select(Snapshot)
        .where(Snapshot.resource_id == resource.id)
        .order_by(Snapshot.observed_at.desc(), Snapshot.id.desc())
        .limit(1)
    )
    if latest is not None:
        reconcile(db, resource, latest)
    db.commit()
    db.refresh(resource)
    return _resource_out(db, resource)


@router.post(
    "/resources/{resource_id}/snapshots",
    response_model=SnapshotOut,
    status_code=201,
    dependencies=[Depends(require_api_key)],
)
def ingest_snapshot(
    resource_id: int, body: SnapshotCreate, db: Session = Depends(get_db)
):
    resource = _get_resource(db, resource_id)
    observed_at = body.observed_at
    if observed_at.tzinfo is None:
        observed_at = observed_at.replace(tzinfo=UTC)
    if observed_at > datetime.now(UTC) + MAX_FUTURE_SKEW:
        raise HTTPException(
            status_code=422, detail="observed_at is too far in the future"
        )
    fingerprint = canonical_fingerprint(body.observed_config)
    existing = db.scalar(
        select(Snapshot).where(
            Snapshot.resource_id == resource.id,
            Snapshot.source == body.source,
            Snapshot.external_id == body.external_id,
        )
    )
    if existing is not None:
        if existing.fingerprint != fingerprint:
            raise HTTPException(
                status_code=409,
                detail="external_id already used with a different observed_config",
            )
        # Collector retry: return the original snapshot, change nothing.
        return _snapshot_out(db, existing, replayed=True)
    snapshot = Snapshot(
        resource_id=resource.id,
        source=body.source,
        external_id=body.external_id,
        observed_config=body.observed_config,
        fingerprint=fingerprint,
        status="in_sync",
        drift_count=0,
        observed_at=observed_at,
    )
    db.add(snapshot)
    db.flush()
    events = reconcile(db, resource, snapshot)
    try:
        db.commit()
    except IntegrityError:
        # Lost a race against a concurrent ingest of the same external_id.
        db.rollback()
        winner = db.scalar(
            select(Snapshot).where(
                Snapshot.resource_id == resource.id,
                Snapshot.source == body.source,
                Snapshot.external_id == body.external_id,
            )
        )
        if winner is not None and winner.fingerprint == fingerprint:
            return _snapshot_out(db, winner, replayed=True)
        raise HTTPException(
            status_code=409,
            detail="external_id already used with a different observed_config",
        ) from None
    db.refresh(snapshot)
    out = _snapshot_out(db, snapshot, replayed=False)
    out.drifts = [_drift_out(e) for e in events]
    return out


def _snapshot_out(db: Session, snapshot: Snapshot, replayed: bool) -> SnapshotOut:
    events = list(
        db.scalars(
            select(DriftEvent)
            .where(
                DriftEvent.resource_id == snapshot.resource_id,
                DriftEvent.status.in_(ACTIVE_STATUSES),
            )
            .order_by(DriftEvent.path)
        )
    )
    return SnapshotOut(
        id=snapshot.id,
        resource_id=snapshot.resource_id,
        source=snapshot.source,
        external_id=snapshot.external_id,
        observed_config=snapshot.observed_config or {},
        fingerprint=snapshot.fingerprint,
        status=snapshot.status,
        drift_count=snapshot.drift_count,
        observed_at=snapshot.observed_at,
        received_at=snapshot.received_at,
        replayed=replayed,
        drifts=[_drift_out(e) for e in events],
    )


@router.get("/resources/{resource_id}/snapshots", response_model=list[SnapshotOut])
def list_snapshots(
    resource_id: int,
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
):
    _get_resource(db, resource_id)
    snapshots = db.scalars(
        select(Snapshot)
        .where(Snapshot.resource_id == resource_id)
        .order_by(Snapshot.observed_at.desc(), Snapshot.id.desc())
        .limit(limit)
    )
    return [_snapshot_out(db, s, replayed=False) for s in snapshots]


@router.get("/drift-events", response_model=list[DriftOut])
def list_drift_events(
    status: str | None = Query(default=None, pattern="^(open|acknowledged|resolved)$"),
    severity: str | None = Query(default=None, pattern="^(critical|warning|info)$"),
    resource_id: int | None = None,
    db: Session = Depends(get_db),
):
    stmt = select(DriftEvent).order_by(DriftEvent.first_seen_at, DriftEvent.id)
    if status:
        stmt = stmt.where(DriftEvent.status == status)
    if severity:
        stmt = stmt.where(DriftEvent.severity == severity)
    if resource_id is not None:
        stmt = stmt.where(DriftEvent.resource_id == resource_id)
    return [_drift_out(e) for e in db.scalars(stmt)]


@router.post(
    "/drift-events/{event_id}/acknowledge",
    response_model=DriftOut,
    dependencies=[Depends(require_api_key)],
)
def acknowledge(event_id: int, body: AcknowledgeIn, db: Session = Depends(get_db)):
    event = db.get(DriftEvent, event_id)
    if event is None:
        raise HTTPException(status_code=404, detail="drift event not found")
    if event.status == "resolved":
        raise HTTPException(status_code=409, detail="drift event already resolved")
    if event.status == "open":
        event.status = "acknowledged"
        event.acknowledged_by = body.acknowledged_by
        event.acknowledged_at = utcnow()
        db.commit()
        db.refresh(event)
    return _drift_out(event)


@router.get("/stats/summary")
def stats_summary(
    stale_after_hours: float = Query(default=24, gt=0),
    db: Session = Depends(get_db),
) -> dict:
    total = db.scalar(select(func.count()).select_from(Resource)) or 0
    by_severity = {
        severity: db.scalar(
            select(func.count())
            .select_from(DriftEvent)
            .where(
                DriftEvent.status.in_(ACTIVE_STATUSES),
                DriftEvent.severity == severity,
            )
        )
        or 0
        for severity in ("critical", "warning", "info")
    }
    drifted_ids = set(
        db.scalars(
            select(DriftEvent.resource_id)
            .where(DriftEvent.status.in_(ACTIVE_STATUSES))
            .distinct()
        )
    )
    cutoff = datetime.now(UTC) - timedelta(hours=stale_after_hours)
    last_seen = dict(
        db.execute(
            select(Snapshot.resource_id, func.max(Snapshot.observed_at)).group_by(
                Snapshot.resource_id
            )
        ).all()
    )
    stale = []
    for resource in db.scalars(select(Resource).order_by(Resource.name)):
        seen = last_seen.get(resource.id)
        if seen is not None and seen.tzinfo is None:
            seen = seen.replace(tzinfo=UTC)
        if seen is None or seen < cutoff:
            stale.append(
                {
                    "resource_id": resource.id,
                    "name": resource.name,
                    "environment": resource.environment,
                    "last_observed_at": seen.isoformat() if seen else None,
                }
            )
    return {
        "resources_total": total,
        "resources_drifted": len(drifted_ids),
        "resources_in_sync": total - len(drifted_ids),
        "active_drift_by_severity": by_severity,
        "stale_resources": stale,
    }

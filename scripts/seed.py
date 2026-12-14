"""Seed one resource and a drifted snapshot, through the real service layer.

Usage: python -m scripts.seed
"""

import copy
from datetime import UTC, datetime

from app.db import Base, SessionLocal, engine
from app.diff import canonical_fingerprint
from app.models import Resource, Snapshot
from app.service import reconcile

DESIRED = {
    "instance_type": "t3.micro",
    "network": {"ingress": ["10.0.0.0/16"], "public_ip": False},
    "tags": {"team": "platform", "env": "prod"},
}


def main() -> None:
    Base.metadata.create_all(engine)
    db = SessionLocal()
    try:
        if db.query(Resource).filter_by(name="api-server").first():
            print("already seeded")
            return
        resource = Resource(
            name="api-server",
            kind="ec2_instance",
            environment="prod",
            owner="platform",
            desired_config=DESIRED,
            ignore_paths=["tags.last_seen"],
            critical_paths=["network.*"],
        )
        db.add(resource)
        db.flush()
        observed = copy.deepcopy(DESIRED)
        observed["network"]["public_ip"] = True
        snapshot = Snapshot(
            resource_id=resource.id,
            source="seed",
            external_id="seed-1",
            observed_config=observed,
            fingerprint=canonical_fingerprint(observed),
            status="in_sync",
            drift_count=0,
            observed_at=datetime.now(UTC),
        )
        db.add(snapshot)
        db.flush()
        events = reconcile(db, resource, snapshot)
        db.commit()
        print(f"resource={resource.id} drift_events={len(events)}")
        for event in events:
            print(f"  {event.severity}: {event.path} ({event.change_type})")
    finally:
        db.close()


if __name__ == "__main__":
    main()

from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.db import Base, get_db
from app.main import app

DESIRED = {
    "instance_type": "t3.micro",
    "network": {"ingress": ["10.0.0.0/16"], "public_ip": False},
    "tags": {"team": "platform", "env": "prod"},
}


@pytest.fixture()
def client():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    testing_session = sessionmaker(bind=engine, expire_on_commit=False)

    def override_db():
        db = testing_session()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_db
    with TestClient(app) as test_client:
        test_client.session_factory = testing_session
        yield test_client
    app.dependency_overrides.clear()


@pytest.fixture()
def make_resource(client):
    def _make(name="api-server", **overrides):
        body = {
            "name": name,
            "kind": "ec2_instance",
            "environment": "prod",
            "owner": "platform",
            "desired_config": DESIRED,
            "ignore_paths": ["tags.last_seen"],
            "critical_paths": ["network.*"],
        }
        body.update(overrides)
        response = client.post("/resources", json=body)
        assert response.status_code == 201, response.text
        return response.json()

    return _make


def snapshot(client, resource_id, observed, external_id="snap-1", **overrides):
    body = {
        "source": "aws-config-collector",
        "external_id": external_id,
        "observed_config": observed,
        "observed_at": datetime.now(UTC).isoformat(),
    }
    body.update(overrides)
    return client.post(f"/resources/{resource_id}/snapshots", json=body)

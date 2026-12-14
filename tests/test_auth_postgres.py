import os

import pytest

from app import api
from tests.conftest import DESIRED, snapshot


def test_writes_require_api_key_when_configured(client, make_resource, monkeypatch):
    from dataclasses import replace

    monkeypatch.setattr(
        api, "settings", replace(api.settings, admin_api_key="secret-key")
    )
    denied = client.post(
        "/resources",
        json={"name": "x-1", "kind": "ec2_instance", "environment": "prod"},
    )
    assert denied.status_code == 401
    allowed = client.post(
        "/resources",
        json={"name": "x-1", "kind": "ec2_instance", "environment": "prod"},
        headers={"X-API-Key": "secret-key"},
    )
    assert allowed.status_code == 201
    # Reads stay open.
    assert client.get("/resources").status_code == 200


@pytest.mark.postgres
@pytest.mark.skipif(
    not os.getenv("TEST_DATABASE_URL"), reason="TEST_DATABASE_URL not set"
)
def test_postgres_roundtrip():
    from fastapi.testclient import TestClient
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from app.db import Base, get_db
    from app.main import app

    engine = create_engine(os.environ["TEST_DATABASE_URL"])
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    session_factory = sessionmaker(bind=engine, expire_on_commit=False)

    def override_db():
        db = session_factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_db
    try:
        with TestClient(app) as pg_client:
            created = pg_client.post(
                "/resources",
                json={
                    "name": "pg-resource",
                    "kind": "ec2_instance",
                    "environment": "prod",
                    "desired_config": DESIRED,
                    "critical_paths": ["network.*"],
                },
            )
            assert created.status_code == 201, created.text
            resource_id = created.json()["id"]
            observed = dict(DESIRED, instance_type="t3.large")
            body = snapshot(pg_client, resource_id, observed).json()
            assert body["status"] == "drift"
            assert body["drift_count"] == 1
            replay = snapshot(pg_client, resource_id, observed).json()
            assert replay["replayed"] is True
    finally:
        app.dependency_overrides.clear()
        Base.metadata.drop_all(engine)

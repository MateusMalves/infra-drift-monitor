import copy
from datetime import UTC, datetime, timedelta

from tests.conftest import DESIRED, snapshot


def drifted():
    observed = copy.deepcopy(DESIRED)
    observed["network"]["public_ip"] = True
    observed["instance_type"] = "t3.large"
    return observed


def test_health(client):
    assert client.get("/health").json() == {"status": "ok"}


def test_create_and_get_resource(client, make_resource):
    resource = make_resource()
    assert resource["version"] == 1
    assert resource["open_drift_count"] == 0
    fetched = client.get(f"/resources/{resource['id']}").json()
    assert fetched["name"] == "api-server"


def test_duplicate_name_same_environment_conflicts(client, make_resource):
    make_resource()
    response = client.post(
        "/resources",
        json={"name": "api-server", "kind": "ec2_instance", "environment": "prod"},
    )
    assert response.status_code == 409


def test_same_name_different_environment_is_allowed(client, make_resource):
    make_resource()
    other = make_resource(environment="staging")
    assert other["environment"] == "staging"


def test_invalid_name_is_422(client):
    response = client.post(
        "/resources",
        json={"name": "Bad Name!", "kind": "ec2_instance", "environment": "prod"},
    )
    assert response.status_code == 422


def test_missing_resource_is_404(client):
    assert client.get("/resources/999").status_code == 404
    assert snapshot(client, 999, DESIRED).status_code == 404


def test_in_sync_snapshot_opens_no_drift(client, make_resource):
    resource = make_resource()
    response = snapshot(client, resource["id"], copy.deepcopy(DESIRED))
    assert response.status_code == 201
    body = response.json()
    assert body["status"] == "in_sync"
    assert body["drift_count"] == 0
    assert body["drifts"] == []


def test_drift_snapshot_opens_events_with_severity(client, make_resource):
    resource = make_resource()
    body = snapshot(client, resource["id"], drifted()).json()
    assert body["status"] == "drift"
    assert body["drift_count"] == 2
    by_path = {d["path"]: d for d in body["drifts"]}
    assert by_path["network.public_ip"]["severity"] == "critical"
    assert by_path["instance_type"]["severity"] == "warning"
    assert all(d["status"] == "open" for d in body["drifts"])
    fetched = client.get(f"/resources/{resource['id']}").json()
    assert fetched["open_drift_count"] == 2


def test_ignored_path_does_not_drift(client, make_resource):
    resource = make_resource()
    observed = copy.deepcopy(DESIRED)
    observed["tags"]["last_seen"] = "2026-12-14T00:00:00Z"
    body = snapshot(client, resource["id"], observed).json()
    assert body["status"] == "in_sync"


def test_snapshot_replay_is_idempotent(client, make_resource):
    resource = make_resource()
    first = snapshot(client, resource["id"], drifted()).json()
    replay = snapshot(client, resource["id"], drifted())
    assert replay.status_code == 201
    body = replay.json()
    assert body["id"] == first["id"]
    assert body["replayed"] is True
    events = client.get("/drift-events").json()
    assert len(events) == 2


def test_external_id_reuse_with_different_payload_conflicts(client, make_resource):
    resource = make_resource()
    snapshot(client, resource["id"], drifted())
    response = snapshot(client, resource["id"], copy.deepcopy(DESIRED))
    assert response.status_code == 409


def test_future_observed_at_is_422(client, make_resource):
    resource = make_resource()
    future = (datetime.now(UTC) + timedelta(hours=1)).isoformat()
    response = snapshot(client, resource["id"], DESIRED, observed_at=future)
    assert response.status_code == 422


def test_drift_auto_resolves_when_back_in_sync(client, make_resource):
    resource = make_resource()
    snapshot(client, resource["id"], drifted(), external_id="snap-1")
    body = snapshot(
        client, resource["id"], copy.deepcopy(DESIRED), external_id="snap-2"
    ).json()
    assert body["status"] == "in_sync"
    resolved = client.get("/drift-events", params={"status": "resolved"}).json()
    assert len(resolved) == 2
    assert all(e["resolved_at"] for e in resolved)
    assert client.get("/drift-events", params={"status": "open"}).json() == []


def test_partial_fix_resolves_only_fixed_path(client, make_resource):
    resource = make_resource()
    snapshot(client, resource["id"], drifted(), external_id="snap-1")
    observed = drifted()
    observed["instance_type"] = "t3.micro"
    snapshot(client, resource["id"], observed, external_id="snap-2")
    open_events = client.get("/drift-events", params={"status": "open"}).json()
    assert [e["path"] for e in open_events] == ["network.public_ip"]


def test_redrift_after_resolution_opens_new_event(client, make_resource):
    resource = make_resource()
    snapshot(client, resource["id"], drifted(), external_id="snap-1")
    snapshot(client, resource["id"], copy.deepcopy(DESIRED), external_id="snap-2")
    snapshot(client, resource["id"], drifted(), external_id="snap-3")
    events = client.get("/drift-events").json()
    assert len(events) == 4
    assert len([e for e in events if e["status"] == "open"]) == 2
    assert len([e for e in events if e["status"] == "resolved"]) == 2


def test_acknowledge_keeps_event_active_until_fixed(client, make_resource):
    resource = make_resource()
    body = snapshot(client, resource["id"], drifted()).json()
    event_id = body["drifts"][0]["id"]
    acked = client.post(
        f"/drift-events/{event_id}/acknowledge",
        json={"acknowledged_by": "mateus"},
    )
    assert acked.status_code == 200
    assert acked.json()["status"] == "acknowledged"
    # Still drifted on next snapshot: acknowledgement survives, no duplicate.
    snapshot(client, resource["id"], drifted(), external_id="snap-2")
    events = client.get("/drift-events").json()
    assert len(events) == 2
    assert {e["status"] for e in events} == {"open", "acknowledged"}
    # Fixed: acknowledged event resolves too.
    snapshot(client, resource["id"], copy.deepcopy(DESIRED), external_id="snap-3")
    assert client.get("/drift-events", params={"status": "acknowledged"}).json() == []


def test_acknowledge_resolved_event_conflicts(client, make_resource):
    resource = make_resource()
    body = snapshot(client, resource["id"], drifted()).json()
    event_id = body["drifts"][0]["id"]
    snapshot(client, resource["id"], copy.deepcopy(DESIRED), external_id="snap-2")
    response = client.post(
        f"/drift-events/{event_id}/acknowledge", json={"acknowledged_by": "mateus"}
    )
    assert response.status_code == 409


def test_patch_desired_config_reevaluates_latest_snapshot(client, make_resource):
    resource = make_resource()
    snapshot(client, resource["id"], drifted())
    new_desired = drifted()
    patched = client.patch(
        f"/resources/{resource['id']}",
        json={"expected_version": 1, "desired_config": new_desired},
    )
    assert patched.status_code == 200
    assert patched.json()["version"] == 2
    assert patched.json()["open_drift_count"] == 0


def test_patch_with_stale_version_conflicts(client, make_resource):
    resource = make_resource()
    response = client.patch(
        f"/resources/{resource['id']}",
        json={"expected_version": 99, "owner": "other"},
    )
    assert response.status_code == 409


def test_list_filters(client, make_resource):
    drifted_resource = make_resource()
    make_resource(name="db-main", kind="rds_instance")
    snapshot(client, drifted_resource["id"], drifted())
    only_drifted = client.get(
        "/resources", params={"has_open_drift": True}
    ).json()
    assert [r["name"] for r in only_drifted] == ["api-server"]
    by_kind = client.get("/resources", params={"kind": "rds_instance"}).json()
    assert [r["name"] for r in by_kind] == ["db-main"]
    critical = client.get(
        "/drift-events", params={"severity": "critical"}
    ).json()
    assert [e["path"] for e in critical] == ["network.public_ip"]


def test_snapshot_history_is_newest_first(client, make_resource):
    resource = make_resource()
    snapshot(client, resource["id"], drifted(), external_id="snap-1")
    snapshot(client, resource["id"], copy.deepcopy(DESIRED), external_id="snap-2")
    history = client.get(f"/resources/{resource['id']}/snapshots").json()
    assert [s["external_id"] for s in history] == ["snap-2", "snap-1"]


def test_stats_summary_and_stale_detection(client, make_resource):
    drifted_resource = make_resource()
    make_resource(name="never-seen")
    old = (datetime.now(UTC) - timedelta(hours=48)).isoformat()
    snapshot(client, drifted_resource["id"], drifted(), observed_at=old)
    stats = client.get("/stats/summary").json()
    assert stats["resources_total"] == 2
    assert stats["resources_drifted"] == 1
    assert stats["resources_in_sync"] == 1
    assert stats["active_drift_by_severity"] == {
        "critical": 1,
        "warning": 1,
        "info": 0,
    }
    stale_names = {s["name"] for s in stats["stale_resources"]}
    assert stale_names == {"api-server", "never-seen"}

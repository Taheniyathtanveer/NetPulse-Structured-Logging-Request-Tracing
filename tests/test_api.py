import json
import io
import logging
import re
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.database import Base, get_session
from app.main import app
from app.models import Alert


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    engine = create_engine(f"sqlite:///{tmp_path / 'test.db'}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)

    def override_session():
        with Session(engine) as session:
            try:
                yield session
                session.commit()
            except Exception:
                session.rollback()
                raise

    app.dependency_overrides[get_session] = override_session
    with TestClient(app, raise_server_exceptions=False) as test_client:
        yield test_client, engine
    app.dependency_overrides.clear()
    engine.dispose()
    assert not (tmp_path / "netpulse.db").exists()


@pytest.fixture
def device_payload():
    return {"name": "Core router", "type": "router", "ip_address": "192.0.2.1", "status": "online"}


@pytest.fixture
def log_output(client):
    stream = io.StringIO()
    handler = next(handler for handler in logging.getLogger("netpulse").handlers if getattr(handler, "_netpulse_handler", False))
    previous_stream = handler.setStream(stream)
    yield stream
    handler.setStream(previous_stream)


def events(log_output):
    records = [json.loads(line) for line in log_output.getvalue().splitlines() if line.strip()]
    log_output.seek(0)
    log_output.truncate()
    return records


def test_request_id_generated_and_supplied(client, log_output):
    test_client, _ = client
    generated = test_client.get("/health?token=never-log-this")
    generated_id = generated.headers["X-Request-ID"]
    assert re.fullmatch(r"[0-9a-f]{32}", generated_id)
    supplied = test_client.get("/health", headers={"X-Request-ID": "valid_ID-123"})
    assert supplied.headers["X-Request-ID"] == "valid_ID-123"
    records = events(log_output)
    completed = [record for record in records if record["event"] == "request_completed"]
    assert len(completed) == 2
    assert [record["request_id"] for record in completed] == [generated_id, "valid_ID-123"]
    for record in completed:
        assert record["level"] == "info"
        assert record["timestamp"].endswith("Z")
        assert record["method"] == "GET"
        assert record["path"] == "/health"
        assert record["status_code"] == 200
        assert record["duration_ms"] >= 0
    assert "never-log-this" not in json.dumps(records)


@pytest.mark.parametrize("invalid_id", ["bad id secret", "a" * 65, "", "bad.id"])
def test_invalid_request_id_is_replaced(client, log_output, invalid_id):
    test_client, _ = client
    response = test_client.get("/health", headers={"X-Request-ID": invalid_id})
    assert re.fullmatch(r"[0-9a-f]{32}", response.headers["X-Request-ID"])
    records = events(log_output)
    assert len(records) == 1
    assert records[0]["request_id"] == response.headers["X-Request-ID"]
    if invalid_id:
        assert invalid_id not in json.dumps(records)


def test_device_lifecycle_and_persisted_alert(client, device_payload, log_output):
    test_client, engine = client
    assert test_client.get("/health").json() == {"status": "ok"}
    created = test_client.post("/devices", json=device_payload, headers={"X-Request-ID": "create-1"})
    assert created.status_code == 201
    device = created.json()
    device_id = device["id"]
    assert {key: device[key] for key in device_payload} == device_payload
    assert test_client.get("/devices").json() == [device]
    assert test_client.get(f"/devices/{device_id}").json() == device
    assert test_client.get("/devices/summary").json() == {"total": 1, "online": 1, "offline": 0}
    assert test_client.get(f"/devices/{device_id}/probe").json() == {
        "device_id": device_id, "status": "online", "reachable": True,
    }
    assert test_client.patch(f"/devices/{device_id}/status", json={"status": "offline"}).json()["status"] == "offline"
    assert test_client.patch(f"/devices/{device_id}/status", json={"status": "offline"}).status_code == 200
    assert test_client.get(f"/devices/{device_id}/probe").json()["reachable"] is False
    assert test_client.get("/devices/summary").json() == {"total": 1, "online": 0, "offline": 1}
    alerts = test_client.get("/alerts").json()
    assert len(alerts) == 1
    assert alerts[0]["device_id"] == device_id
    with Session(engine) as session:
        assert len(session.scalars(select(Alert)).all()) == 1
    assert test_client.patch(f"/devices/{device_id}/status", json={"status": "online"}).status_code == 200
    assert len(test_client.get("/alerts").json()) == 1
    records = events(log_output)
    registration = [record for record in records if record["event"] == "device_registered"]
    assert len(registration) == 1
    assert registration[0]["device_id"] == device_id
    assert registration[0]["request_id"] == "create-1"
    assert len([record for record in records if record["event"] == "offline_alert_created"]) == 1
    assert device_payload["name"] not in json.dumps(records)
    assert device_payload["ip_address"] not in json.dumps(records)


def test_not_found_and_conflict_log_one_warning(client, device_payload, log_output):
    test_client, _ = client
    device_id = test_client.post("/devices", json=device_payload).json()["id"]
    events(log_output)
    missing = test_client.get("/devices/999", headers={"X-Request-ID": "missing-1"})
    assert missing.status_code == 404
    records = events(log_output)
    warnings = [record for record in records if record["level"] == "warning"]
    assert len(warnings) == 1
    assert warnings[0]["event"] == "device_not_found"
    assert warnings[0]["error_type"] == "device_not_found"
    assert warnings[0]["device_id"] == 999
    assert warnings[0]["request_id"] == "missing-1"
    assert len([record for record in records if record["event"] == "request_completed"]) == 1
    conflict = test_client.post("/devices", json=device_payload, headers={"X-Request-ID": "conflict-1"})
    assert conflict.status_code == 409
    records = events(log_output)
    warnings = [record for record in records if record["level"] == "warning"]
    assert len(warnings) == 1
    assert warnings[0]["error_type"] == "device_conflict"
    assert warnings[0]["device_id"] == device_id
    assert warnings[0]["request_id"] == "conflict-1"
    assert len([record for record in records if record["event"] == "request_completed"]) == 1


@pytest.mark.parametrize("change", [
    {"ip_address": "999.1.1.1"},
    {"ip_address": "2001:db8::1"},
    {"type": "printer"},
    {"status": "unknown"},
    {"name": ""},
])
def test_validation_errors(client, device_payload, change):
    test_client, _ = client
    assert test_client.post("/devices", json={**device_payload, **change}).status_code == 422


def test_unexpected_error_is_sanitized_and_traced(client, log_output):
    test_client, _ = client

    def failing_session():
        raise RuntimeError("sensitive-exception-value")
        yield

    app.dependency_overrides[get_session] = failing_session
    response = test_client.get("/devices", headers={"X-Request-ID": "failure-1"})
    assert response.status_code == 500
    assert response.headers["X-Request-ID"] == "failure-1"
    records = events(log_output)
    failures = [record for record in records if record["event"] == "request_failed"]
    assert len(failures) == 1
    assert failures[0]["level"] == "error"
    assert failures[0]["exception_type"] == "RuntimeError"
    assert failures[0]["stack_trace"]
    assert "sensitive-exception-value" not in json.dumps(records)
    assert len([record for record in records if record["event"] == "request_completed"]) == 1


def test_rollback_on_failure_at_transaction_boundary(client, device_payload, log_output):
    test_client, engine = client

    def failing_commit():
        with Session(engine) as session:
            try:
                yield session
                raise RuntimeError("commit failed")
            except Exception:
                session.rollback()
                raise

    app.dependency_overrides[get_session] = failing_commit
    assert test_client.post("/devices", json=device_payload).status_code == 500
    with Session(engine) as session:
        from app.models import Device

        assert session.scalars(select(Device)).all() == []
    assert len([record for record in events(log_output) if record["event"] == "request_completed"]) == 1


def test_parallel_requests_keep_context_isolated(client, log_output):
    test_client, _ = client
    request_ids = [f"parallel-{number}" for number in range(12)]

    def send_request(request_id):
        response = test_client.get("/health", headers={"X-Request-ID": request_id})
        return response.headers["X-Request-ID"]

    with ThreadPoolExecutor(max_workers=4) as executor:
        assert list(executor.map(send_request, request_ids)) == request_ids
    completed = [record for record in events(log_output) if record["event"] == "request_completed"]
    assert sorted(record["request_id"] for record in completed) == sorted(request_ids)


def test_concurrent_offline_updates_create_one_alert(client, device_payload, log_output):
    test_client, engine = client
    device_id = test_client.post("/devices", json=device_payload).json()["id"]

    def set_offline(_):
        return test_client.patch(f"/devices/{device_id}/status", json={"status": "offline"}).status_code

    with ThreadPoolExecutor(max_workers=4) as executor:
        assert list(executor.map(set_offline, range(4))) == [200] * 4
    with Session(engine) as session:
        assert len(session.scalars(select(Alert)).all()) == 1
    assert len([record for record in events(log_output) if record["event"] == "offline_alert_created"]) == 1


def test_unmatched_path_is_not_logged(client, log_output):
    test_client, _ = client
    assert test_client.get("/private-value").status_code == 404
    records = events(log_output)
    warnings = [record for record in records if record["level"] == "warning"]
    assert len(warnings) == 1
    assert warnings[0]["error_type"] == "route_not_found"
    assert warnings[0]["device_id"] is None
    assert next(record for record in records if record["event"] == "request_completed")["path"] == "/<unmatched>"
    assert "private-value" not in json.dumps(records)
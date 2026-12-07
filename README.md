# NetPulse: Structured Logging and Request Tracing

NetPulse is a FastAPI device inventory using SQLAlchemy 2.x and SQLite. This project was created in an empty Capstone 4 workspace; no Capstone 3 source was available, so the contracts below are a reconstruction of the stated requirements.

## Setup

Python 3.10 or later is required. From the project directory:

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
uvicorn app.main:app --host 127.0.0.1 --port 8000
```

SQLite uses `sqlite:///./netpulse.db` relative to the process working directory. Tables are created on the first database-backed request. Keep the same working directory across restarts to use the same database. The database file is excluded from Git.

```sh
python -m pytest -q
```

Tests override the application's `get_session` dependency with a temporary SQLite database; they do not use the application database.

## API

All response bodies are JSON. IDs are server-assigned integers. Device IP addresses must be unique IPv4 addresses. Duplicate IP addresses return 409, missing devices return 404, and invalid inputs return 422.

| Method and path | Result |
| --- | --- |
| `GET /health` | `{"status":"ok"}` |
| `POST /devices` | 201 and the created device |
| `GET /devices` | List of devices, ordered by ID |
| `GET /devices/summary` | `{"total":1,"online":1,"offline":0}` |
| `GET /devices/{device_id}` | Device |
| `PATCH /devices/{device_id}/status` | Updated device |
| `GET /alerts` | List of persisted alerts, ordered by ID |
| `GET /devices/{device_id}/probe` | `{"device_id":1,"status":"online","reachable":true}` |

Create a device with:

```sh
curl -X POST http://127.0.0.1:8000/devices \
  -H 'Content-Type: application/json' \
  -H 'X-Request-ID: example-123' \
  -d '{"name":"Core router","type":"router","ip_address":"192.0.2.1","status":"online"}'
```

Device objects contain `id`, `name`, `type`, `ip_address`, and `status`. Types are `router`, `switch`, or `server`; status is `online` or `offline` and defaults to `online`. To change it, send `{"status":"offline"}` to the status endpoint. Alerts contain `id`, `device_id`, `message`, and `created_at`. An alert is persisted only when a device changes from online to offline; repeated offline updates do not create alerts. The probe is simulated from the stored status and does not contact the device or modify state.

## Logs and Request IDs

Application events are JSON lines on standard output, with `event`, `level`, and an ISO UTC `timestamp`. Requests have one `request_completed` event with `request_id`, `method`, route template in `path`, `status_code`, and elapsed `duration_ms`. Unmatched paths are represented as `/<unmatched>` to avoid logging arbitrary user input. The request ID is returned in `X-Request-ID`. A supplied ID is accepted only when it is 1-64 ASCII letters, digits, underscores, or hyphens; otherwise a new 32-character hexadecimal ID is generated. The same ID correlates application events for the request.

The default level is INFO for normal operations, WARNING for handled not-found and device-conflict errors, and ERROR for unexpected exceptions. Error events contain the exception type and stack frame locations, but not exception messages or source lines. FastAPI's normal error handling remains in effect.

Never log request bodies, credentials, tokens, personal data, raw client request IDs, or nested sensitive structures. A final top-level safety processor masks exact case-insensitive keys `password`, `token`, `api_key`, `authorization`, and `secret` as `***`. It is not a recursive sanitizer and is not a substitute for selecting safe event fields. Uvicorn and other infrastructure have their own logging configuration; configure them separately to avoid exposing sensitive data in access logs, exception logs, or upstream systems.

## Database and ASGI

Database-backed endpoints and the session dependency are synchronous, so FastAPI runs them in a worker thread instead of blocking the ASGI event loop. Each request owns a SQLAlchemy session and commits on successful dependency cleanup or rolls back on failure, before the response is sent. Device transitions and their alerts share that transaction. SQLite is appropriate for this small local service but serializes writes; under sustained concurrency its thread-pool and write-lock limits can restrict throughput. No async driver or external database is used.
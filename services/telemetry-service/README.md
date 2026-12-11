# telemetry-service

Operational metrics and analytics bounded context for AI Council.
Separate from state-service; owns its own PostgreSQL logical database `telemetry`.

## Status

**Phase 0.A — Foundations (skeleton).** Health endpoints work; gRPC server
registers but all RPCs return `UNIMPLEMENTED`. Alembic migrations are empty.
Full ingest / outcome / analytics are delivered in phases 0.B–0.E.

See `knowledge/note/7bae757dc99a4e1a9748667fbc531235` §2 for the full specification.

## Ports

- gRPC: `50058`
- HTTP (health + Prometheus `/metrics`): `8008`

## Database

- Logical DB: `telemetry`
- Owner user: `telemetry_user`
- Read-only user for Grafana: `telemetry_reader`

## Configuration

All env vars use the `AI_COUNCIL_` prefix (see `packages/shared`
`BaseServiceSettings`). Key values:

- `AI_COUNCIL_DATABASE_URL` — async PostgreSQL DSN for the `telemetry` DB
- `AI_COUNCIL_GRPC_PORT` — default `50058`
- `AI_COUNCIL_HTTP_PORT` — default `8008`

## Development

```bash
uv sync --all-packages
uv run pytest services/telemetry-service/tests/unit/ -v
```

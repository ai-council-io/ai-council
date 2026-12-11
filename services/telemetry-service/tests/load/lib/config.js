/**
 * Shared configuration for telemetry load tests.
 *
 * All values are overridable via environment variables so tests work
 * against local Docker Compose or a remote deployment.
 */

export const GRPC_HOST = __ENV.TELEMETRY_GRPC_HOST || "localhost:50058";
export const REST_HOST = __ENV.API_GATEWAY_HOST || "http://localhost:8000";

// Proto file paths (relative to k6 invocation root — project root)
export const PROTO_ROOT = __ENV.PROTO_ROOT || "proto";
export const TELEMETRY_PROTO =
  "ai_council/telemetry/v1/telemetry.proto";
export const TELEMETRY_SERVICE =
  "ai_council.telemetry.v1.TelemetryService";

// Auth token for REST endpoints (api-gateway)
export const API_TOKEN = __ENV.AI_COUNCIL_API_TOKEN || "";

// Thresholds (from roadmap §0.G)
export const INGEST_LAG_P95_THRESHOLD = 5.0; // seconds

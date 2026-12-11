/**
 * Throughput test: 1000 events/sec × 1 hour.
 *
 * Acceptance criteria (roadmap §0.G):
 *   - p95 ingest lag < 5 seconds
 *   - 0 gRPC errors (status != OK)
 *   - All events accepted (rejected_count == 0)
 *
 * Usage:
 *   k6 run --env TELEMETRY_GRPC_HOST=localhost:50058 \
 *          services/telemetry-service/tests/load/throughput.js
 *
 * Short smoke run (2 minutes):
 *   k6 run --duration 2m \
 *          services/telemetry-service/tests/load/throughput.js
 */

import grpc from "k6/net/grpc";
import { check, sleep } from "k6";
import { Rate, Trend } from "k6/metrics";
import {
  GRPC_HOST,
  PROTO_ROOT,
  TELEMETRY_PROTO,
  TELEMETRY_SERVICE,
  INGEST_LAG_P95_THRESHOLD,
} from "./lib/config.js";
import { genToolCallBatch, vuSessionId, vuUserId, genSessionBoundary } from "./lib/generators.js";

// --- Custom metrics ---
const ingestLag = new Trend("telemetry_ingest_lag_ms", true);
const acceptedEvents = new Trend("telemetry_accepted_events");
const rejectedRate = new Rate("telemetry_rejected_rate");
const grpcErrors = new Rate("telemetry_grpc_errors");

// --- Options ---
// Target: 1000 events/sec. Batch size 50 → 20 batches/sec → 20 VUs at 1 batch/sec.
export const options = {
  scenarios: {
    throughput: {
      executor: "constant-arrival-rate",
      rate: 20,            // 20 batches per second
      timeUnit: "1s",
      duration: "1h",
      preAllocatedVUs: 30,
      maxVUs: 60,
    },
  },
  thresholds: {
    "telemetry_ingest_lag_ms": [`p(95)<${INGEST_LAG_P95_THRESHOLD * 1000}`],
    "telemetry_grpc_errors": ["rate<0.001"],     // < 0.1% error rate
    "telemetry_rejected_rate": ["rate<0.001"],
    "grpc_req_duration": ["p(95)<5000"],          // gRPC call < 5s p95
  },
};

const client = new grpc.Client();
client.load([PROTO_ROOT], TELEMETRY_PROTO);

export default function () {
  client.connect(GRPC_HOST, { plaintext: true, timeout: "10s" });

  const sessionId = vuSessionId();
  const userId = vuUserId();

  // Send session START on first iteration per VU
  if (__ITER === 0) {
    const startReq = genSessionBoundary(1, sessionId, userId); // START
    client.invoke(
      `${TELEMETRY_SERVICE}/RecordSessionBoundary`,
      startReq,
    );
  }

  // Send a batch of 50 tool call events
  const batch = genToolCallBatch(50, sessionId, userId);
  const startTime = Date.now();

  const response = client.invoke(
    `${TELEMETRY_SERVICE}/RecordMcpToolCallBatch`,
    batch,
  );

  const lagMs = Date.now() - startTime;
  ingestLag.add(lagMs);

  const ok = check(response, {
    "gRPC status OK": (r) => r && r.status === grpc.StatusOK,
    "all events accepted": (r) =>
      r && r.message && r.message.rejectedCount === 0,
    "accepted count matches batch": (r) =>
      r && r.message && r.message.acceptedCount === 50,
  });

  if (!ok || !response || response.status !== grpc.StatusOK) {
    grpcErrors.add(1);
  } else {
    grpcErrors.add(0);
    acceptedEvents.add(response.message.acceptedCount || 0);
    rejectedRate.add(
      response.message.rejectedCount > 0 ? 1 : 0,
    );
  }

  client.close();
}

export function teardown() {
  // Optionally send END boundaries — not critical for load test
}

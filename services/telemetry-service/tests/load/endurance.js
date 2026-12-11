/**
 * Endurance test: 100 events/sec × 24 hours.
 *
 * Acceptance criteria (roadmap §0.G):
 *   - Partitions are created automatically (monthly boundaries)
 *   - RSS does not grow linearly over time
 *   - 0 errors over the full run
 *
 * This test simulates sustained low-to-moderate load representative
 * of a single developer's AI-assisted session activity across a day.
 *
 * Usage:
 *   k6 run services/telemetry-service/tests/load/endurance.js
 *
 * Short verification (1 hour):
 *   k6 run --duration 1h \
 *          services/telemetry-service/tests/load/endurance.js
 */

import grpc from "k6/net/grpc";
import { check } from "k6";
import { Counter, Rate, Trend } from "k6/metrics";
import {
  GRPC_HOST,
  PROTO_ROOT,
  TELEMETRY_PROTO,
  TELEMETRY_SERVICE,
  INGEST_LAG_P95_THRESHOLD,
} from "./lib/config.js";
import {
  genToolCallBatch,
  genHookEvent,
  genSessionBoundary,
  vuSessionId,
  vuUserId,
} from "./lib/generators.js";

// --- Custom metrics ---
const ingestLag = new Trend("telemetry_ingest_lag_ms", true);
const grpcErrors = new Rate("telemetry_grpc_errors");
const totalEventsIngested = new Counter("telemetry_total_events_ingested");
const hookEventsIngested = new Counter("telemetry_hook_events_ingested");

// --- Options ---
// 100 events/sec: 2 batches/sec of 50 events each.
export const options = {
  scenarios: {
    sustained_tool_calls: {
      executor: "constant-arrival-rate",
      rate: 2,            // 2 batches per second → 100 events/sec
      timeUnit: "1s",
      duration: "24h",
      preAllocatedVUs: 5,
      maxVUs: 15,
    },
    // Intersperse hook events at lower rate (~10/sec)
    hook_events: {
      executor: "constant-arrival-rate",
      rate: 10,
      timeUnit: "1s",
      duration: "24h",
      preAllocatedVUs: 3,
      maxVUs: 10,
      exec: "hookEventIteration",
    },
    // Session boundaries: every 30 minutes a new session starts
    session_lifecycle: {
      executor: "constant-arrival-rate",
      rate: 1,
      timeUnit: "30m",
      duration: "24h",
      preAllocatedVUs: 1,
      maxVUs: 2,
      exec: "sessionLifecycleIteration",
    },
  },
  thresholds: {
    "telemetry_ingest_lag_ms": [`p(95)<${INGEST_LAG_P95_THRESHOLD * 1000}`],
    "telemetry_grpc_errors": ["rate==0"],       // zero errors over 24h
    "grpc_req_duration": ["p(99)<10000"],
  },
};

const client = new grpc.Client();
client.load([PROTO_ROOT], TELEMETRY_PROTO);

// Default scenario: tool call batch ingest
export default function () {
  client.connect(GRPC_HOST, { plaintext: true, timeout: "10s" });

  const batch = genToolCallBatch(50, vuSessionId(), vuUserId());
  const startTime = Date.now();

  const response = client.invoke(
    `${TELEMETRY_SERVICE}/RecordMcpToolCallBatch`,
    batch,
  );

  const lagMs = Date.now() - startTime;
  ingestLag.add(lagMs);

  const ok = check(response, {
    "batch accepted": (r) => r && r.status === grpc.StatusOK,
    "no rejections": (r) =>
      r && r.message && r.message.rejectedCount === 0,
  });

  if (ok && response && response.message) {
    totalEventsIngested.add(response.message.acceptedCount || 0);
    grpcErrors.add(0);
  } else {
    grpcErrors.add(1);
  }

  client.close();
}

// Hook event scenario
export function hookEventIteration() {
  client.connect(GRPC_HOST, { plaintext: true, timeout: "10s" });

  const event = genHookEvent(vuSessionId(), vuUserId());

  const response = client.invoke(
    `${TELEMETRY_SERVICE}/RecordClientHookEvent`,
    event,
  );

  const ok = check(response, {
    "hook event accepted": (r) => r && r.status === grpc.StatusOK,
  });

  if (ok) {
    hookEventsIngested.add(1);
    grpcErrors.add(0);
  } else {
    grpcErrors.add(1);
  }

  client.close();
}

// Session lifecycle scenario
export function sessionLifecycleIteration() {
  client.connect(GRPC_HOST, { plaintext: true, timeout: "10s" });

  const sessionId = `endurance-session-${__VU}-${__ITER}`;
  const userId = vuUserId();

  // START
  client.invoke(
    `${TELEMETRY_SERVICE}/RecordSessionBoundary`,
    genSessionBoundary(1, sessionId, userId),
  );

  // END (simulating a completed session for outcome evaluation)
  client.invoke(
    `${TELEMETRY_SERVICE}/RecordSessionBoundary`,
    genSessionBoundary(3, sessionId, userId),
  );

  client.close();
}

export function handleSummary(data) {
  const metrics = data.metrics;
  const summary = {
    endurance_test_results: {
      duration_hours: 24,
      total_tool_call_events: metrics.telemetry_total_events_ingested
        ? metrics.telemetry_total_events_ingested.values.count
        : 0,
      total_hook_events: metrics.telemetry_hook_events_ingested
        ? metrics.telemetry_hook_events_ingested.values.count
        : 0,
      error_rate: metrics.telemetry_grpc_errors
        ? metrics.telemetry_grpc_errors.values.rate
        : 0,
      ingest_lag_p50_ms: metrics.telemetry_ingest_lag_ms
        ? metrics.telemetry_ingest_lag_ms.values["p(50)"]
        : 0,
      ingest_lag_p95_ms: metrics.telemetry_ingest_lag_ms
        ? metrics.telemetry_ingest_lag_ms.values["p(95)"]
        : 0,
      ingest_lag_p99_ms: metrics.telemetry_ingest_lag_ms
        ? metrics.telemetry_ingest_lag_ms.values["p(99)"]
        : 0,
    },
  };

  return {
    stdout: JSON.stringify(summary, null, 2) + "\n",
  };
}

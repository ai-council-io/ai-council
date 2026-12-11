/**
 * Spike test: 10k events/sec × 1 minute.
 *
 * Acceptance criteria (roadmap §0.G):
 *   - Bounded queue correctly drops without crashes
 *   - Service recovers after spike subsides
 *   - No process crashes or OOM
 *
 * This test ramps to extreme load to verify the mcp-server's bounded
 * queue (cap 10k) and telemetry-service's RESOURCE_EXHAUSTED handling.
 * Some gRPC errors are EXPECTED during the spike — the test validates
 * graceful degradation, not zero errors.
 *
 * Usage:
 *   k6 run services/telemetry-service/tests/load/spike.js
 */

import grpc from "k6/net/grpc";
import { check, sleep } from "k6";
import { Counter, Rate, Trend } from "k6/metrics";
import {
  GRPC_HOST,
  PROTO_ROOT,
  TELEMETRY_PROTO,
  TELEMETRY_SERVICE,
} from "./lib/config.js";
import { genToolCallBatch, vuSessionId, vuUserId, genSessionBoundary } from "./lib/generators.js";

// --- Custom metrics ---
const ingestLag = new Trend("telemetry_ingest_lag_ms", true);
const grpcErrors = new Rate("telemetry_grpc_errors");
const resourceExhausted = new Counter("telemetry_resource_exhausted");
const recoveryLag = new Trend("telemetry_recovery_lag_ms", true);

// --- Options ---
// Spike: ramp to 10k events/sec (200 batches of 50), hold 1 min, then cool down.
export const options = {
  scenarios: {
    spike: {
      executor: "ramping-arrival-rate",
      startRate: 20,        // baseline: 1000 events/sec
      timeUnit: "1s",
      preAllocatedVUs: 100,
      maxVUs: 300,
      stages: [
        { duration: "30s", target: 20 },    // warm-up at baseline
        { duration: "10s", target: 200 },   // ramp to 10k events/sec
        { duration: "1m", target: 200 },    // hold spike for 1 minute
        { duration: "10s", target: 20 },    // ramp down to baseline
        { duration: "2m", target: 20 },     // recovery observation
      ],
    },
  },
  thresholds: {
    // During recovery phase, lag should come back down
    "telemetry_recovery_lag_ms": ["p(95)<10000"],
    // We expect SOME errors during spike — just not total failure
    "telemetry_grpc_errors": ["rate<0.5"],  // less than 50% errors overall
  },
};

const client = new grpc.Client();
client.load([PROTO_ROOT], TELEMETRY_PROTO);

// Track which phase we're in for metrics tagging
function currentPhase() {
  const elapsed = Date.now() - __ENV.__K6_START_TIME;
  if (elapsed < 30_000) return "warmup";
  if (elapsed < 40_000) return "ramp_up";
  if (elapsed < 100_000) return "spike";
  if (elapsed < 110_000) return "ramp_down";
  return "recovery";
}

export default function () {
  client.connect(GRPC_HOST, { plaintext: true, timeout: "15s" });

  const sessionId = vuSessionId();
  const userId = vuUserId();

  if (__ITER === 0) {
    client.invoke(
      `${TELEMETRY_SERVICE}/RecordSessionBoundary`,
      genSessionBoundary(1, sessionId, userId),
    );
  }

  const batch = genToolCallBatch(50, sessionId, userId);
  const startTime = Date.now();

  const response = client.invoke(
    `${TELEMETRY_SERVICE}/RecordMcpToolCallBatch`,
    batch,
  );

  const lagMs = Date.now() - startTime;
  ingestLag.add(lagMs);

  const isOk = response && response.status === grpc.StatusOK;

  if (!isOk) {
    grpcErrors.add(1);
    // Count RESOURCE_EXHAUSTED specifically (expected during spike)
    if (response && response.status === 8) {
      // grpc.StatusResourceExhausted = 8
      resourceExhausted.add(1);
    }
  } else {
    grpcErrors.add(0);
    // Track recovery-phase lag separately
    const phase = currentPhase();
    if (phase === "recovery") {
      recoveryLag.add(lagMs);
    }
  }

  check(response, {
    "response received (not timeout)": (r) => r !== null && r !== undefined,
  });

  client.close();
}

export function handleSummary(data) {
  const metrics = data.metrics;
  const summary = {
    spike_test_results: {
      total_requests: metrics.grpc_reqs ? metrics.grpc_reqs.values.count : 0,
      error_rate: metrics.telemetry_grpc_errors
        ? metrics.telemetry_grpc_errors.values.rate
        : 0,
      resource_exhausted_count: metrics.telemetry_resource_exhausted
        ? metrics.telemetry_resource_exhausted.values.count
        : 0,
      ingest_lag_p95_ms: metrics.telemetry_ingest_lag_ms
        ? metrics.telemetry_ingest_lag_ms.values["p(95)"]
        : 0,
      recovery_lag_p95_ms: metrics.telemetry_recovery_lag_ms
        ? metrics.telemetry_recovery_lag_ms.values["p(95)"]
        : 0,
    },
  };

  return {
    stdout: JSON.stringify(summary, null, 2) + "\n",
  };
}

/**
 * Concurrent GDPR test: normal ingest load + 10 DeleteUserTelemetry calls.
 *
 * Acceptance criteria (roadmap §0.G):
 *   - Normal ingest is not blocked by GDPR deletes
 *   - GDPR deletes complete successfully
 *   - Ingest latency p95 does not exceed threshold during deletes
 *
 * Strategy:
 *   1. Seed phase: create 10 synthetic users with events in all tables
 *   2. Sustained load: normal ingest at 500 events/sec
 *   3. GDPR phase: fire 10 DeleteUserTelemetry calls during sustained load
 *   4. Verify: ingest continues unaffected during and after deletes
 *
 * Usage:
 *   k6 run services/telemetry-service/tests/load/concurrent_gdpr.js
 */

import grpc from "k6/net/grpc";
import { check, sleep } from "k6";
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
  genGdprDeleteRequest,
} from "./lib/generators.js";

// --- Custom metrics ---
const ingestLag = new Trend("telemetry_ingest_lag_ms", true);
const grpcErrors = new Rate("telemetry_grpc_errors");
const gdprDeleteDuration = new Trend("telemetry_gdpr_delete_ms", true);
const gdprDeleteSuccess = new Counter("telemetry_gdpr_delete_success");
const gdprDeleteFailed = new Counter("telemetry_gdpr_delete_failed");

// Pre-generated user IDs for GDPR deletion targets
const GDPR_USER_COUNT = 10;
function gdprUserId(index) {
  const hex = ("00000000" + (1000 + index).toString(16)).slice(-8);
  return `gdpr0000-0000-4000-8000-${hex}00000000`;
}

// --- Options ---
export const options = {
  scenarios: {
    // Phase 1: Seed synthetic users with events (first 30 seconds)
    seed_users: {
      executor: "per-vu-iterations",
      vus: GDPR_USER_COUNT,
      iterations: 1,
      maxDuration: "30s",
      exec: "seedUser",
      startTime: "0s",
    },
    // Phase 2: Sustained ingest load (starts after seeding)
    sustained_ingest: {
      executor: "constant-arrival-rate",
      rate: 10,             // 10 batches/sec × 50 = 500 events/sec
      timeUnit: "1s",
      duration: "5m",
      preAllocatedVUs: 15,
      maxVUs: 30,
      startTime: "35s",     // after seed phase
    },
    // Phase 3: GDPR deletes (fires during sustained ingest)
    gdpr_deletes: {
      executor: "per-vu-iterations",
      vus: GDPR_USER_COUNT,
      iterations: 1,
      maxDuration: "2m",
      exec: "deleteUser",
      startTime: "1m30s",   // 55 seconds into sustained ingest
    },
  },
  thresholds: {
    "telemetry_ingest_lag_ms": [`p(95)<${INGEST_LAG_P95_THRESHOLD * 1000}`],
    "telemetry_grpc_errors": ["rate<0.01"],
    "telemetry_gdpr_delete_ms": ["p(95)<30000"],  // GDPR delete < 30s p95
  },
};

const client = new grpc.Client();
client.load([PROTO_ROOT], TELEMETRY_PROTO);

/**
 * Seed a single synthetic user with events across all tables.
 */
export function seedUser() {
  client.connect(GRPC_HOST, { plaintext: true, timeout: "30s" });

  const userId = gdprUserId(__VU - 1);
  const sessionId = `gdpr-seed-${__VU}`;

  // 1. Session boundary START
  client.invoke(
    `${TELEMETRY_SERVICE}/RecordSessionBoundary`,
    genSessionBoundary(1, sessionId, userId),
  );

  // 2. Tool call events (5 batches × 50 = 250 events)
  for (let i = 0; i < 5; i++) {
    const batch = genToolCallBatch(50, sessionId, userId);
    client.invoke(
      `${TELEMETRY_SERVICE}/RecordMcpToolCallBatch`,
      batch,
    );
  }

  // 3. Hook events (10 events)
  for (let i = 0; i < 10; i++) {
    client.invoke(
      `${TELEMETRY_SERVICE}/RecordClientHookEvent`,
      genHookEvent(sessionId, userId),
    );
  }

  // 4. Session boundary END
  client.invoke(
    `${TELEMETRY_SERVICE}/RecordSessionBoundary`,
    genSessionBoundary(3, sessionId, userId),
  );

  client.close();
}

/**
 * Default scenario: sustained ingest during GDPR deletes.
 */
export default function () {
  client.connect(GRPC_HOST, { plaintext: true, timeout: "10s" });

  // Use regular (non-GDPR) user IDs for sustained load
  const sessionId = `sustained-${__VU}-${__ITER}`;
  const userHex = ("00000000" + (2000 + __VU).toString(16)).slice(-8);
  const userId = `normal00-0000-4000-8000-${userHex}00000000`;

  const batch = genToolCallBatch(50, sessionId, userId);
  const startTime = Date.now();

  const response = client.invoke(
    `${TELEMETRY_SERVICE}/RecordMcpToolCallBatch`,
    batch,
  );

  const lagMs = Date.now() - startTime;
  ingestLag.add(lagMs);

  const ok = check(response, {
    "ingest succeeds during GDPR": (r) => r && r.status === grpc.StatusOK,
  });

  grpcErrors.add(ok ? 0 : 1);
  client.close();
}

/**
 * GDPR delete scenario: delete one synthetic user per VU.
 */
export function deleteUser() {
  client.connect(GRPC_HOST, { plaintext: true, timeout: "60s" });

  const userId = gdprUserId(__VU - 1);
  const startTime = Date.now();

  const response = client.invoke(
    `${TELEMETRY_SERVICE}/DeleteUserTelemetry`,
    genGdprDeleteRequest(userId),
  );

  const durationMs = Date.now() - startTime;
  gdprDeleteDuration.add(durationMs);

  const ok = check(response, {
    "GDPR delete succeeded": (r) => r && r.status === grpc.StatusOK,
    "deleted some records": (r) =>
      r &&
      r.message &&
      (r.message.deletedToolCalls > 0 || r.message.deletedSessions > 0),
  });

  if (ok) {
    gdprDeleteSuccess.add(1);
  } else {
    gdprDeleteFailed.add(1);
  }

  client.close();
}

export function handleSummary(data) {
  const metrics = data.metrics;
  const summary = {
    concurrent_gdpr_results: {
      ingest_lag_p95_ms: metrics.telemetry_ingest_lag_ms
        ? metrics.telemetry_ingest_lag_ms.values["p(95)"]
        : 0,
      ingest_error_rate: metrics.telemetry_grpc_errors
        ? metrics.telemetry_grpc_errors.values.rate
        : 0,
      gdpr_deletes_success: metrics.telemetry_gdpr_delete_success
        ? metrics.telemetry_gdpr_delete_success.values.count
        : 0,
      gdpr_deletes_failed: metrics.telemetry_gdpr_delete_failed
        ? metrics.telemetry_gdpr_delete_failed.values.count
        : 0,
      gdpr_delete_p95_ms: metrics.telemetry_gdpr_delete_ms
        ? metrics.telemetry_gdpr_delete_ms.values["p(95)"]
        : 0,
      ingest_not_blocked:
        metrics.telemetry_ingest_lag_ms &&
        metrics.telemetry_ingest_lag_ms.values["p(95)"] <
          INGEST_LAG_P95_THRESHOLD * 1000,
    },
  };

  return {
    stdout: JSON.stringify(summary, null, 2) + "\n",
  };
}

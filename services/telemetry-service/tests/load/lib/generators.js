/**
 * Data generators for telemetry load test payloads.
 *
 * All generators produce proto-compatible JS objects matching
 * `telemetry.proto` message definitions.
 */

import { randomIntBetween, randomItem } from "https://jslib.k6.io/k6-utils/1.4.0/index.js";

const TOOL_NAMES = [
  "get_project_overview",
  "search_code",
  "grep_code",
  "explore_entity",
  "find_usages",
  "analyze_dependencies",
  "get_dependency_graph",
  "get_architecture_overview",
  "batch_store_knowledge",
  "get_technology_stack",
  "get_stack_guidance",
  "get_quality_dashboard",
  "ask_question",
  "store_knowledge",
  "list_knowledge",
  "get_knowledge",
  "delete_knowledge",
  "merge_knowledge",
  "curate_knowledge",
  "update_knowledge",
  "list_conventions",
  "create_convention",
  "delete_convention",
  "start_analysis",
  "get_analysis_progress",
  "list_projects",
];

const CLIENT_NAMES = ["claude-code", "cursor", "custom-agent"];
const MCP_PROFILES = ["minimal", "dev", "review", "ops", "all"];
const MODES = ["analyze", "review", "onboarding", "refactor", "write"];
const ERROR_TYPES = ["", "timeout", "not_found", "internal_error", "permission_denied"];

let _counter = 0;

/**
 * Generate a unique session ID for this VU iteration.
 */
export function genSessionId() {
  _counter++;
  return `load-test-${__VU}-${__ITER}-${_counter}`;
}

/**
 * Generate a stable session ID for a specific VU (reused across iterations).
 */
export function vuSessionId() {
  return `load-vu-${__VU}`;
}

/**
 * Generate a random user UUID (deterministic per VU for session ownership).
 */
export function vuUserId() {
  // Deterministic UUID-like string per VU
  const hex = ("00000000" + __VU.toString(16)).slice(-8);
  return `00000000-0000-4000-8000-${hex}00000000`;
}

/**
 * Current timestamp as proto Timestamp object.
 */
export function nowTimestamp() {
  const now = Date.now();
  return {
    seconds: Math.floor(now / 1000).toString(),
    nanos: (now % 1000) * 1_000_000,
  };
}

/**
 * Generate a single McpToolCallEvent proto object.
 */
export function genToolCallEvent(sessionId, userId) {
  const success = Math.random() > 0.05; // 95% success rate
  return {
    session_id: sessionId || vuSessionId(),
    project_id: "11111111-1111-4111-8111-111111111111",
    user_id: userId || vuUserId(),
    tool_name: randomItem(TOOL_NAMES),
    client_name: randomItem(CLIENT_NAMES),
    client_version: "1.0.0-load-test",
    started_at: nowTimestamp(),
    duration_ms: randomIntBetween(10, 2000),
    success: success,
    error_type: success ? "" : randomItem(ERROR_TYPES.slice(1)),
    request_size_bytes: randomIntBetween(100, 10000),
    response_size_bytes: randomIntBetween(200, 50000),
    estimated_input_tokens: randomIntBetween(50, 5000),
    estimated_output_tokens: randomIntBetween(100, 10000),
    args_hash: `blake2b-${__VU}-${__ITER}-${_counter}`,
    args_fingerprint: {
      entity_type: randomItem(["Class", "Function", "Module", "Package"]),
      query_length: String(randomIntBetween(10, 200)),
    },
    feature_flags: {},
    mcp_profile: randomItem(MCP_PROFILES),
    active_modes: [randomItem(MODES)],
  };
}

/**
 * Generate a batch of McpToolCallEvents.
 */
export function genToolCallBatch(size, sessionId, userId) {
  const events = [];
  for (let i = 0; i < size; i++) {
    events.push(genToolCallEvent(sessionId, userId));
  }
  return { events: events };
}

/**
 * Generate a RecordSessionBoundaryRequest.
 */
export function genSessionBoundary(kind, sessionId, userId) {
  // kind: SESSION_BOUNDARY_KIND_START=1, HEARTBEAT=2, END=3
  return {
    session_id: sessionId || vuSessionId(),
    project_id: "11111111-1111-4111-8111-111111111111",
    user_id: userId || vuUserId(),
    client_name: randomItem(CLIENT_NAMES),
    kind: kind,
    at: nowTimestamp(),
    git_head: "abc1234def5678",
    git_status: kind === 3 ? ["src/main.py", "tests/test_main.py"] : [],
    feature_flags: {},
  };
}

/**
 * Generate a RecordClientHookEventRequest.
 */
export function genHookEvent(sessionId, userId) {
  const eventTypes = [1, 2, 5]; // FILE_READ, FILE_EDIT, USER_PROMPT_LENGTH
  const eventType = randomItem(eventTypes);
  let payload = {};
  if (eventType === 1 || eventType === 2) {
    payload = { file_path: `src/module_${randomIntBetween(1, 100)}/handler.py` };
  } else {
    payload = { byte_count: String(randomIntBetween(50, 5000)) };
  }

  return {
    session_id: sessionId || vuSessionId(),
    user_id: userId || vuUserId(),
    event_type: eventType,
    occurred_at: nowTimestamp(),
    payload: payload,
  };
}

/**
 * Generate a DeleteUserTelemetryRequest.
 */
export function genGdprDeleteRequest(userId) {
  return {
    user_id: userId,
    requested_by_user_id: userId,
  };
}

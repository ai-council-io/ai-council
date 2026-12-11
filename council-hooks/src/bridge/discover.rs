//! A client of the MCP revision 2026-07-28 opens with `server/discover` and falls back to `initialize`
//! when the server does not know it. Over HTTP the server says so with 400, 404 or 405 — mcp-server
//! answers 400, as it answers any request on a transport that has not shaken hands — and over stdio
//! with JSON-RPC -32601. Goose 1.61.1 and Crush 0.104.0 drop a stdio server that answers their
//! discovery anything else (measured 2026-12-04, HK-7.43), so the bridge carries the server's HTTP
//! signal into the client's transport. Only the discovery: any other refused request keeps its cause.

use serde_json::{json, Value};

use super::upstream::SendError;

const METHOD: &str = "server/discover";
const METHOD_NOT_FOUND: i64 = -32601;

/// The answer to a discovery `message` (request `id`) the server refused as a server of an older
/// revision does; `None` for any other request or failure.
pub(super) fn unknown_to_the_server(
    message: Option<&Value>,
    id: &Value,
    why: &SendError,
) -> Option<String> {
    let method = message.and_then(|message| message.get("method"));
    if method.and_then(Value::as_str) != Some(METHOD) {
        return None;
    }
    if !matches!(why, SendError::Status(400 | 404 | 405)) {
        return None;
    }
    let error = json!({"code": METHOD_NOT_FOUND, "message": format!("Method not found: {METHOD}")});
    Some(json!({"jsonrpc": "2.0", "id": id, "error": error}).to_string())
}

//! What the bridge answers by itself while Council cannot answer (HK-7.33, HK-7.44): the server
//! is down, refusing connections, answering 502/503/504, silent past the short limit, or macOS
//! refused this program the local network. A client that cannot complete `initialize` shows its
//! person only "couldn't connect" (Claude Desktop, 2026-11-26), and one that waits for it holds the
//! person's agent (DeepSeek Harness 126 s, Qwen Code 37 s — 2026-12-08), so the bridge completes it:
//! the handshake, a single tool whose description is the cause, and that cause as the result of
//! every call — the model and the person both read what happened.
//!
//! What it does not do: decide that Council is gone for good. The bridge knocks until Council
//! answers and then tells the client its tools changed (`alone.rs`); calling the stand-in's tool
//! asks at once. A server that answered with its own refusal — 400, 401, 403, 404, 500 — is
//! reachable, and its error goes to the client as before.

use serde_json::{json, Value};

use super::upstream::SendError;
use crate::local_network;

/// The tool the bridge lists in place of Council's while Council cannot answer.
pub const TOOL: &str = "council_unreachable";

/// The JSON-RPC error code of a request the stand-in cannot answer with a result.
const UNREACHABLE: i64 = -32002;
const METHOD_NOT_FOUND: i64 = -32601;

/// The key of the stand-in's `_meta` on its `initialize` answer: a reader that must know whether
/// Council itself answered — the installer's probe — tells the two apart by it.
pub const STAND_IN_META: &str = "ai-council/stand-in";

/// Sent once Council answers again, so the client lists Council's real tools.
pub const TOOLS_CHANGED: &str = r#"{"jsonrpc":"2.0","method":"notifications/tools/list_changed"}"#;

/// The cause to tell when the failure `why` of a request — `long`, a tool call — means Council is
/// not there to answer; `None` when the server answered with a refusal of its own.
///
/// A tool call that failed after its connection was made is not counted: it may have run, and
/// the bridge reports it as it did.
pub fn unreachable(why: &SendError, long: bool, url: &str, os: &str) -> Option<String> {
    let said = why.to_string();
    if local_network::refused(&said, url, os) {
        return Some(local_network_cause(url));
    }
    let down = match why {
        SendError::Status(code) => matches!(code, 502..=504),
        SendError::Unreached(_) => true,
        SendError::Transport(_) => !long,
    };
    down.then(|| {
        format!(
            "AI Council is not reachable at {url} right now ({said}). Your agent works without it. \
             The bridge signals when Council answers again. Call {TOOL} to check now."
        )
    })
}

/// The answer to `message`, request `id`, given for Council with `cause`.
pub fn reply(message: Option<&Value>, id: &Value, cause: &str) -> Value {
    let method = message
        .and_then(|message| message.get("method"))
        .and_then(Value::as_str)
        .unwrap_or("");
    let result = match method {
        "initialize" => initialize(message),
        "tools/list" => json!({"tools": [tool(cause)]}),
        "tools/call" => json!({"content": [{"type": "text", "text": cause}], "isError": true}),
        "prompts/list" => json!({"prompts": []}),
        "resources/list" => json!({"resources": []}),
        "resources/templates/list" => json!({"resourceTemplates": []}),
        "ping" => json!({}),
        // A client of a newer revision falls back to `initialize` on this, and the stand-in
        // answers that (`discover.rs` is the same signal from a server that answered).
        "server/discover" => {
            return error(id, METHOD_NOT_FOUND, "Method not found: server/discover")
        }
        _ => return error(id, UNREACHABLE, cause),
    };
    json!({"jsonrpc": "2.0", "id": id, "result": result})
}

/// The answer to a call of the stand-in's tool once the server answered again.
pub fn reachable_again(id: &Value) -> Value {
    let text = "AI Council is reachable again. If your client still shows only this tool, reconnect the AI Council MCP server.";
    json!({"jsonrpc": "2.0", "id": id, "result": {"content": [{"type": "text", "text": text}]}})
}

fn error(id: &Value, code: i64, message: &str) -> Value {
    json!({"jsonrpc": "2.0", "id": id, "error": {"code": code, "message": message}})
}

fn local_network_cause(url: &str) -> String {
    format!(
        "AI Council's tools are not available: macOS did not let council-hooks reach {url} on \
         your local network (No route to host, {}). Turn it on in {} — it takes effect at once — \
         then call {TOOL} to try again.",
        local_network::MACOS_NO_ROUTE,
        local_network::SWITCH
    )
}

/// Keeps the revision the client asked for: the server would have answered with it too.
fn initialize(message: Option<&Value>) -> Value {
    let version = message
        .and_then(|message| message.pointer("/params/protocolVersion"))
        .cloned()
        .unwrap_or_else(|| json!("2025-06-18"));
    json!({
        "protocolVersion": version,
        "capabilities": {"tools": {"listChanged": true}},
        "serverInfo": {"name": "ai-council", "version": env!("CARGO_PKG_VERSION")},
        // Codex keeps these instructions after refreshing the tool list.
        "instructions": "If only council_unreachable is listed, call it to check the connection to AI Council.",
        "_meta": {STAND_IN_META: true},
    })
}

fn tool(cause: &str) -> Value {
    json!({
        "name": TOOL,
        "description": cause,
        "inputSchema": {"type": "object", "properties": {}},
    })
}

#[cfg(test)]
mod tests {
    use serde_json::{json, Value};

    use super::{reply, unreachable, SendError, TOOL};

    /// The words the bridge's request came back with on the owner's Mac (2026-11-26).
    const REFUSED: &str = "io: No route to host (os error 65)";
    const URL: &str = "http://192.168.1.149/mcp";
    const SWITCH: &str = "Privacy & Security → Local Network → council-hooks";

    fn asked(method: &str) -> Value {
        json!({"jsonrpc": "2.0", "id": 7, "method": method,
               "params": {"protocolVersion": "2025-03-26", "name": TOOL}})
    }

    fn answer(method: &str) -> Value {
        let cause =
            unreachable(&SendError::Unreached(REFUSED.into()), false, URL, "macos").unwrap();
        reply(Some(&asked(method)), &json!(7), &cause)
    }

    #[test]
    fn the_handshake_completes_with_instructions_that_still_apply_after_recovery() {
        let result = &answer("initialize")["result"];
        assert_eq!(result["protocolVersion"], "2025-03-26");
        assert_eq!(result["serverInfo"]["name"], "ai-council");
        let instructions = result["instructions"].as_str().unwrap();
        assert!(instructions.contains(TOOL));
        assert!(!instructions.contains(URL));
        assert_eq!(result["capabilities"]["tools"]["listChanged"], true);
        assert_eq!(result["_meta"][super::STAND_IN_META], true);
    }

    #[test]
    fn the_tools_are_one_that_names_the_cause_and_a_call_is_an_error_saying_it() {
        let tools = &answer("tools/list")["result"]["tools"];
        assert_eq!(tools.as_array().unwrap().len(), 1);
        assert_eq!(tools[0]["name"], TOOL);
        assert!(tools[0]["description"].as_str().unwrap().contains(SWITCH));
        let called = &answer("tools/call")["result"];
        assert_eq!(called["isError"], true);
        assert!(called["content"][0]["text"].as_str().unwrap().contains(URL));
        let other = answer("logging/setLevel");
        assert!(other["error"]["message"].as_str().unwrap().contains(SWITCH));
        assert_eq!(other["id"], 7);
        assert_eq!(answer("prompts/list")["result"]["prompts"], json!([]));
        assert_eq!(answer("server/discover")["error"]["code"], -32601);
    }

    #[test]
    fn council_is_down_when_nothing_answered_and_up_when_it_refused() {
        let unreached = || SendError::Unreached("io: Connection refused (os error 111)".into());
        let cut = || SendError::Transport("timeout: global".into());
        for (why, long, down) in [
            (unreached(), true, true),
            (SendError::Status(503), true, true),
            (SendError::Status(502), false, true),
            (SendError::Status(504), false, true),
            (cut(), false, true),
            (cut(), true, false),
            (SendError::Status(500), false, false),
            (SendError::Status(401), false, false),
            (SendError::Status(404), false, false),
            (SendError::Status(400), false, false),
        ] {
            let cause = unreachable(&why, long, "http://127.0.0.1:9/mcp", "linux");
            assert_eq!(cause.is_some(), down, "{why} long={long}");
            if let Some(cause) = cause {
                assert!(
                    cause.contains("not reachable at http://127.0.0.1:9/mcp"),
                    "{cause}"
                );
            }
        }
    }

    #[test]
    fn only_macos_on_the_local_network_is_told_about_its_switch() {
        let refused = || SendError::Unreached(REFUSED.into());
        let mac = unreachable(&refused(), false, URL, "macos").unwrap();
        assert!(mac.contains(SWITCH));
        for (url, os) in [(URL, "linux"), ("http://8.8.8.8/mcp", "macos")] {
            let other = unreachable(&refused(), false, url, os).unwrap();
            assert!(!other.contains(SWITCH), "{url} {os}");
        }
    }
}

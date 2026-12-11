//! A tool call's own arguments, read by each agent's adapter from the payload the agent itself
//! handed a recording hook (`tests/payloads/<agent>/after-*.json`): what a hook asks of an MCP
//! call (`cited_files`, …) is the same object whichever agent made it. Grok wraps an MCP call's
//! arguments in `use_tool`'s own `{"tool_name", "tool_input"}`; its adapter unwraps them.

use std::fs;
use std::path::Path;

use council_hooks::adapters;
use council_hooks::event::Inbound;
use serde_json::Value;

fn arguments(agent: &str, dir: &str, name: &str) -> Value {
    let path = Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("tests/payloads")
        .join(dir)
        .join(format!("{name}.json"));
    let text = fs::read_to_string(&path).unwrap();
    let (_, dialect) = adapters::for_agent(agent).unwrap();
    let Inbound::Event(event) = dialect.read(&text) else {
        panic!("{agent}/{name}: not an event");
    };
    event
        .tool
        .expect("an after-tool event names its tool")
        .input
}

const RECORDED: &[(&str, &str, &str, &str)] = &[
    (
        "claude-code",
        "claude-code",
        "after-store-knowledge",
        "title",
    ),
    ("codex", "codex", "after-mcp-write", "title"),
    ("qwen-code", "qwen-code", "after-mcp-write", "fqn"),
    ("gemini-cli", "gemini-cli", "after-mcp-write", "fqn"),
    ("grok-build", "grok-build", "after-mcp-write", "fqn"),
    ("opencode", "opencode", "after-mcp-write", "fqn"),
    ("pi", "pi", "after-mcp-write", "fqn"),
];

#[test]
fn an_mcp_call_s_arguments_are_its_own_in_every_dialect() {
    for (agent, dir, name, key) in RECORDED {
        let input = arguments(agent, dir, name);
        assert!(input[key].is_string(), "{agent}: {input}");
        assert!(
            input.get("tool_name").is_none(),
            "{agent}: a wrapper, not the arguments: {input}"
        );
    }
}

#[test]
fn an_adapter_that_does_not_read_arguments_hands_none() {
    let input = arguments("antigravity", "antigravity", "after-write");
    assert_eq!(input, Value::Null);
}

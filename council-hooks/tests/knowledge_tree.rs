//! `knowledge-tree`'s reading of a write's answer, on a payload recorded from Claude Code
//! (`tests/payloads/claude-code/after-store-knowledge.json`, from the parity corpus): the entries
//! the write produced, and the session's directory, through the common model of events.

use council_hooks::adapters;
use council_hooks::event::Inbound;
use council_hooks::hooks::knowledge_tree::written_entries;

const PAYLOAD: &str = include_str!("payloads/claude-code/after-store-knowledge.json");
const FQN: &str =
    "a5000000-0000-4000-8000-000000000005::knowledge/note/f91c829bbd0c498ea6221da65a5e9450";

#[test]
fn the_entry_a_recorded_write_produced_is_read_from_its_answer() {
    let (_, dialect) = adapters::for_agent("claude-code").unwrap();
    let Inbound::Event(event) = dialect.read(PAYLOAD) else {
        panic!("the recorded payload is no event");
    };
    let answer = event.tool.expect("a tool event").result;
    assert_eq!(written_entries(&answer), [FQN]);
    assert_eq!(event.cwd, "/work");
}

#[test]
fn only_the_entries_the_write_produced_are_named_once_each_in_order() {
    let answer = r#"{"result": "<knowledge_updated fqn=\"b\" a=1>x</knowledge_updated> <knowledge_stored fqn=\"a\"> <similar fqn=\"n\"> <knowledge_stored fqn=\"b\"> <knowledge_stored fqn=\"\">"}"#;
    assert_eq!(written_entries(answer), ["b", "a"]);
    assert_eq!(written_entries("no tags here"), Vec::<String>::new());
    let many: String = (0..150)
        .map(|i| format!("<knowledge_stored fqn=\"e{i}\">"))
        .collect();
    assert_eq!(
        written_entries(&many).len(),
        100,
        "a reading names at most 100 entries"
    );
}

#[test]
fn an_edit_recorded_as_a_revision_of_the_writer_s_branch_names_the_revision() {
    let answer = r#"{"result": "<knowledge_updated fqn=\"e\" revision=\"e@3\" linked_count=\"0\">x</knowledge_updated> <knowledge_stored fqn=\"s\" revision=\"s@1\" upserted=\"true\"> <knowledge_stored fqn=\"n\" linked_count=\"1\"> <similar fqn=\"m\" revision=\"m@9\">"}"#;
    assert_eq!(
        written_entries(answer),
        ["e@3", "s@1", "n"],
        "a tag's own revision, never one a later tag names"
    );
}

/// Codex 0.169.0 after `store_knowledge`, recorded live (HK-3.1): the server is named
/// `mcp__ai_council__…` and the answer is MCP's own result object — `content` and
/// `structuredContent.result` — which reaches the hook as JSON text. The write recorded was refused
/// (Council could not tell the branch); the stored one swaps in the answer Claude Code recorded.
const CODEX: &str = include_str!("payloads/codex/after-mcp-write.json");

fn codex_answer(payload: &str) -> (String, String) {
    let (_, dialect) = adapters::for_agent("codex").unwrap();
    let Inbound::Event(event) = dialect.read(payload) else {
        panic!("the recorded Codex payload is no event");
    };
    (event.tool.expect("a tool event").result, event.cwd)
}

#[test]
fn a_codex_write_council_refused_names_no_entry() {
    let (answer, cwd) = codex_answer(CODEX);
    assert!(answer.contains("Branch unknown"), "{answer}");
    assert_eq!(written_entries(&answer), Vec::<String>::new());
    assert_eq!(cwd, "/work/cwd");
}

#[test]
fn a_codex_write_council_stored_names_its_entry() {
    let refused = "<knowledge_error>Branch unknown, so the entry was NOT written.";
    let stored = format!("<knowledge_stored fqn=\\\"{FQN}\\\" linked_count=\\\"5\\\">");
    let payload = CODEX.replace(refused, &stored);
    assert_ne!(
        payload, CODEX,
        "the recorded refusal is where the answer goes"
    );
    assert_eq!(written_entries(&codex_answer(&payload).0), [FQN]);
}

/// Qwen Code 0.25.0 after `update_knowledge`, recorded live (HK-3.1): the hook sees the MCP tool by
/// its own name (not the `tool_call` the model went through), and the answer is
/// `{llmContent: [{text: <the MCP envelope as JSON text>}, {text: <the result>}], returnDisplay}`.
const QWEN: &str = include_str!("payloads/qwen-code/after-mcp-write.json");
const PROBE: &str =
    "a1000000-0000-4000-8000-000000000001::knowledge/note/0138bab0387e4b1b99697c017e6ae1a4";

fn answer_of(agent: &str, payload: &str) -> String {
    let (_, dialect) = adapters::for_agent(agent).unwrap();
    let Inbound::Event(event) = dialect.read(payload) else {
        panic!("the recorded {agent} payload is no event");
    };
    event.tool.expect("a tool event").result
}

#[test]
fn a_qwen_write_names_its_entry() {
    assert_eq!(written_entries(&answer_of("qwen-code", QWEN)), [PROBE]);
}

#[test]
fn an_envelope_quoted_inside_a_text_block_still_names_its_entry() {
    // Qwen's first block alone: the envelope is JSON text inside a JSON string, quoted twice over.
    let mut doc: serde_json::Value = serde_json::from_str(QWEN).unwrap();
    let blocks = doc["tool_response"]["llmContent"].as_array_mut().unwrap();
    blocks.truncate(1);
    doc["tool_response"]["returnDisplay"] = serde_json::Value::Null;
    assert_eq!(
        written_entries(&answer_of("qwen-code", &doc.to_string())),
        [PROBE]
    );
}

/// Gemini CLI 0.70.0 after `update_knowledge`, recorded live (HK-3.1): `AfterTool`, the tool named
/// `mcp_ai-council_<tool>`, the answer `{llmContent: [{text}], returnDisplay}`.
const GEMINI: &str = include_str!("payloads/gemini-cli/after-mcp-write.json");

#[test]
fn a_gemini_write_names_its_entry() {
    assert_eq!(written_entries(&answer_of("gemini-cli", GEMINI)), [PROBE]);
}

/// Grok Build 1.0.92 after `update_knowledge`, recorded live (HK-3.1): the model went through
/// `search_tool` and `use_tool`, the hook sees `ai-council__update_knowledge`, and the answer is
/// `toolResult.output.OkayOutput`.
const GROK: &str = include_str!("payloads/grok-build/after-mcp-write.json");

#[test]
fn a_grok_write_names_its_entry() {
    assert_eq!(written_entries(&answer_of("grok-build", GROK)), [PROBE]);
}

/// opencode 2.3.2 after `update_knowledge`, recorded live through Council's plugin (HK-3.1):
/// `tool.execute.after`, the tool named `ai-council_<tool>`, the answer
/// `event.result: {output: {result}, content: [{text}]}`.
const OPENCODE: &str = include_str!("payloads/opencode/after-mcp-write.json");

#[test]
fn an_opencode_write_names_its_entry() {
    assert_eq!(written_entries(&answer_of("opencode", OPENCODE)), [PROBE]);
}

/// The writes as each agent names them — recorded live (HK-3.1) — and tools that are not one of them.
#[test]
fn only_council_s_knowledge_writes_are_read_whatever_the_agent_calls_them() {
    use council_hooks::hooks::knowledge_tree::is_knowledge_write;
    for name in [
        "mcp__ai-council__store_knowledge",
        "mcp__ai_council__update_knowledge",
        "mcp_ai-council_batch_store_knowledge",
        "ai-council__store_knowledge_files",
        "ai-council_update_knowledge",
    ] {
        assert!(is_knowledge_write(name), "{name}");
    }
    for name in [
        "Bash",
        "bash",
        "shell",
        "run_shell_command",
        "mcp__ai-council__get_knowledge",
        "mcp__other__store_knowledge",
        "store_knowledge",
    ] {
        assert!(!is_knowledge_write(name), "{name}");
    }
}

/// pi 1.6.0 after `update_knowledge`, recorded live through Council's extension (HK-3.1): `tool_result`,
/// the tool named `mcp__ai_council__<tool>`, the answer `event.content: [{text}]`.
const PI: &str = include_str!("payloads/pi/after-mcp-write.json");

#[test]
fn a_pi_write_names_its_entry() {
    assert_eq!(written_entries(&answer_of("pi", PI)), [PROBE]);
}

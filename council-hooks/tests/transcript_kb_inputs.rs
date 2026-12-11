//! What each agent's record says it ASKED the knowledge base (`Form::kb_inputs`), read off the lines
//! the agents wrote themselves (`tests/transcripts/<agent>/`): the input of the agent's own call, and
//! one input for every call the form counts.

use council_hooks::adapters::claude_transcripts::{CLAUDE_CODE, CODEX, QWEN_CODE};
use council_hooks::transcript::Form;
use serde_json::{json, Value};

const TOOLS: [&str; 3] = ["brief_me_on", "list_knowledge", "get_knowledge"];

fn inputs(form: &Form, record: &str, prefix: &str) -> Vec<Value> {
    record
        .lines()
        .flat_map(|line| (form.kb_inputs)(line.as_bytes(), prefix.as_bytes(), &TOOLS))
        .collect()
}

fn counted(form: &Form, record: &str, prefix: &str) -> u64 {
    record
        .lines()
        .map(|line| (form.kb_calls)(line.as_bytes(), prefix.as_bytes(), &TOOLS))
        .sum()
}

#[test]
fn claude_code_asked_what_its_tool_use_block_holds() {
    let record = include_str!("transcripts/claude-code/asked-about-scripts.jsonl");
    let asked = inputs(&CLAUDE_CODE, record, "mcp__ai-council__");
    let expected = json!({"target": "scripts/run-tests.sh", "project": "ai_council"});
    assert_eq!(asked, vec![expected]);
    assert_eq!(counted(&CLAUDE_CODE, record, "mcp__ai-council__"), 1);
    assert!(inputs(&CLAUDE_CODE, record, "mcp__other__").is_empty());
}

#[test]
fn codex_asked_what_its_arguments_text_holds() {
    let record = include_str!("transcripts/codex/rollout.jsonl");
    let asked = inputs(&CODEX, record, "mcp__ai_council__");
    assert_eq!(asked, vec![json!({"name_match": "services/graph-service"})]);
    assert_eq!(counted(&CODEX, record, "mcp__ai_council__"), 1);
}

#[test]
fn qwen_asked_what_its_deferred_call_s_arguments_hold() {
    let record = include_str!("transcripts/qwen-code/chat.jsonl");
    let asked = inputs(&QWEN_CODE, record, "mcp__ai-council__");
    assert!(!asked.is_empty());
    for input in &asked {
        assert_eq!(input, &json!({"name_match": "services/graph-service"}));
    }
    let calls = counted(&QWEN_CODE, record, "mcp__ai-council__");
    assert_eq!(calls, asked.len() as u64);
}

//! `council-hooks --agent codex context` end to end: Codex's own recorded PreToolUse payload for a
//! shell call that reads a project file, against a stand-in mcp-server that renders as many
//! characters as the body asks for. Codex cuts a hook's text past a number of BYTES and has no
//! refusal wider than the text beside the call (knowledge/note/554010f0332e4c46839d6833220adc27), so
//! the render is asked for that channel and printed beside the call whole, or not at all — never
//! queued, never cut.

mod support;

use std::path::{Path, PathBuf};

use serde_json::Value;
use support::renderer::serve as council;
use support::{stdout, Sandbox};

/// The text beside a call that Codex 0.169.0 delivers whole, as the adapter declares it.
const BESIDE_BYTES: usize = 9_900;

struct World {
    sandbox: Sandbox,
    project: PathBuf,
}

fn world(url: &str) -> World {
    let mut sandbox = Sandbox::new();
    let project = sandbox.path().join("proj");
    std::fs::create_dir_all(project.join("src")).unwrap();
    std::fs::write(project.join("src/a.py"), "x = 1\n").unwrap();
    sandbox.set("AI_COUNCIL_URL", url);
    sandbox.set("AI_COUNCIL_MCP_URL", &format!("{url}/mcp"));
    sandbox.set("AI_COUNCIL_API_TOKEN", "aic_test");
    sandbox.set("AI_COUNCIL_RETRIES", "0");
    let root = PathBuf::from(sandbox.var("AI_COUNCIL_STATE_ROOT"));
    let cache = council_hooks::project::resolution_file(&root, &project, "proj");
    std::fs::create_dir_all(cache.parent().unwrap()).unwrap();
    std::fs::write(cache, "p-1\n").unwrap();
    World { sandbox, project }
}

/// Codex's recorded shell call, made to read `src/a.py` from the project.
fn ask(world: &World, call: &str) -> String {
    let recorded =
        Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/payloads/codex/before-shell.json");
    let mut payload: Value =
        serde_json::from_str(&std::fs::read_to_string(recorded).unwrap()).unwrap();
    payload["tool_input"]["command"] = Value::from("cat src/a.py");
    payload["cwd"] = Value::from(world.project.display().to_string());
    payload["tool_use_id"] = Value::from(call);
    payload["session_id"] = Value::from("s-codex");
    payload["transcript_path"] =
        Value::from(world.sandbox.path().join("t.jsonl").display().to_string());
    stdout(
        &world
            .sandbox
            .hook(&["--agent", "codex", "context"], &payload.to_string()),
    )
}

fn beside(world: &World, said: &str) -> String {
    let said: Value = serde_json::from_str(said).unwrap_or_else(|_| {
        let log = std::fs::read_to_string(world.sandbox.var("AI_COUNCIL_HOOK_LOG_FILE"))
            .unwrap_or_default();
        panic!("not JSON: {said:.300}\nhook log:\n{log}")
    });
    said["hookSpecificOutput"]["additionalContext"]
        .as_str()
        .unwrap_or_default()
        .to_owned()
}

fn nothing_queued(world: &World) {
    let root = PathBuf::from(world.sandbox.var("AI_COUNCIL_STATE_ROOT"));
    let queue = root.join("s-codex/pending-delivery");
    let parked = std::fs::read_dir(&queue).map_or(0, |d| d.count());
    assert_eq!(
        parked,
        0,
        "Codex has no drain, yet something was queued in {}",
        queue.display()
    );
}

#[test]
fn a_cyrillic_render_is_asked_for_the_bytes_codex_carries_and_arrives_beside_the_call_whole() {
    let (url, budgets) = council('ж', None);
    let world = world(&url);
    let text = beside(&world, &ask(&world, "call_1"));
    assert_eq!(
        *budgets.lock().unwrap(),
        [4_950],
        "asked once, for half the channel's bytes"
    );
    assert_eq!(text.chars().count(), 4_950, "the render arrives whole");
    assert!(
        text.len() <= BESIDE_BYTES,
        "{} bytes is past what Codex carries",
        text.len()
    );
    nothing_queued(&world);
}

#[test]
fn a_render_wider_than_two_bytes_a_character_is_asked_again_smaller() {
    let (url, budgets) = council('中', None);
    let world = world(&url);
    let text = beside(&world, &ask(&world, "call_1"));
    assert_eq!(
        *budgets.lock().unwrap(),
        [4_950, 3_300],
        "measured, then asked for the share that fits"
    );
    assert_eq!(text.len(), BESIDE_BYTES, "the second render arrives whole");
    nothing_queued(&world);
}

#[test]
fn a_render_that_never_fits_is_not_printed_and_the_agent_is_told_so() {
    let (url, budgets) = council('ж', Some(6_000));
    let world = world(&url);
    let text = beside(&world, &ask(&world, "call_1"));
    assert_eq!(
        budgets.lock().unwrap().len(),
        2,
        "asked twice, then gave up"
    );
    assert!(
        !text.contains('ж'),
        "no part of a render that does not fit is printed: {text:.200}"
    );
    assert!(
        text.contains("larger than this agent's channel carries") && text.contains("brief_me_on"),
        "{text}"
    );
    nothing_queued(&world);
}

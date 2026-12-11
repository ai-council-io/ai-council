//! `council-hooks --agent copilot-cli context` end to end: GitHub Copilot CLI's own recorded
//! PreToolUse payload for a `Read` of a project file (its input `path`, relative, as the model gave
//! it), against a stand-in renderer. Copilot 1.0.118 carried a top-level `additionalContext` of
//! 400 000 characters whole (knowledge/note/5ab4100d3b004539a002b3dd9cbcbe58), and no hook of
//! Copilot's drains a queue, so a file's context goes beside the call, whole, or not at all.

mod support;

use std::path::{Path, PathBuf};

use serde_json::Value;
use support::renderer::serve as council;
use support::{stdout, Sandbox};

/// What the adapter declares Copilot carries beside a call, in characters.
const BESIDE: usize = 180_000;
const SESSION: &str = "s-copilot";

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
    // Copilot's record, already holding this call's start, so the hook does not wait for it.
    let copilot = sandbox.path().join("copilot");
    let record = copilot.join(format!("session-state/{SESSION}/events.jsonl"));
    std::fs::create_dir_all(record.parent().unwrap()).unwrap();
    std::fs::write(
        &record,
        "{\"type\":\"tool.execution_start\",\"data\":{\"toolCallId\":\"call_1\",\"toolName\":\"view\"}}\n",
    )
    .unwrap();
    sandbox.set("COPILOT_HOME", &copilot.display().to_string());
    let root = PathBuf::from(sandbox.var("AI_COUNCIL_STATE_ROOT"));
    let cache = council_hooks::project::resolution_file(&root, &project, "proj");
    std::fs::create_dir_all(cache.parent().unwrap()).unwrap();
    std::fs::write(cache, "p-1\n").unwrap();
    World { sandbox, project }
}

/// Copilot's recorded `Read`, made to read `src/a.py` of the project, relative as Copilot hands it.
fn ask(world: &World) -> String {
    let recorded =
        Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/payloads/copilot-cli/before-read.json");
    let mut payload: Value =
        serde_json::from_str(&std::fs::read_to_string(recorded).unwrap()).unwrap();
    payload["tool_input"]["path"] = Value::from("src/a.py");
    payload["cwd"] = Value::from(world.project.display().to_string());
    payload["session_id"] = Value::from(SESSION);
    stdout(
        &world
            .sandbox
            .hook(&["--agent", "copilot-cli", "context"], &payload.to_string()),
    )
}

/// The top-level `additionalContext` Copilot hands its model.
fn beside(world: &World, said: &str) -> String {
    let said: Value = serde_json::from_str(said).unwrap_or_else(|_| {
        let log = std::fs::read_to_string(world.sandbox.var("AI_COUNCIL_HOOK_LOG_FILE"))
            .unwrap_or_default();
        panic!("not JSON: {said:.300}\nhook log:\n{log}")
    });
    said["additionalContext"]
        .as_str()
        .unwrap_or_default()
        .to_owned()
}

fn nothing_queued(world: &World) {
    let root = PathBuf::from(world.sandbox.var("AI_COUNCIL_STATE_ROOT"));
    let queue = root.join(SESSION).join("pending-delivery");
    let parked = std::fs::read_dir(&queue).map_or(0, |d| d.count());
    assert_eq!(
        parked,
        0,
        "nothing drains a queue for Copilot, yet something was queued in {}",
        queue.display()
    );
}

#[test]
fn a_render_too_large_for_claude_code_s_side_of_a_call_arrives_beside_copilot_s_whole() {
    let (url, budgets) = council('ж', Some(50_000));
    let world = world(&url);
    let text = beside(&world, &ask(&world));
    assert_eq!(
        *budgets.lock().unwrap(),
        [BESIDE as u64],
        "asked once, for the channel"
    );
    assert_eq!(text.chars().count(), 50_000, "the render arrives whole");
    nothing_queued(&world);
}

#[test]
fn a_render_past_the_channel_even_when_asked_again_is_not_printed_and_names_the_way_to_read_it() {
    let (url, budgets) = council('x', Some(BESIDE + 1));
    let world = world(&url);
    let text = beside(&world, &ask(&world));
    assert_eq!(
        budgets.lock().unwrap().len(),
        2,
        "asked for the channel, then once more for less"
    );
    assert!(
        text.contains("larger than this agent's channel carries")
            && text.contains("brief_me_on(\"src/a.py\")")
            && !text.contains("xxxx"),
        "{text:.400}"
    );
    nothing_queued(&world);
}

//! A file's knowledge in Factory Droid: `council-hooks --agent factory-droid context` and then
//! `deliver-to-agent`, on Droid's own recorded PreToolUse payload of a `Read`
//! (`tests/payloads/factory-droid/before-read.json`, 1.25.0) against a stand-in renderer.
//!
//! Droid hands its model none of a hook's text beside a call before it runs, and a refusal of the call
//! 400 000 characters whole (knowledge/note/326f591be27e4abf94d85530a11d8a54). So every render is
//! queued whole, and the drain hands it over as the refusal of the next call: the road Claude Code's
//! wide channel takes for a render past its 8 000 (HK-7.38, part 2a).

mod support;

use std::fs;
use std::path::{Path, PathBuf};

use serde_json::{json, Value};
use support::council::Council;
use support::{stdout, Sandbox};

const BEFORE_READ: &str = include_str!("payloads/factory-droid/before-read.json");
const BEFORE_EXECUTE: &str = include_str!("payloads/factory-droid/before-execute.json");
const SESSION: &str = "s-droid";
/// The refusal's channel Council asks a render for: what it hands Claude Code for one file.
const WIDE: u64 = 180_000;
/// A render Claude Code would carry beside the call — and Droid would lose there.
const RENDER: usize = 5_000;
/// The project's rulebook, which the drain hands over once a window — told apart from the file's text.
const RULE: &str = "[MUST] Rule A, whole. (convention/a)";

struct World {
    sandbox: Sandbox,
    council: Council,
    project: PathBuf,
}

/// Council renders `src/a.py`'s knowledge as `RENDER` characters `§` (two bytes each, as Cyrillic), and the rulebook as `RULE`.
fn world() -> World {
    let context: String = std::iter::repeat_n('§', RENDER).collect();
    let context = json!({"text": context, "convention_keys": [], "knowledge_shown": [],
                         "receipt": "", "report": null})
    .to_string();
    let rules = json!({"text": format!("Project rules:\n  {RULE}"),
                       "versions": [["convention/a", 3]], "person_has_limits": true})
    .to_string();
    let (council, url) = Council::serve(&[
        ("POST /mcp/hooks/file-context", &context),
        ("POST /mcp/hooks/project-rules", &rules),
    ]);
    let url = url.as_str();
    let mut sandbox = Sandbox::new();
    let project = sandbox.path().join("proj");
    fs::create_dir_all(project.join("src")).unwrap();
    fs::write(project.join("src/a.py"), "x = 1\n").unwrap();
    sandbox.set("AI_COUNCIL_URL", url);
    sandbox.set("AI_COUNCIL_MCP_URL", &format!("{url}/mcp"));
    sandbox.set("AI_COUNCIL_API_TOKEN", "aic_test");
    sandbox.set("AI_COUNCIL_RETRIES", "0");
    let root = state_root(&sandbox);
    let cache = council_hooks::project::resolution_file(&root, &project, "proj");
    fs::create_dir_all(cache.parent().unwrap()).unwrap();
    fs::write(cache, "p-1\n").unwrap();
    World {
        sandbox,
        council,
        project,
    }
}

fn state_root(sandbox: &Sandbox) -> PathBuf {
    PathBuf::from(sandbox.var("AI_COUNCIL_STATE_ROOT"))
}

impl World {
    /// The `budget_chars` of each file-context request Council was asked.
    fn budgets(&self) -> Vec<u64> {
        self.council
            .asked()
            .into_iter()
            .filter(|a| a.line.starts_with("POST /mcp/hooks/file-context"))
            .map(|a| {
                serde_json::from_str::<Value>(&a.body).unwrap()["budget_chars"]
                    .as_u64()
                    .unwrap_or(0)
            })
            .collect()
    }

    /// Droid's recorded payload, made to come from this project's session; its record names no call.
    fn payload(&self, fixture: &str, input: &Value) -> String {
        let record = self.sandbox.path().join(format!("{SESSION}.jsonl"));
        if !record.exists() {
            fs::write(&record, "").unwrap();
        }
        let mut payload: Value = serde_json::from_str(fixture).unwrap();
        payload["session_id"] = json!(SESSION);
        payload["cwd"] = json!(self.project.display().to_string());
        payload["transcript_path"] = json!(record.display().to_string());
        payload["tool_input"] = input.clone();
        payload.to_string()
    }

    fn run(&self, hook: &str, stdin: &str) -> String {
        let output = self
            .sandbox
            .hook(&["--agent", "factory-droid", hook], stdin);
        assert_eq!(output.status.code(), Some(0), "{output:?}");
        stdout(&output)
    }

    /// Droid's `Read` of the project's `src/a.py`, by the absolute path Droid requires.
    fn read(&self) -> String {
        let file = self.project.join("src/a.py").display().to_string();
        self.run(
            "context",
            &self.payload(BEFORE_READ, &json!({"file_path": file})),
        )
    }

    fn queued(&self) -> Vec<(String, String)> {
        let queue = state_root(&self.sandbox)
            .join(SESSION)
            .join("pending-delivery");
        let mut items: Vec<(String, String)> = fs::read_dir(&queue)
            .map(|d| d.flatten().map(|e| e.path()).collect::<Vec<_>>())
            .unwrap_or_default()
            .into_iter()
            .filter(|p| p.is_file() && !name(p).starts_with('.'))
            .map(|p| (name(&p), fs::read_to_string(&p).unwrap()))
            .collect();
        items.sort();
        items
    }
}

fn name(path: &Path) -> String {
    path.file_name().unwrap().to_string_lossy().into_owned()
}

fn hook_log(world: &World) -> String {
    fs::read_to_string(world.sandbox.var("AI_COUNCIL_HOOK_LOG_FILE")).unwrap_or_default()
}

#[test]
fn a_file_s_context_droid_would_lose_beside_the_call_is_queued_whole() {
    let world = world();
    let said = world.read();
    assert_eq!(
        world.budgets(),
        [WIDE],
        "asked once, for the refusal's channel"
    );
    assert!(
        !said.contains("§§§§"),
        "the render went beside the call, where Droid's model never reads it: {said:.300}"
    );
    let queued = world.queued();
    assert_eq!(queued.len(), 1, "{queued:?}\n{}", hook_log(&world));
    let (item, text) = &queued[0];
    assert!(item.starts_with("context-"), "{item}");
    assert_eq!(
        text.chars().filter(|c| *c == '§').count(),
        RENDER,
        "queued whole"
    );
}

#[test]
fn the_next_call_hands_the_queued_context_over_as_its_refusal() {
    let world = world();
    world.read();
    let next = world.payload(
        BEFORE_EXECUTE,
        &json!({"command": "ls", "riskLevel": "low", "summary": "list"}),
    );
    let answer: Value = serde_json::from_str(world.run("deliver-to-agent", &next).trim())
        .unwrap_or_else(|e| panic!("{e}\n{}", hook_log(&world)));
    let out = &answer["hookSpecificOutput"];
    assert_eq!(out["permissionDecision"], "deny", "{answer}");
    let reason = out["permissionDecisionReason"].as_str().unwrap_or_default();
    assert_eq!(
        reason.chars().filter(|c| *c == '§').count(),
        RENDER,
        "the whole render rides the refusal"
    );
    assert!(
        world.queued().is_empty(),
        "the queue was handed over: {:?}",
        world.queued()
    );
}

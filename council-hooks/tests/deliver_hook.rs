//! `council-hooks --agent claude-code deliver-to-agent` end to end against the REAL bash hook it
//! replaces — `deliver-to-agent.sh` at the commit it was last whole at (`REFERENCE`), run beside the
//! libraries of the bash reference package (`support::BASH_REFERENCE`) — on Claude Code's recorded Read payload, against one stand-in mcp-server. Each
//! side works in a session of its own; what it says, what it asks the server and what it leaves in
//! its session are compared turn by turn: the first hand-over, its confirmation, a lost one, and a
//! call without a `tool_use_id`.

mod support;

use std::collections::BTreeMap;
use std::path::{Path, PathBuf};
use std::process::Command;

use serde_json::{json, Value};
use support::council::Council;
use support::{reference_hook_dir, stdout, Sandbox};

const REFERENCE: &str = "e51b74dd4d656bf29d3bfb2a6bfe87aaefb0b125";
const SIDES: [&str; 2] = ["s-bash", "s-prog"];

/// The bash package as it was at `REFERENCE` for this hook: the libraries of the reference package
/// (the tree has none since HK-3.5), the hook's own script from the commit, and no `config.json` —
/// the sandbox's environment is the whole config.
fn reference_package(sandbox: &Sandbox) -> PathBuf {
    let dir = sandbox.path().join("hooks-ref");
    std::fs::create_dir_all(&dir).unwrap();
    for entry in std::fs::read_dir(reference_hook_dir()).unwrap().flatten() {
        let name = entry.file_name();
        if name != "deliver-to-agent.sh" && name != "config.json" {
            std::os::unix::fs::symlink(entry.path(), dir.join(&name)).unwrap();
        }
    }
    let shown = Command::new("git")
        .args(["-C", env!("CARGO_MANIFEST_DIR"), "show"])
        .arg(format!(
            "{REFERENCE}:scripts/hooks/ai-council-conventions/deliver-to-agent.sh"
        ))
        .output()
        .unwrap();
    assert!(shown.status.success(), "the reference script is read");
    std::fs::write(dir.join("deliver-to-agent.sh"), shown.stdout).unwrap();
    dir
}

struct World {
    sandbox: Sandbox,
    council: Council,
    project: PathBuf,
    package: PathBuf,
}

fn rules_answer() -> String {
    json!({"text": "Project rules:\n  [MUST] Rule A, whole. (convention/a)", "versions": [["convention/a", 3]],
           "person_has_limits": true})
    .to_string()
}

fn world() -> World {
    let (council, url) = Council::serve(&[("POST /mcp/hooks/project-rules", &rules_answer())]);
    let mut sandbox = Sandbox::new();
    let project = sandbox.path().join("proj");
    std::fs::create_dir_all(project.join("src")).unwrap();
    std::fs::write(project.join("src/a.py"), "x = 1\n").unwrap();
    for (name, value) in [
        ("AI_COUNCIL_URL", url.clone()),
        ("AI_COUNCIL_MCP_URL", format!("{url}/mcp")),
        ("AI_COUNCIL_API_TOKEN", "aic_test".to_owned()),
        ("AI_COUNCIL_RETRIES", "0".to_owned()),
        ("CLAUDE_PROJECT_DIR", project.display().to_string()),
    ] {
        sandbox.set(name, &value);
    }
    let root = PathBuf::from(sandbox.var("AI_COUNCIL_STATE_ROOT"));
    let cache = council_hooks::project::resolution_file(&root, &project, "proj");
    std::fs::create_dir_all(cache.parent().unwrap()).unwrap();
    std::fs::write(cache, "p-1\n").unwrap();
    let package = reference_package(&sandbox);
    World {
        sandbox,
        council,
        project,
        package,
    }
}

impl World {
    fn transcript(&self, session: &str) -> PathBuf {
        self.sandbox.path().join(format!("{session}.jsonl"))
    }

    fn session_dir(&self, session: &str) -> PathBuf {
        PathBuf::from(self.sandbox.var("AI_COUNCIL_STATE_ROOT")).join(session)
    }

    /// Claude Code's recorded Read in `session`, as call `call` ("" for none).
    fn payload(&self, session: &str, call: &str) -> String {
        let recorded = Path::new(env!("CARGO_MANIFEST_DIR"))
            .join("tests/payloads/claude-code/before-read.json");
        let mut payload: Value =
            serde_json::from_str(&std::fs::read_to_string(recorded).unwrap()).unwrap();
        payload["tool_input"]["file_path"] =
            Value::from(self.project.join("src/a.py").display().to_string());
        payload["cwd"] = Value::from(self.project.display().to_string());
        payload["transcript_path"] = Value::from(self.transcript(session).display().to_string());
        payload["session_id"] = Value::from(session);
        match call {
            "" => payload.as_object_mut().unwrap().remove("tool_use_id"),
            _ => payload
                .as_object_mut()
                .unwrap()
                .insert("tool_use_id".into(), Value::from(call)),
        };
        payload.to_string()
    }

    /// One call to each side's hook; their answers.
    fn call(&self, call: &str) -> [String; 2] {
        SIDES.map(|session| {
            let payload_file = self.sandbox.path().join(format!("payload-{session}.json"));
            std::fs::write(&payload_file, self.payload(session, call)).unwrap();
            if session == "s-bash" {
                let script = self
                    .package
                    .join("deliver-to-agent.sh")
                    .display()
                    .to_string();
                let run = "bash \"$1\" < \"$2\"";
                stdout(
                    &self
                        .sandbox
                        .bash(run, &[&script, &payload_file.display().to_string()]),
                )
            } else {
                let args = ["--agent", "claude-code", "deliver-to-agent"];
                stdout(
                    &self
                        .sandbox
                        .hook(&args, &std::fs::read_to_string(&payload_file).unwrap()),
                )
            }
        })
    }

    /// Each side's transcript records its own last refusal on `call` — `text`, or what it said.
    fn record(&self, answers: &[String; 2], call: &str, text: Option<&str>) {
        for (session, answer) in SIDES.iter().zip(answers) {
            let said: Value = serde_json::from_str(answer).unwrap_or(Value::Null);
            let reason = said["hookSpecificOutput"]["permissionDecisionReason"]
                .as_str()
                .unwrap_or("");
            let content = text.map_or_else(
                || format!("PreToolUse:Read hook error: {reason}"),
                str::to_owned,
            );
            let row = json!({"type": "user", "message": {"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": call, "is_error": true, "content": content}]}});
            let mut file = std::fs::OpenOptions::new()
                .create(true)
                .append(true)
                .open(self.transcript(session))
                .unwrap();
            std::io::Write::write_all(&mut file, format!("{row}\n").as_bytes()).unwrap();
        }
    }
}

/// An answer as the person and the model read it, the hook's own path and the session taken out.
fn read(answer: &str, world: &World, session: &str) -> Value {
    if answer.trim().is_empty() {
        return Value::Null;
    }
    let said: Value = serde_json::from_str(answer).unwrap();
    let text = |v: &Value| {
        let script = world
            .package
            .join("deliver-to-agent.sh")
            .display()
            .to_string();
        let program = env!("CARGO_BIN_EXE_council-hooks");
        v.as_str().map(|s| {
            s.replace(&script, "HOOK")
                .replace(program, "HOOK")
                .replace(session, "SID")
        })
    };
    let specific = &said["hookSpecificOutput"];
    json!({"said": text(&said["systemMessage"]), "decision": specific["permissionDecision"],
           "reason": text(&specific["permissionDecisionReason"])})
}

/// Every file under the session, by path, with the session's name taken out; the hook's log and
/// the scratch the bash hook names by its pid are left out.
fn snapshot(world: &World, session: &str) -> BTreeMap<String, String> {
    let base = world.session_dir(session);
    let mut files = BTreeMap::new();
    let mut stack = vec![base.clone()];
    while let Some(dir) = stack.pop() {
        for entry in std::fs::read_dir(&dir).into_iter().flatten().flatten() {
            let path = entry.path();
            let name = path.strip_prefix(&base).unwrap().display().to_string();
            if path.is_dir() {
                stack.push(path);
            } else if !name.contains("log")
                && !name.starts_with("owed-now.")
                && !is_witness_evidence(&name)
            {
                let text = std::fs::read_to_string(&path).unwrap_or_default();
                files.insert(
                    name.clone(),
                    comparable(&name, &text.replace(session, "SID")),
                );
            }
        }
    }
    files
}

/// The program's own witness evidence (`refusal::SENTENCE`, `refusal::TRANSCRIPT_AT`): the bash
/// reference writes no such files, so the two sides' DEBT LAYOUT is compared without them. What they
/// are for is pinned by `deliver_pages` (a receipt under another call settles the page).
fn is_witness_evidence(name: &str) -> bool {
    name.ends_with("/sentence") || name.ends_with("/transcript_at")
}

/// A file's content with what may differ between the sides taken out: the clock, and the window
/// scan's offset — each transcript carries its own hook's path, so the two differ in length.
fn comparable(name: &str, text: &str) -> String {
    if name == "window-scan" {
        return text.split(' ').skip(1).collect::<Vec<_>>().join(" ");
    }
    text.split('\n')
        .map(|line| {
            line.split(' ')
                .map(|w| {
                    if w.len() == 10 && w.bytes().all(|b| b.is_ascii_digit()) {
                        "NOW"
                    } else {
                        w
                    }
                })
                .collect::<Vec<_>>()
                .join(" ")
        })
        .collect::<Vec<_>>()
        .join("\n")
}

fn assert_same_turn(world: &World, answers: &[String; 2], turn: &str) {
    let [bash, program] = answers;
    assert_eq!(
        read(program, world, SIDES[1]),
        read(bash, world, SIDES[0]),
        "{turn}: what is said"
    );
    assert_eq!(
        snapshot(world, SIDES[1]),
        snapshot(world, SIDES[0]),
        "{turn}: what is left"
    );
}

fn queue_item(world: &World, name: &str, text: &str) {
    for session in SIDES {
        let queue = world.session_dir(session).join("pending-delivery");
        std::fs::create_dir_all(&queue).unwrap();
        std::fs::write(queue.join(name), text).unwrap();
        std::fs::write(
            queue.join(format!(".rcp-{name}")),
            "AI Council: 1 entry about src/a.py",
        )
        .unwrap();
        std::fs::write(queue.join(format!(".reg-{name}")), "conv/k pending\n").unwrap();
    }
}

/// The bodies each side sent to the rules route, in order.
fn rules_asked(world: &World) -> Vec<Value> {
    let asked = world.council.asked();
    let rules = asked
        .iter()
        .filter(|a| a.line.starts_with("POST /mcp/hooks/project-rules"));
    rules
        .map(|a| serde_json::from_str(&a.body).unwrap())
        .collect()
}

#[test]
fn a_hand_over_is_made_and_confirmed_as_the_bash_hook_makes_and_confirms_it() {
    let world = world();
    queue_item(
        &world,
        "context-k1",
        "Rules for src/a.py\n  [MUST] Rule K.\n",
    );
    let first = world.call("toolu_1");
    let by_bash = read(&first[0], &world, SIDES[0]);
    let carried = by_bash["reason"]
        .as_str()
        .is_some_and(|r| r.contains("Rule A"));
    assert!(carried, "control: bash refused with the rulebook");
    assert_same_turn(&world, &first, "the first hand-over");
    let rules = rules_asked(&world);
    assert_eq!(rules.len(), 2, "control: each side asked once");
    assert_eq!(rules[1], rules[0], "the same render asked for");
    world.record(&first, "toolu_1", None);
    let second = world.call("toolu_2");
    assert_same_turn(&world, &second, "the confirmation");
    assert_eq!(
        rules_asked(&world).len(),
        2,
        "a marked window asks the server nothing"
    );
    let versions = world
        .session_dir(SIDES[1])
        .join("window-0/rulebook-p-1.versions");
    assert!(versions.is_file(), "control: the versions were booked");
}

#[test]
fn a_lost_hand_over_is_sent_again_with_the_correction() {
    let world = world();
    let first = world.call("toolu_1");
    world.record(
        &first,
        "toolu_1",
        Some("PreToolUse:Read hook error: BLOCKED by the knowledge-base gate."),
    );
    let again = world.call("toolu_2");
    let said = read(&again[0], &world, SIDES[0]);
    assert!(
        said["said"]
            .as_str()
            .is_some_and(|s| s.contains("did not reach the agent")),
        "control: bash corrected itself"
    );
    assert_same_turn(&world, &again, "the repeat");
}

#[test]
fn a_call_without_an_id_is_booked_at_the_print() {
    let world = world();
    let first = world.call("");
    assert_same_turn(&world, &first, "booked at the print");
    assert!(
        world
            .session_dir(SIDES[1])
            .join("window-0/rulebook-p-1")
            .is_file(),
        "control: the marker is written at once"
    );
    let second = world.call("");
    assert_eq!(
        second,
        [String::new(), String::new()],
        "nothing more to hand over"
    );
}

#[test]
fn a_hand_over_without_a_verdict_holds_the_next_call_then_is_sent_again() {
    let world = world();
    let first = world.call("toolu_1");
    assert_same_turn(&world, &first, "the hand-over");
    let held = world.call("toolu_2");
    assert_eq!(
        held,
        [String::new(), String::new()],
        "nothing new while the verdict is pending"
    );
    assert_same_turn(&world, &held, "holding");
    std::fs::File::open(
        world
            .session_dir(SIDES[1])
            .join("owed-delivery/toolu_1/phrase"),
    )
    .unwrap()
    .set_modified(std::time::SystemTime::UNIX_EPOCH)
    .unwrap();
    let again = world.call("toolu_3");
    let said = read(&again[0], &world, SIDES[0]);
    let corrected = said["said"]
        .as_str()
        .is_some_and(|s| s.contains("never confirmed"));
    assert!(corrected, "control: bash gave up waiting and said so");
    assert_same_turn(&world, &again, "sent again");
}

#[test]
fn a_rulebook_the_transcript_already_holds_is_not_sent_again() {
    let world = world();
    let sentence = "PreToolUse:Read hook error: Read was not run yet — this session is receiving \
                    the project rulebook in full first (project p-1).";
    world.record(&[String::new(), String::new()], "toolu_0", Some(sentence));
    let resumed = world.call("toolu_1");
    assert_eq!(
        resumed,
        [String::new(), String::new()],
        "the window holds it"
    );
    assert_same_turn(&world, &resumed, "a resumed window");
    let marker = world.session_dir(SIDES[1]).join("window-0/rulebook-p-1");
    assert!(
        marker.is_file(),
        "control: the marker is restored from the transcript"
    );
}

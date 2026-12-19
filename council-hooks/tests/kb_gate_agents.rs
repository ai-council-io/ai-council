//! The KB-first gate in Codex and Qwen Code, on the records those agents wrote themselves
//! (`tests/transcripts/<agent>/`, Codex 0.169.0 and Qwen Code 0.25.0 on a fake model, 2026-11-27)
//! and their payloads (`tests/payloads/<agent>/`): a read of the project's code is refused until the
//! agent asked the knowledge base about that part of the project in its current window; the window
//! ends at the agent's own compaction; the refusal speaks of the agent's own ways to its tools.
//!
//! In both records the knowledge call names `services/graph-service`, the shell call refused names
//! `DENYME`, and the refusal's reason opens with `PROBE-DENY-REASON`.

mod support;

use std::fs;
use std::path::{Path, PathBuf};

use council_hooks::adapters::claude_transcripts::{CLAUDE_CODE, CODEX, QWEN_CODE};
use council_hooks::refusal::{self, Debtor, Verdict};
use council_hooks::transcript::Form;
use council_hooks::{project, window};
use serde_json::{json, Value};
use support::{stdout, Sandbox};

const PHRASE: &str = "BLOCKED by the AI Council KB-first gate";
const PROJECT: &str = "p-gate";

struct Agent {
    id: &'static str,
    before_shell: &'static str,
    after_kb: &'static str,
    record: &'static str,
    compacted: &'static str,
    /// The line of `record` that is the knowledge call.
    asked: &'static str,
    /// The line of `compacted` that is a compaction.
    compaction: &'static str,
}

const CODEX_AGENT: Agent = Agent {
    id: "codex",
    before_shell: include_str!("payloads/codex/before-shell.json"),
    after_kb: include_str!("payloads/codex/after-mcp-kb.json"),
    record: include_str!("transcripts/codex/rollout.jsonl"),
    compacted: include_str!("transcripts/codex/rollout-compacted.jsonl"),
    asked: "\"namespace\":\"mcp__ai_council\"",
    compaction: "\"type\":\"compacted\"",
};

const QWEN_AGENT: Agent = Agent {
    id: "qwen-code",
    before_shell: include_str!("payloads/qwen-code/before-shell.json"),
    after_kb: include_str!("payloads/qwen-code/after-mcp-kb.json"),
    record: include_str!("transcripts/qwen-code/chat.jsonl"),
    compacted: include_str!("transcripts/qwen-code/chat-compressed.jsonl"),
    asked: "\"name\":\"tool_call\"",
    compaction: "\"chat_compression\"",
};

struct Stand {
    sandbox: Sandbox,
    checkout: PathBuf,
    root: PathBuf,
    record: PathBuf,
}

/// A checkout known to Council as `PROJECT` from a cached resolution (no hook asks the network),
/// with the agent's MCP registration in its home as Council's installer writes it.
fn stand(agent: &Agent) -> Stand {
    let sandbox = Sandbox::new();
    let checkout = sandbox.path().join("proj");
    for file in ["services/graph-service/x.py", "reporting/service.py"] {
        fs::create_dir_all(checkout.join(file).parent().unwrap()).unwrap();
        fs::write(checkout.join(file), "x = 1\n").unwrap();
    }
    let root = PathBuf::from(sandbox.var("AI_COUNCIL_STATE_ROOT"));
    let cache = project::resolution_file(&root, &checkout, "proj");
    fs::create_dir_all(cache.parent().unwrap()).unwrap();
    fs::write(&cache, PROJECT).unwrap();
    register(&sandbox, agent.id);
    let record = sandbox.path().join("record.jsonl");
    Stand {
        sandbox,
        checkout,
        root,
        record,
    }
}

fn register(sandbox: &Sandbox, agent: &str) {
    let home = PathBuf::from(sandbox.var("HOME"));
    if agent == "codex" {
        fs::create_dir_all(home.join(".codex")).unwrap();
        let table = "[mcp_servers.ai-council]\nurl = \"http://council.test/mcp\"\n";
        fs::write(home.join(".codex/config.toml"), table).unwrap();
    } else {
        fs::create_dir_all(home.join(".qwen")).unwrap();
        let entry = json!({"mcpServers": {"ai-council": {"httpUrl": "http://council.test/mcp"}}});
        fs::write(home.join(".qwen/settings.json"), entry.to_string()).unwrap();
    }
}

/// The record as it stood when its last line holding `needle` was written — the fake model of the
/// Qwen probe asked again after every compression, so the whole record ends inside a fresh question.
fn through_last(record: &str, needle: &str) -> String {
    let lines: Vec<&str> = record.lines().collect();
    let last = lines.iter().rposition(|l| l.contains(needle)).unwrap();
    format!("{}\n", lines[..=last].join("\n"))
}

/// The record's lines before the first that holds `needle`, or all of it.
fn before(record: &str, needle: &str) -> String {
    let lines: Vec<&str> = record.lines().take_while(|l| !l.contains(needle)).collect();
    format!("{}\n", lines.join("\n"))
}

fn payload(stand: &Stand, fixture: &str, session: &str, command: &str) -> String {
    let mut payload: Value = serde_json::from_str(fixture).unwrap();
    payload["session_id"] = json!(session);
    payload["cwd"] = json!(stand.checkout.display().to_string());
    payload["transcript_path"] = json!(stand.record.display().to_string());
    if !command.is_empty() {
        payload["tool_input"] = json!({ "command": command });
    }
    payload.to_string()
}

/// The gate's answer to a shell `command` with the agent's record holding `record`.
fn gate(stand: &Stand, agent: &Agent, record: &str, session: &str, command: &str) -> String {
    fs::write(&stand.record, record).unwrap();
    let stdin = payload(stand, agent.before_shell, session, command);
    let output = stand
        .sandbox
        .hook(&["--agent", agent.id, "kb-gate"], &stdin);
    assert_eq!(output.status.code(), Some(0), "{output:?}");
    stdout(&output)
}

fn reason(answer: &str) -> String {
    let out: Value = serde_json::from_str(answer.trim()).unwrap_or(Value::Null);
    let specific = &out["hookSpecificOutput"];
    assert_eq!(
        specific["permissionDecision"], "deny",
        "not a refusal: {answer}"
    );
    specific["permissionDecisionReason"]
        .as_str()
        .unwrap()
        .to_owned()
}

fn each(test: impl Fn(&Agent)) {
    for agent in [&CODEX_AGENT, &QWEN_AGENT] {
        test(agent);
    }
}

/// An agent whose channel beside a call is narrow gets the refusal's own words AGAIN in
/// `additionalContext`: measured on Codex 0.177.1, a deny inside an `exec` cell loses its reason while
/// `additionalContext` from the same answer reaches the model (`knowledge/note/2e07764e…`).
#[test]
fn a_narrow_channel_carries_the_refusal_beside_the_call_too() {
    each(|agent| {
        let stand = stand(agent);
        let record = before(agent.record, agent.asked);
        let answer = gate(
            &stand,
            agent,
            &record,
            "s-9",
            "grep -rn Entry scripts/internal",
        );
        let out: Value = serde_json::from_str(answer.trim()).unwrap_or(Value::Null);
        let specific = &out["hookSpecificOutput"];
        let beside = specific["additionalContext"].as_str().unwrap_or_default();
        assert!(
            beside.contains("BLOCKED by the AI Council KB-first gate"),
            "the refusal rides beside the call: {answer}"
        );
        assert_eq!(
            specific["additionalContext"], specific["permissionDecisionReason"],
            "the same words, in the channel that is not lost"
        );
    });
}

#[test]
fn a_read_of_code_before_any_question_is_refused() {
    each(|agent| {
        let stand = stand(agent);
        let record = before(agent.record, agent.asked);
        let answer = gate(
            &stand,
            agent,
            &record,
            "s-1",
            "cat services/graph-service/x.py",
        );
        let why = reason(&answer);
        assert!(why.contains(PHRASE), "{}: {why}", agent.id);
        assert!(
            why.contains("You have not asked the knowledge base anything yet."),
            "{}: {why}",
            agent.id
        );
    });
}

#[test]
fn a_question_about_the_place_in_the_agent_s_own_record_opens_it() {
    each(|agent| {
        let stand = stand(agent);
        let answer = gate(
            &stand,
            agent,
            agent.record,
            "s-2",
            "cat services/graph-service/x.py",
        );
        assert_eq!(answer, "", "{}: {answer}", agent.id);
    });
}

#[test]
fn a_question_about_another_place_does_not_open_this_one() {
    each(|agent| {
        let stand = stand(agent);
        let answer = gate(
            &stand,
            agent,
            agent.record,
            "s-3",
            "cat reporting/service.py",
        );
        let why = reason(&answer);
        assert!(
            why.contains("You have asked the knowledge base once in your current context window, but none of those questions named reporting"),
            "{}: {why}",
            agent.id
        );
    });
}

/// The knowledge call in both records names `services/graph-service`: a root folder that shares
/// only its last segment is another place.
#[test]
fn a_question_opens_the_path_it_names_not_a_root_folder_named_like_its_tail() {
    each(|agent| {
        let stand = stand(agent);
        fs::create_dir_all(stand.checkout.join("graph-service")).unwrap();
        fs::write(stand.checkout.join("graph-service/x.py"), "x = 1\n").unwrap();
        let answer = gate(&stand, agent, agent.record, "s-5", "cat graph-service/x.py");
        let why = reason(&answer);
        assert!(
            why.contains("none of those questions named graph-service"),
            "{}: {why}",
            agent.id
        );
    });
}

/// The record of the knowledge call says more than the question: the call's own id (Codex
/// `call_kb`, Qwen `call_1`), and in Qwen's the session's `cwd` (`/work/cwd`) and the model
/// (`probe`). A folder named like any of them is no place the question named.
#[test]
fn what_the_call_s_record_says_besides_the_question_names_no_place() {
    let others: [(&Agent, &[&str]); 2] = [
        (&CODEX_AGENT, &["call_kb"]),
        (&QWEN_AGENT, &["cwd", "call_1", "probe"]),
    ];
    for (agent, places) in others {
        for place in places {
            let stand = stand(agent);
            fs::create_dir_all(stand.checkout.join(place)).unwrap();
            fs::write(stand.checkout.join(place).join("x.py"), "x = 1\n").unwrap();
            let read = format!("cat {place}/x.py");
            let why = reason(&gate(&stand, agent, agent.record, "s-6", &read));
            let named = format!("none of those questions named {place}");
            assert!(why.contains(&named), "{} {place}: {why}", agent.id);
        }
    }
}

#[test]
fn a_question_asked_before_the_agent_s_own_compaction_does_not_count() {
    each(|agent| {
        let stand = stand(agent);
        let record = through_last(agent.compacted, agent.compaction);
        let answer = gate(
            &stand,
            agent,
            &record,
            "s-4",
            "cat services/graph-service/x.py",
        );
        let why = reason(&answer);
        assert!(
            why.contains("all of them before this conversation was last compacted"),
            "{}: {why}",
            agent.id
        );
    });
}

#[test]
fn without_council_s_mcp_server_the_gate_lets_the_call_through() {
    each(|agent| {
        let stand = stand(agent);
        let home = PathBuf::from(stand.sandbox.var("HOME"));
        let _ = fs::remove_file(home.join(".codex/config.toml"));
        let _ = fs::remove_file(home.join(".qwen/settings.json"));
        let record = before(agent.record, agent.asked);
        let answer = gate(
            &stand,
            agent,
            &record,
            "s-5",
            "cat services/graph-service/x.py",
        );
        assert_eq!(answer, "", "{}: {answer}", agent.id);
    });
}

/// The refusal the gate gives `agent` for a read before any question.
fn first_refusal(agent: &Agent) -> String {
    let stand = stand(agent);
    let record = before(agent.record, agent.asked);
    let command = "cat services/graph-service/x.py";
    reason(&gate(&stand, agent, &record, "s-6", command))
}

/// Claude Code's own ways of loading tools and reconnecting. The waiver command is no longer one of
/// them: Codex sends the same words as a message (HK-7.49, part 3), so it is checked per agent.
const CLAUDE_CODE_ONLY: [&str; 3] = ["ToolSearch", "/mcp menu", "stdio bridge"];

fn says_nothing_of_claude_code(agent: &str, said: &str) {
    for word in CLAUDE_CODE_ONLY {
        assert!(!said.contains(word), "{agent} told {word:?}: {said}");
    }
}

#[test]
fn the_refusal_names_codex_s_own_ways_and_none_of_claude_code_s() {
    let codex = first_refusal(&CODEX_AGENT);
    says_nothing_of_claude_code("Codex", &codex);
    for word in [
        "restarting Codex",
        "If the mcp__ai_council__* knowledge tools",
        "registered in ",
        "council-without-kb",
    ] {
        assert!(codex.contains(word), "{word:?}: {codex}");
    }
}

#[test]
fn the_refusal_names_qwen_s_own_ways_and_none_of_claude_code_s() {
    let qwen = first_refusal(&QWEN_AGENT);
    says_nothing_of_claude_code("Qwen", &qwen);
    assert!(
        !qwen.contains("council-without-kb"),
        "Qwen has no reader of the person's waiver yet, so its refusal must not offer one: {qwen}"
    );
    for word in [
        "tool_search(query=\"select:mcp__ai-council__list_knowledge\") — then call it through tool_call(name=\"mcp__ai-council__list_knowledge\"",
        "http to http://council.test/mcp",
        "restarting Qwen Code",
    ] {
        assert!(qwen.contains(word), "{word:?}: {qwen}");
    }
}

/// The person's own message waives the gate for the conversation, read out of Codex's rollout — the
/// shape `codex exec "/council-without-kb"` writes (measured on 0.175.0, `rollout-waiver-open.jsonl`).
#[test]
fn the_person_s_own_message_waives_the_gate_in_codex() {
    let stand = stand(&CODEX_AGENT);
    let open = include_str!("transcripts/codex/rollout-waiver-open.jsonl");
    let allowed = gate(
        &stand,
        &CODEX_AGENT,
        open,
        "s-8",
        "cat services/graph-service/x.py",
    );
    assert!(
        allowed.trim().is_empty(),
        "the person waived the gate for this conversation: {allowed}"
    );
    let without: Vec<&str> = open
        .lines()
        .filter(|line| !line.contains("council-without-kb"))
        .collect();
    let refused = gate(
        &stand,
        &CODEX_AGENT,
        &format!("{}\n", without.join("\n")),
        "s-9",
        "cat services/graph-service/x.py",
    );
    assert!(
        refused.contains(PHRASE),
        "control: without the person's message the read is refused: {refused}"
    );
}

/// Qwen records the model's id of a call (`tool_call_id`), so the refusal is owed under that id —
/// the only one its record can be asked about later.
#[test]
fn a_qwen_refusal_is_owed_under_the_id_its_record_names() {
    let stand = stand(&QWEN_AGENT);
    let record = before(QWEN_AGENT.record, QWEN_AGENT.asked);
    reason(&gate(
        &stand,
        &QWEN_AGENT,
        &record,
        "s-7",
        "cat services/graph-service/x.py",
    ));
    let owed = window::window_dir(
        &stand.root,
        "s-7",
        "",
        window::Transcript {
            path: stand.record.to_str().unwrap(),
            mark: None,
        },
    )
    .unwrap()
    .join(format!("kb-denials-{PROJECT}/owed"));
    let names: Vec<String> = fs::read_dir(&owed)
        .unwrap()
        .map(|e| e.unwrap().file_name().to_string_lossy().into_owned())
        .collect();
    assert_eq!(names, ["call_1"], "{owed:?}");
}

fn owed(root: &Path, call: &str, phrase: &str) -> PathBuf {
    let debtor = Debtor {
        root,
        session: "s-w",
        agent: "",
        who: "kb-gate",
    };
    debtor.owe(call, phrase).unwrap()
}

fn verdict(record: &str, call: &str, form: &Form) -> Verdict {
    verdict_of(record, call, "PROBE-DENY-REASON", form)
}

fn verdict_of(record: &str, call: &str, phrase: &str, form: &Form) -> Verdict {
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("record.jsonl");
    fs::write(&path, record).unwrap();
    let debt = owed(dir.path(), call, phrase);
    refusal::verdict(&debt, &path.display().to_string(), Some(form)).0
}

/// The gate's own refusals, as Codex 0.169.0 recorded them live against the stand (2026-11-27): the
/// reason rides after Codex's words and opens with the provenance header, and the witness finds the
/// gate's sentence past both. The record leaves out the knowledge answer and the code the later calls
/// printed (`call_b`, `call_c`).
#[test]
fn the_gate_s_own_refusal_is_witnessed_in_codex_s_rollout() {
    let record = include_str!("transcripts/codex/rollout-gate.jsonl");
    assert_eq!(
        verdict_of(record, "call_a", PHRASE, &CODEX),
        Verdict::Arrived
    );
    assert_eq!(
        verdict_of(record, "call_a2", PHRASE, &CODEX),
        Verdict::Arrived
    );
    assert_eq!(
        verdict_of(record, "call_a", "BLOCKED by another hook", &CODEX),
        Verdict::Lost,
        "control: another hook's sentence is not this one's"
    );
}

#[test]
fn a_refusal_is_witnessed_in_the_agent_s_own_record() {
    let codex = CODEX_AGENT.record;
    assert_eq!(verdict(codex, "call_deny", &CODEX), Verdict::Arrived);
    assert_eq!(verdict(codex, "call_patch", &CODEX), Verdict::Arrived);
    assert_eq!(verdict(codex, "call_after", &CODEX), Verdict::Lost);
    assert_eq!(verdict(codex, "call_kb", &CODEX), Verdict::Lost);
    assert_eq!(verdict(codex, "call_none", &CODEX), Verdict::Unknown);
    let qwen = QWEN_AGENT.record;
    assert_eq!(verdict(qwen, "call_2", &QWEN_CODE), Verdict::Arrived);
    assert_eq!(verdict(qwen, "call_3", &QWEN_CODE), Verdict::Lost);
    // Control: read as Claude Code's, neither record answers at all.
    assert_eq!(verdict(codex, "call_deny", &CLAUDE_CODE), Verdict::Unknown);
    assert_eq!(verdict(qwen, "call_2", &CLAUDE_CODE), Verdict::Unknown);
}

/// The window a reader holds, before and after the rest of `record` lands.
fn windows(record: &str, cut: &str, form: &Form) -> (PathBuf, PathBuf) {
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("record.jsonl");
    fs::write(&path, before(record, cut)).unwrap();
    let text = path.display().to_string();
    let own = window::Transcript {
        path: &text,
        mark: Some(form.compaction),
    };
    let first = window::window_dir(dir.path(), "s-win", "", own).unwrap();
    fs::write(&path, record).unwrap();
    let second = window::window_dir(dir.path(), "s-win", "", own).unwrap();
    (first, second)
}

#[test]
fn the_agent_s_own_compaction_opens_a_new_window() {
    let codex = CODEX_AGENT.compacted;
    let (first, second) = windows(codex, CODEX_AGENT.compaction, &CODEX);
    assert_ne!(first.file_name(), second.file_name());
    let qwen = QWEN_AGENT.compacted;
    let (first, second) = windows(qwen, QWEN_AGENT.compaction, &QWEN_CODE);
    assert_ne!(first.file_name(), second.file_name());
    // Control: Claude Code's mark sees no compaction in Codex's record.
    let (first, second) = windows(codex, CODEX_AGENT.compaction, &CLAUDE_CODE);
    assert_eq!(first.file_name(), second.file_name());
}

/// A refused place, then `kb-marker` after the agent's knowledge call: the place is open in this
/// window, and the agent's own compaction shuts it again.
#[test]
fn a_knowledge_call_opens_the_window_until_the_agent_compacts() {
    for agent in [&CODEX_AGENT, &QWEN_AGENT] {
        let stand = stand(agent);
        let early = before(agent.compacted, agent.compaction);
        let refused = gate(&stand, agent, &early, "s-8", "cat reporting/service.py");
        assert!(reason(&refused).contains(PHRASE), "{}: {refused}", agent.id);
        let after = payload(&stand, agent.after_kb, "s-8", "");
        let marked = stand
            .sandbox
            .hook(&["--agent", agent.id, "kb-marker"], &after);
        assert_eq!(marked.status.code(), Some(0), "{marked:?}");
        let open = gate(&stand, agent, &early, "s-8", "cat reporting/service.py");
        assert_eq!(
            open, "",
            "{}: the marker did not open the window: {open}",
            agent.id
        );
        let compacted = through_last(agent.compacted, agent.compaction);
        let shut = gate(&stand, agent, &compacted, "s-8", "cat reporting/service.py");
        assert!(reason(&shut).contains(PHRASE), "{}: {shut}", agent.id);
    }
}

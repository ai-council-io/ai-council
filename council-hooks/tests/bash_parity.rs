//! The program against the bash hook libraries it stands beside: on the same input both must
//! answer the same, or a bash hook and the program would disagree about one state, one log and
//! one payload (HK-2.1). Each case runs the REAL library under `scripts/hooks`.

mod support;

use council_hooks::adapters::{self, claude};
use council_hooks::event::{Inbound, Reply};
use council_hooks::log::HookLog;
use council_hooks::places::Places;
use council_hooks::state;
use regex::Regex;
use serde_json::Value;
use support::{stdout, Sandbox};

#[test]
fn a_session_lives_where_common_sh_puts_it() {
    let sandbox = Sandbox::new();
    let ids = [
        "s-1234",
        "",
        "a/b",
        "_projects",
        "_x",
        "orphaned-render-outbox",
        ".",
        "..",
        "with space",
        "дом",
    ];
    for id in ids {
        let bash = stdout(&sandbox.bash("hook_session_dir \"$1\"", &[id]));
        let program: Value =
            serde_json::from_str(&stdout(&sandbox.program(&["places", "--session", id]))).unwrap();
        assert_eq!(program["session_dir"], bash.trim_end(), "session id {id:?}");
    }
    let own = stdout(&sandbox.bash("hook_session_dir s-1234", &[]));
    let nameless = stdout(&sandbox.bash("hook_session_dir ''", &[]));
    assert_ne!(
        own, nameless,
        "control: a real id gets a directory of its own"
    );
}

#[test]
fn the_projects_directory_is_the_one_common_sh_names() {
    let sandbox = Sandbox::new();
    let bash = stdout(&sandbox.bash("hook_project_state_dir", &[]));
    let root = Places::resolve(&sandbox.env()).state_root;
    assert_eq!(
        state::project_state_dir(&root).display().to_string(),
        bash.trim_end()
    );
}

fn agent_by_bash(sandbox: &Sandbox, payload: &str) -> String {
    stdout(&sandbox.bash("hook_foreign_agent \"$1\"", &[payload]))
}

fn agent_by_program(payload: &str) -> String {
    let (_, dialect) = adapters::for_agent("claude-code").unwrap();
    match dialect.read(payload) {
        Inbound::StepAside(caller) => caller.agent.to_owned(),
        _ => String::new(),
    }
}

/// (payload, the agent it comes from — "" for Claude Code).
const FOREIGN_CASES: &[(&str, &str)] = &[
    (
        r#"{"session_id":"s-1","hook_event_name":"PreToolUse","tool_name":"Read"}"#,
        "",
    ),
    (
        r#"{"conversation_id":"c-1","hook_event_name":"beforeShellExecution"}"#,
        "cursor",
    ),
    (r#"{"cursor_version":"1.7","session_id":"s-1"}"#, "cursor"),
    (
        r#"{"hookEventName":"PreToolUse","sessionId":"g-1"}"#,
        "grok-build",
    ),
    // A Claude Code prompt that only MENTIONS a foreign key.
    (
        r#"{"session_id":"s-1","prompt":"what is \"sessionId\" here"}"#,
        "",
    ),
    (
        r#"{"sessionId":"","hookEventName":null,"session_id":"s-1"}"#,
        "",
    ),
    // Each marker on its own: a table where every foreign payload carried hookEventName could
    // not tell whether the other two keys are recognised at all.
    (r#"{"sessionId":"g-1","session_id":"s-1"}"#, "grok-build"),
    (r#"{"workspaceRoot":"/w","session_id":"s-1"}"#, "grok-build"),
    (r#"{"generation_id":"g-1"}"#, "cursor"),
    // Not JSON: common.sh's reader takes it as an empty document, so no field is present.
    (r#"not json but "cursor_version" is in it"#, ""),
];

#[test]
fn another_agent_is_recognised_as_common_sh_recognises_it() {
    let sandbox = Sandbox::new();
    for &(payload, expected) in FOREIGN_CASES {
        assert_eq!(
            agent_by_bash(&sandbox, payload),
            expected,
            "bash on {payload}"
        );
        assert_eq!(agent_by_program(payload), expected, "program on {payload}");
    }
}

fn rendered_by_bash(sandbox: &Sandbox, event: &str, context: &str, said: &str) -> String {
    let payload = format!(r#"{{"session_id":"s-1","hook_event_name":"{event}"}}"#);
    let script = "INPUT=\"$1\"; hook_log_output \"$2\" \"$3\"";
    stdout(&sandbox.bash(script, &[&payload, context, said]))
}

#[test]
fn the_answer_is_what_hook_log_output_prints() {
    let mut sandbox = Sandbox::new();
    sandbox.set("AI_COUNCIL_HOOK_LOG", "0");
    let contexts = ["plain", "строка «кириллицы»", "quote \" and\nnewline\ttab"];
    for event in [
        "PreToolUse",
        "PostToolUse",
        "UserPromptSubmit",
        "SessionStart",
    ] {
        for context in contexts {
            for said in ["", "a line for the person"] {
                let reply = Reply::said(context.to_owned(), said.to_owned());
                let bash = rendered_by_bash(&sandbox, event, context, said);
                let program = claude::render(event, &reply);
                assert_same_answer(&bash, &program, event);
            }
        }
    }
}

/// JSON is compared as JSON: Claude Code reads the envelope, not its spacing, and bash writes it
/// with python's `json.dumps`. Plain text is compared byte for byte.
fn assert_same_answer(bash: &str, program: &str, event: &str) {
    if event.ends_with("ToolUse") {
        let bash: Value =
            serde_json::from_str(bash).unwrap_or_else(|_| panic!("bash printed {bash:?}"));
        let program: Value = serde_json::from_str(program).unwrap();
        assert_eq!(bash, program, "{event}");
    } else {
        assert_eq!(bash, program, "{event}");
    }
}

#[test]
fn a_log_line_reads_like_a_hook_log_sh_line() {
    let sandbox = Sandbox::new();
    let bash_log = sandbox.path().join("bash.log");
    let script = "hook_log_init t; hook_log_input \"$1\"; hook_log_step 'x y'; hook_log_output out said; hook_log_input ''; hook_log_end 0";
    let mut bash_box = Sandbox::new();
    bash_box.set("AI_COUNCIL_HOOK_LOG_FILE", &bash_log.display().to_string());
    bash_box.bash(script, &[r#"{"a":1}"#]);

    let mut program_box = Sandbox::new();
    let program_log = sandbox.path().join("program.log");
    program_box.set(
        "AI_COUNCIL_HOOK_LOG_FILE",
        &program_log.display().to_string(),
    );
    let log = HookLog::start("t", &program_box.env());
    log.input(r#"{"a":1}"#);
    log.step("x y");
    log.output("out", Some("said"));
    log.input("");
    log.end(0);

    let (bash, program) = (read_log(&bash_log), read_log(&program_log));
    assert_eq!(bodies(&bash), bodies(&program));
    assert_eq!(
        bash.len(),
        7,
        "control: the bash run wrote its lines, got {bash:?}"
    );
}

fn read_log(path: &std::path::Path) -> Vec<String> {
    std::fs::read_to_string(path)
        .unwrap()
        .lines()
        .map(str::to_owned)
        .collect()
}

/// Each line without its time, pid and duration — the parts that differ between two runs. The
/// prefix is the one every reader of the hook log anchors on.
fn bodies(lines: &[String]) -> Vec<String> {
    let prefix = Regex::new(r"^\[\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\.\d{3}\] \[t:\d+\] (.*)$").unwrap();
    let duration = Regex::new(r"duration=\d+ms$").unwrap();
    lines
        .iter()
        .map(|line| {
            let body = prefix
                .captures(line)
                .unwrap_or_else(|| panic!("not a hook log line: {line}"));
            duration.replace(&body[1], "duration=Nms").into_owned()
        })
        .collect()
}

fn plan_cases(home: &str) -> Vec<(&'static str, String, &'static str)> {
    let plans = format!("{home}/.claude/plans");
    vec![
        ("Write", format!("{plans}/p.md"), "default"),
        ("Read", format!("{plans}/p.md"), "default"),
        ("Write", format!("{plans}/"), "default"),
        ("Write", format!("{plans}/../x.md"), "default"),
        ("Write", format!("{plans}/a/.."), "default"),
        ("Write", "/work/docs/plan.md".to_owned(), "plan"),
        ("Edit", "/work/docs/plan.md".to_owned(), "plan"),
        ("MultiEdit", "/work/x.py".to_owned(), "plan"),
        ("Read", "/work/x.py".to_owned(), "plan"),
        ("Bash", "/work/x.py".to_owned(), "plan"),
        ("Write", "/work/x.py".to_owned(), "acceptEdits"),
        ("Write", "/other/plans/p.md".to_owned(), "default"),
        ("Read", "/custom/conf/plans/x.md".to_owned(), "default"),
    ]
}

#[test]
fn plan_work_is_what_common_sh_calls_plan_work() {
    let mut sandbox = Sandbox::new();
    let cases = plan_cases(&sandbox.var("HOME"));
    for config in ["", "/custom/conf", "/custom/conf/"] {
        sandbox.set("CLAUDE_CONFIG_DIR", config);
        let env = sandbox.env();
        let mut answers = Vec::new();
        for (tool, path, mode) in &cases {
            let said = sandbox.bash(
                "hook_is_plan_work \"$1\" \"$2\" \"$3\"; echo $?",
                &[tool, path, mode],
            );
            let bash = stdout(&said).trim() == "0";
            let writes = matches!(*tool, "Write" | "Edit" | "MultiEdit");
            let program = council_hooks::plan_work::is_plan_work(writes, path, mode, &env);
            assert_eq!(program, bash, "{tool} {path} {mode} config={config:?}");
            answers.push(program);
        }
        // Known answers: a write in plan mode is plan work, a write outside it is not.
        assert!(answers[5] && !answers[10], "control: {answers:?}");
        assert_eq!(
            answers[12],
            !config.is_empty(),
            "the plans directory follows CLAUDE_CONFIG_DIR"
        );
    }
}

/// A transcript rewritten from its first byte, longer than everything the steps before wrote.
const LONG_REWRITE: &str = concat!(
    "{\"type\":\"rewritten from the start\",\"pad\":\"",
    "0123456789012345678901234567890123456789012345678901234567890123456789012345678901234567890123456789",
    "0123456789012345678901234567890123456789012345678901234567890123456789012345678901234567890123456789",
    "0123456789012345678901234567890123456789012345678901234567890123456789012345678901234567890123456789",
    "\"}\n"
);

/// The steps a reader's transcript goes through, each followed by one hook call.
fn transcript_steps() -> Vec<(&'static str, &'static str)> {
    vec![
        ("write", "{\"type\":\"user\"}\n"),
        ("append", "{\"type\":\"assistant\",\"text\":\"\\\"subtype\\\":\\\"compact_boundary\\\" quoted\"}\n"),
        ("append", "{\"type\":\"system\",\"subtype\": \"compact_boundary\"}\n"),
        ("append", "{\"type\":\"system\",\"subtype\":\"compact_boundary\"}\n{\"subtype\" :\t\"compact_boundary\"}\n"),
        ("same", ""),
        // Rewritten LONGER, the first bytes changed: only the fingerprint can see it.
        ("write", LONG_REWRITE),
        ("write", "{\"type\":\"rewritten\"}\n"),
        ("write", ""),
    ]
}

fn step_transcript(file: &std::path::Path, how: &str, text: &str) {
    use std::io::Write;
    match how {
        "write" => std::fs::write(file, text).unwrap(),
        "append" => {
            let mut out = std::fs::OpenOptions::new().append(true).open(file).unwrap();
            out.write_all(text.as_bytes()).unwrap();
        }
        _ => {}
    }
}

/// The window directory's name and its scan record, as bash and the program leave them.
fn window_and_scan(dir: &str) -> (String, String) {
    let path = std::path::Path::new(dir);
    let scan =
        std::fs::read_to_string(path.parent().unwrap().join("window-scan")).unwrap_or_default();
    (
        path.file_name().unwrap().to_string_lossy().into_owned(),
        scan,
    )
}

/// One reader's steps through bash in one sandbox and through the program in another; the window
/// names in order.
fn windows_of(agent: &str) -> Vec<String> {
    let (bash_box, program_box) = (Sandbox::new(), Sandbox::new());
    let transcript = bash_box.path().join("t.jsonl");
    let root = std::path::PathBuf::from(program_box.var("AI_COUNCIL_STATE_ROOT"));
    let mut names = Vec::new();
    for (how, text) in transcript_steps() {
        step_transcript(&transcript, how, text);
        let t = transcript.display().to_string();
        let bash = stdout(&bash_box.bash("hook_window_dir s-w \"$1\" \"$2\"", &[agent, &t]));
        let program =
            council_hooks::window::window_dir(&root, "s-w", agent, support::claude_code(&t))
                .unwrap();
        let (bash, program) = (
            window_and_scan(bash.trim()),
            window_and_scan(&program.display().to_string()),
        );
        assert_eq!(program, bash, "{agent:?} after {how} {text:?}");
        names.push(bash.0);
    }
    names
}

#[test]
fn a_window_counts_compactions_as_common_sh_counts_them() {
    for agent in ["", "a1b2c3d4e5f6a7b8c", "../x"] {
        let named = council_hooks::window::agent_transcript("/t/s.jsonl", agent);
        assert!(
            agent.is_empty() || named.starts_with("/t/s/subagents/agent-"),
            "{named}"
        );
        let names = windows_of(agent);
        // Known answers: a quoted marker opens nothing, one marker one window, two lines two, a
        // longer rewrite one more. A shorter one opens one more and is not recorded (only a reader
        // further in replaces the record), so each later call reads the same next window.
        assert_eq!(
            names,
            [
                "window-0", "window-0", "window-1", "window-3", "window-3", "window-4", "window-5",
                "window-5"
            ],
            "{agent:?}"
        );
    }
}

#[test]
fn cksum_is_the_posix_one() {
    for text in ["", "a", "hello world\n", "\u{ab}AICPROBE\u{bb}"] {
        let mut child = std::process::Command::new("cksum")
            .stdin(std::process::Stdio::piped())
            .stdout(std::process::Stdio::piped())
            .spawn()
            .unwrap();
        std::io::Write::write_all(child.stdin.as_mut().unwrap(), text.as_bytes()).unwrap();
        let out = String::from_utf8(child.wait_with_output().unwrap().stdout).unwrap();
        let expected: u32 = out.split_whitespace().next().unwrap().parse().unwrap();
        assert_eq!(
            council_hooks::window::cksum(text.as_bytes()),
            expected,
            "{text:?}"
        );
    }
}

/// What a reader's directory holds after its first window call, state from before windows planted.
fn after_migration(sandbox: &Sandbox, by_program: bool) -> Vec<String> {
    let root = std::path::PathBuf::from(sandbox.var("AI_COUNCIL_STATE_ROOT"));
    let agent_dir = council_hooks::window::agent_dir(&root, "s-m", "").unwrap();
    for name in [
        "rulebook-p",
        "rulebook-p.claim",
        "knowledge-shown",
        "conventions-delivered",
        "other",
    ] {
        std::fs::write(agent_dir.join(name), "x").unwrap();
    }
    std::fs::create_dir_all(agent_dir.join("seen")).unwrap();
    let transcript = sandbox.path().join("m.jsonl");
    std::fs::write(&transcript, "{}\n").unwrap();
    let t = transcript.display().to_string();
    if by_program {
        council_hooks::window::window_dir(&root, "s-m", "", support::claude_code(&t)).unwrap();
    } else {
        sandbox.bash("hook_window_dir s-m '' \"$1\"", &[&t]);
    }
    let mut left: Vec<String> = walk(&agent_dir);
    left.sort();
    left
}

fn walk(dir: &std::path::Path) -> Vec<String> {
    let mut out = Vec::new();
    for entry in std::fs::read_dir(dir).unwrap().flatten() {
        let name = entry.file_name().to_string_lossy().into_owned();
        if name == "window-scan" {
            continue;
        }
        out.push(name.clone());
        if entry.path().is_dir() {
            out.extend(
                walk(&entry.path())
                    .into_iter()
                    .map(|inner| format!("{name}/{inner}")),
            );
        }
    }
    out
}

#[test]
fn state_from_before_windows_moves_into_the_first_one_as_common_sh_moves_it() {
    let bash = after_migration(&Sandbox::new(), false);
    let program = after_migration(&Sandbox::new(), true);
    assert_eq!(program, bash);
    assert!(
        bash.contains(&"window-0/rulebook-p".to_owned()),
        "control: {bash:?}"
    );
    assert!(
        bash.contains(&"rulebook-p.claim".to_owned()),
        "a claim stays: {bash:?}"
    );
}

/// What one call leaves for the gate, relative to the state root, when bash or the program says it.
fn left_for_the_gate(
    sandbox: &Sandbox,
    by_program: bool,
    (session, agent, call): (&str, &str, &str),
) -> Vec<(String, String)> {
    let root = std::path::PathBuf::from(sandbox.var("AI_COUNCIL_STATE_ROOT"));
    if by_program {
        let mut outcome = council_hooks::outcome::Outcome::begin(&root, session, agent, call);
        outcome.set("queued", "context-abc", "9001 characters");
        outcome.place("src/a.py");
    } else {
        let script = "f=$(hook_context_outcome_begin \"$1\" \"$2\" \"$3\"); \
                      hook_context_outcome queued context-abc '9001 characters'; \
                      hook_context_outcome_end \"$f\" \"$HOOK_CONTEXT_OUTCOME\" \"$HOOK_CONTEXT_OUTCOME_ITEM\" src/a.py \"$HOOK_CONTEXT_OUTCOME_DETAIL\"";
        sandbox.bash(script, &[session, agent, call]);
    }
    let mut files = Vec::new();
    for entry in walkdir_files(&root) {
        let text = std::fs::read_to_string(&entry).unwrap_or_default();
        files.push((
            entry.strip_prefix(&root).unwrap().display().to_string(),
            text,
        ));
    }
    files.retain(|(path, _)| path.contains("context-outcome"));
    files.sort();
    files
}

fn walkdir_files(dir: &std::path::Path) -> Vec<std::path::PathBuf> {
    let mut out = Vec::new();
    for entry in std::fs::read_dir(dir).into_iter().flatten().flatten() {
        if entry.path().is_dir() {
            out.extend(walkdir_files(&entry.path()));
        } else {
            out.push(entry.path());
        }
    }
    out
}

#[test]
fn a_call_s_outcome_is_left_where_and_as_common_sh_leaves_it() {
    let calls = [
        ("s-o", "", "toolu_01"),
        ("s-o", "a1b2c3", "toolu_02"),
        ("", "", "toolu_03"),
        ("s-o", "", "bad/id"),
        ("s-o", "", ""),
    ];
    for call in calls {
        let bash = left_for_the_gate(&Sandbox::new(), false, call);
        let program = left_for_the_gate(&Sandbox::new(), true, call);
        assert_eq!(program, bash, "{call:?}");
    }
    let known = left_for_the_gate(&Sandbox::new(), true, calls[0]);
    assert_eq!(
        known.len(),
        1,
        "control: one line, the mark taken away: {known:?}"
    );
    assert_eq!(
        known[0].1,
        "queued\u{1f}context-abc\u{1f}src/a.py\u{1f}9001 characters\n"
    );
}

#[test]
fn the_gate_s_own_reader_reads_what_the_program_left() {
    let sandbox = Sandbox::new();
    let root = std::path::PathBuf::from(sandbox.var("AI_COUNCIL_STATE_ROOT"));
    {
        let mut outcome = council_hooks::outcome::Outcome::begin(&root, "s-g", "", "toolu_9");
        outcome.set("inline", "", "");
    }
    let read = sandbox.bash(
        "hook_budget 5; hook_context_outcome_await s-g '' toolu_9",
        &[],
    );
    assert_eq!(stdout(&read), "inline\u{1f}\u{1f}\u{1f}\n");
}

/// The outcome directory after a call starts there, one outcome eleven minutes old and one fresh.
fn after_a_sweep(sandbox: &Sandbox, by_program: bool) -> Vec<String> {
    let root = std::path::PathBuf::from(sandbox.var("AI_COUNCIL_STATE_ROOT"));
    let dir = council_hooks::outcome::outcome_dir(&root, "s-sw", "").unwrap();
    std::fs::create_dir_all(&dir).unwrap();
    std::fs::write(dir.join("toolu_old"), "none\n").unwrap();
    std::fs::write(dir.join("toolu_fresh"), "none\n").unwrap();
    let aged = std::process::Command::new("touch")
        .args(["-d", "11 minutes ago"])
        .arg(dir.join("toolu_old"))
        .status()
        .unwrap();
    assert!(aged.success());
    if by_program {
        drop(council_hooks::outcome::Outcome::begin(
            &root,
            "s-sw",
            "",
            "toolu_new",
        ));
    } else {
        sandbox.bash("f=$(hook_context_outcome_begin s-sw '' toolu_new); hook_context_outcome_end \"$f\" none", &[]);
    }
    let mut left: Vec<String> = std::fs::read_dir(&dir)
        .unwrap()
        .flatten()
        .map(|e| e.file_name().to_string_lossy().into_owned())
        .collect();
    left.sort();
    left
}

#[test]
fn outcomes_nobody_read_are_swept_as_common_sh_sweeps_them() {
    let bash = after_a_sweep(&Sandbox::new(), false);
    assert_eq!(after_a_sweep(&Sandbox::new(), true), bash);
    assert_eq!(bash, ["toolu_fresh", "toolu_new"], "control");
}

/// One shape of "on its way" for `context-k`, planted under the reader's agent directory.
fn plant_on_its_way(dir: &std::path::Path, plant: &str) {
    let queue = dir.join("pending-delivery");
    std::fs::create_dir_all(&queue).unwrap();
    let put = |path: std::path::PathBuf| {
        std::fs::create_dir_all(path.parent().unwrap()).unwrap();
        std::fs::write(path, "x").unwrap();
    };
    match plant {
        "queued" => put(queue.join("context-k")),
        "claimed" => put(queue.join(".claimed-1/context-k")),
        "stale-claim" => {
            put(queue.join(".claimed-2/context-k"));
            let aged = std::process::Command::new("touch")
                .args(["-d", "2 minutes ago"])
                .arg(queue.join(".claimed-2"))
                .status()
                .unwrap();
            assert!(aged.success());
        }
        "owed" => put(dir.join("owed-delivery/toolu_1/items/context-k")),
        _ => {}
    }
}

/// Plant one shape and ask one side about three items.
fn on_its_way_after(plant: &str, by_program: bool) -> Vec<bool> {
    let sandbox = Sandbox::new();
    let root = std::path::PathBuf::from(sandbox.var("AI_COUNCIL_STATE_ROOT"));
    plant_on_its_way(
        &council_hooks::window::agent_dir(&root, "s-q", "a1").unwrap(),
        plant,
    );
    let ask = |item: &&str| {
        if by_program {
            council_hooks::queue::on_its_way(&root, "s-q", "a1", item)
        } else {
            let said = sandbox.bash("hook_delivery_on_its_way s-q a1 \"$1\"; echo $?", &[item]);
            stdout(&said).trim() == "0"
        }
    };
    ["context-k", "context-other", ""].iter().map(ask).collect()
}

#[test]
fn an_item_is_on_its_way_where_common_sh_says_it_is() {
    for plant in ["nothing", "queued", "claimed", "stale-claim", "owed"] {
        let bash = on_its_way_after(plant, false);
        assert_eq!(on_its_way_after(plant, true), bash, "{plant}");
        let expected = matches!(plant, "queued" | "claimed" | "owed");
        assert_eq!(bash, [expected, false, false], "control: {plant}");
    }
}

#[test]
fn seen_key_is_the_one_context_sh_computes() {
    let sandbox = Sandbox::new();
    for (project, path) in [("a1000000", "src/a.py"), ("", "my file.md"), ("p", "")] {
        let bash = stdout(&sandbox.bash("hook_digest \"$1:$2\" 32", &[project, path]));
        assert_eq!(
            council_hooks::seen::key(project, path),
            bash,
            "{project:?} {path:?}"
        );
    }
    assert_eq!(
        council_hooks::seen::key("p", "a").len(),
        32,
        "control: 32 hex digits"
    );
}

fn age(file: &std::path::Path, ago: &str) {
    let aged = std::process::Command::new("touch")
        .args(["-d", ago])
        .arg(file)
        .status()
        .unwrap();
    assert!(aged.success());
}

#[test]
fn seen_inside_the_minute_is_recent_and_before_is_not() {
    let window = tempfile::tempdir().unwrap();
    let key = council_hooks::seen::key("p", "src/a.py");
    assert!(
        !council_hooks::seen::recently(window.path(), &key),
        "never shown"
    );
    council_hooks::seen::mark(window.path(), &key);
    assert!(
        council_hooks::seen::recently(window.path(), &key),
        "just shown"
    );
    let file = window.path().join("seen").join(&key);
    age(&file, "61 seconds ago");
    assert!(
        !council_hooks::seen::recently(window.path(), &key),
        "shown a minute ago"
    );
    let found = std::process::Command::new("find")
        .arg(&file)
        .args(["-mmin", "-1"])
        .output()
        .unwrap();
    assert!(
        found.stdout.is_empty(),
        "control: find agrees it is not recent"
    );
}

#[test]
fn a_subagent_is_named_as_hook_extract_agent_id_names_it() {
    let sandbox = Sandbox::new();
    let recorded = std::fs::read_to_string(
        std::path::Path::new(env!("CARGO_MANIFEST_DIR"))
            .join("tests/payloads/claude-code/before-read.json"),
    )
    .unwrap();
    let mut with_agent: Value = serde_json::from_str(&recorded).unwrap();
    with_agent["agent_id"] = Value::from("a1b2c3d4e5f6a7b8c");
    let mut numbered = with_agent.clone();
    numbered["agent_id"] = Value::from(17);
    for payload in [recorded, with_agent.to_string(), numbered.to_string()] {
        let bash = stdout(&sandbox.bash("hook_extract_agent_id \"$1\"", &[&payload]));
        let (_, dialect) = adapters::for_agent("claude-code").unwrap();
        let Inbound::Event(event) = dialect.read(&payload) else {
            panic!("not an event")
        };
        assert_eq!(event.reader.agent_id, bash.trim_end(), "{payload:.80}");
    }
}

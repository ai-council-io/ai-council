//! `council-hooks session-marker` — at session start, the client's current session id is written
//! where Council's stdio MCP bridge (`council-hooks mcp-bridge`) reads it: `<marker dir>/<client
//! pid>`, the id on the first line and the client process's start signature on the second. Both
//! sides take the signature from `process::start_signature`; here it is checked against the kernel's
//! own number, read by the test (`known_signature`), so a derivation that drifted on both sides at
//! once would still be caught. The client is the nearest ancestor whose
//! name is the agent's client name. Markers of clients that are gone are collected.
//!
//! Unix only: the walk reads the process table (HK-4.1 for Windows).
#![cfg(unix)]

mod support;

use std::fs;
use std::io::Write;
use std::path::PathBuf;
use std::process::{Command, Stdio};
use std::time::{Duration, Instant};

use support::Sandbox;

const PROGRAM: &str = env!("CARGO_BIN_EXE_council-hooks");

/// The signature a live `pid` must carry: on Linux the kernel's clock ticks since boot (field 22 of
/// `/proc/<pid>/stat`, counted after the LAST `)`), read here without the program; elsewhere the
/// program's own `process::start_signature`, which is what the bridge compares with.
fn known_signature(pid: &str) -> String {
    if let Ok(stat) = fs::read_to_string(format!("/proc/{pid}/stat")) {
        let after = &stat[stat.rfind(')').unwrap() + 1..];
        // Fields from 3 on; field 22 is the 20th of them.
        return format!("boot:{}", after.split_whitespace().nth(19).unwrap());
    }
    council_hooks::process::start_signature(pid.parse().unwrap()).expect("a live pid")
}

/// A sandbox whose marker directory is its own.
fn sandbox() -> Sandbox {
    let mut sandbox = Sandbox::new();
    let dir = sandbox.path().join("markers");
    sandbox.set("AI_COUNCIL_SESSION_MARKER_DIR", &dir.display().to_string());
    sandbox
}

fn marker_dir(sandbox: &Sandbox) -> PathBuf {
    PathBuf::from(sandbox.var("AI_COUNCIL_SESSION_MARKER_DIR"))
}

/// A stand-in client named `claude` — a link to bash, so the process table names it `claude` and no
/// freshly written executable is run (another test thread's fork may still hold it open). It runs the
/// hook as its child, records its own pid, and stays alive until its stdin closes, so the test reads
/// the signature of a live client.
fn client(sandbox: &Sandbox, payload: &str) -> (String, String) {
    let bin = sandbox.path().join("bin");
    fs::create_dir_all(&bin).unwrap();
    let claude = bin.join("claude");
    if !claude.exists() {
        std::os::unix::fs::symlink("/bin/bash", &claude).unwrap();
    }
    run_client(sandbox, &claude, "", "claude-code", payload)
}

/// A stand-in Copilot CLI as measured on 1.0.118: its executable file is named `file` (Copilot's own
/// binary is `copilot`), while the process table names it `MainThread` — its runtime renames the main
/// thread. A copy of bash, not a link, so the kernel names the executable by the copy's file name.
#[cfg(target_os = "linux")]
fn copilot_client(sandbox: &Sandbox, file: &str, payload: &str) -> (String, String) {
    let bin = sandbox.path().join("bin");
    fs::create_dir_all(&bin).unwrap();
    let copilot = bin.join(file);
    if !copilot.exists() {
        support::copy_executable(std::path::Path::new("/bin/bash"), &copilot);
    }
    let renamed = "printf MainThread > /proc/$$/comm\n";
    run_client(sandbox, &copilot, renamed, "copilot-cli", payload)
}

/// Runs `shell` (a bash under another name) on a script that first runs `before`, then the hook as
/// `agent` on `payload`, records its own pid, and stays alive until its stdin closes, so the test
/// reads the signature of a live client.
fn run_client(
    sandbox: &Sandbox,
    shell: &std::path::Path,
    before: &str,
    agent: &str,
    payload: &str,
) -> (String, String) {
    let script = sandbox.path().join("client.sh");
    run_client_script(sandbox, (shell, &script), before, (agent, false), payload)
}

/// `run_client` with `shell` running the client's script at `script`, so the process's command line
/// names it; the
/// hook runs as `agent`, through `sh -c` when the second member says so (CodeBuddy, Droid, Junie and
/// Kimi start their hooks that way, and the shell's command line names the agent too).
fn run_client_script(
    sandbox: &Sandbox,
    (shell, script): (&std::path::Path, &std::path::Path),
    before: &str,
    (agent, via_sh): (&str, bool),
    payload: &str,
) -> (String, String) {
    if let Some(dir) = script.parent() {
        fs::create_dir_all(dir).unwrap();
    }
    let facts = sandbox.path().join("client-facts");
    let _ = fs::remove_file(&facts);
    let hook = format!("{PROGRAM:?} --agent {agent} session-marker");
    let hook = if via_sh {
        format!("/bin/sh -c '{hook}; exit $?'")
    } else {
        hook
    };
    let text = format!(
        "{before}printf '%s' '{payload}' | {hook}\n\
         echo $$ > {facts:?}.partial && mv {facts:?}.partial {facts:?}\n\
         read -r _\n"
    );
    fs::write(script, text).unwrap();
    let mut child = support::spawn_settled(
        Command::new(shell)
            .arg(script)
            .env_clear()
            .envs(sandbox.vars().iter().map(|(k, v)| (k, v)))
            .stdin(Stdio::piped()),
    );
    let pid = pid_written_to(&facts);
    let signature = known_signature(&pid);
    child.stdin.take().unwrap().write_all(b"\n").unwrap();
    assert!(child.wait().unwrap().success());
    (pid, signature)
}

/// The pid the stand-in client writes once the hook has run — waited for, since it runs on.
fn pid_written_to(facts: &std::path::Path) -> String {
    let deadline = Instant::now() + Duration::from_secs(30);
    loop {
        if let Ok(pid) = fs::read_to_string(facts) {
            return pid.trim().to_owned();
        }
        assert!(
            Instant::now() < deadline,
            "the stand-in client never ran the hook"
        );
        std::thread::sleep(Duration::from_millis(20));
    }
}

fn start(session: &str) -> String {
    format!(r#"{{"session_id":"{session}","hook_event_name":"SessionStart","source":"startup"}}"#)
}

#[test]
fn the_marker_names_the_nearest_client_as_the_bridge_reads_it() {
    let sandbox = sandbox();
    let (pid, signature) = client(&sandbox, &start("s-payload"));
    let marker = fs::read_to_string(marker_dir(&sandbox).join(&pid)).unwrap();
    assert_eq!(marker, format!("s-payload\n{signature}\n"));
    assert!(
        signature.starts_with("boot:") || signature.starts_with("wall:"),
        "{signature}"
    );
}

#[test]
fn the_client_s_session_variable_wins_over_the_payload() {
    let mut sandbox = sandbox();
    sandbox.set("CLAUDE_CODE_SESSION_ID", "s-from-env");
    let (pid, _) = client(&sandbox, &start("s-payload"));
    let marker = fs::read_to_string(marker_dir(&sandbox).join(&pid)).unwrap();
    assert!(marker.starts_with("s-from-env\n"), "{marker}");
}

#[test]
fn a_declared_pid_that_is_not_the_nearest_client_loses() {
    let mut sandbox = sandbox();
    // In a nested launch the declared pid is the OUTER client's: an ancestor, but beyond the nearest
    // `claude`. This test process stands for it — the stand-in client's parent.
    let outer = std::process::id().to_string();
    sandbox.set("CLAUDE_PID", &outer);
    let (pid, _) = client(&sandbox, &start("s-nested"));
    assert!(marker_dir(&sandbox).join(&pid).is_file());
    assert!(!marker_dir(&sandbox).join(&outer).exists());
}

fn dead_pid() -> String {
    let mut child = Command::new("true").spawn().unwrap();
    let pid = child.id().to_string();
    child.wait().unwrap();
    pid
}

fn markers(sandbox: &Sandbox) -> PathBuf {
    let dir = marker_dir(sandbox);
    fs::create_dir_all(&dir).unwrap();
    dir
}

#[test]
fn markers_of_clients_that_are_gone_are_collected() {
    let sandbox = sandbox();
    let dir = markers(&sandbox);
    let dead = dead_pid();
    fs::write(dir.join(&dead), "s-dead\nboot:1\n").unwrap();
    fs::write(dir.join(format!("{dead}.77")), "half\n").unwrap();
    fs::write(dir.join("notes.txt"), "someone else's\n").unwrap();
    // A live pid under a signature of the same source that disagrees: a recycled pid.
    let recycled = std::process::id().to_string();
    let kind = &known_signature(&recycled)[..5];
    fs::write(dir.join(&recycled), format!("s-old\n{kind}0\n")).unwrap();
    client(&sandbox, &start("s-new"));
    assert!(!dir.join(&dead).exists(), "a dead client's marker goes");
    assert!(
        !dir.join(format!("{dead}.77")).exists(),
        "an abandoned write of a dead client goes"
    );
    assert!(
        dir.join("notes.txt").is_file(),
        "a file that is not a marker stays"
    );
    assert!(
        !dir.join(&recycled).exists(),
        "a recycled pid's marker goes"
    );
}

#[test]
fn markers_of_live_clients_are_kept() {
    let sandbox = sandbox();
    let dir = markers(&sandbox);
    let live = std::process::id().to_string();
    let signature = known_signature(&live);
    fs::write(dir.join(&live), format!("s-live\n{signature}\n")).unwrap();
    let mut sleeper = Command::new("sleep").arg("30").spawn().unwrap();
    let other_source = sleeper.id().to_string();
    let other = if signature.starts_with("boot:") {
        "wall:Mon Jan 1 00:00:00 2001"
    } else {
        "boot:1"
    };
    fs::write(dir.join(&other_source), format!("s-other\n{other}\n")).unwrap();
    client(&sandbox, &start("s-again"));
    let kept_other = dir.join(&other_source).is_file();
    sleeper.kill().unwrap();
    sleeper.wait().unwrap();
    assert!(
        dir.join(&live).is_file(),
        "control: a live client's marker stays"
    );
    assert!(kept_other, "a signature of another source is no evidence");
}

/// Copilot CLI starts its hooks and Council's MCP bridge as its own children and hands its hooks no
/// variable naming its pid or its session (measured on 1.0.118, HK-7.37): the hook knows the client
/// by its executable's name and takes the session from the payload, where the bridge reads it.
#[cfg(target_os = "linux")]
#[test]
fn copilot_is_known_by_its_executable_where_the_process_table_names_its_main_thread() {
    let sandbox = sandbox();
    let (pid, signature) = copilot_client(&sandbox, "copilot", &start("s-copilot"));
    let comm = fs::read_to_string(format!("/proc/{pid}/comm"));
    let marker = fs::read_to_string(marker_dir(&sandbox).join(&pid));
    assert_eq!(
        marker.ok().as_deref(),
        Some(format!("s-copilot\n{signature}\n").as_str()),
        "no marker under the stand-in Copilot's pid (process name then: {comm:?})"
    );
}

/// Control: the same stand-in under an executable that is not Copilot's is no client of Copilot's,
/// and no marker is written for it.
#[cfg(target_os = "linux")]
#[test]
fn a_process_that_is_not_copilot_gets_no_copilot_marker() {
    let sandbox = sandbox();
    let (pid, _) = copilot_client(&sandbox, "node", &start("s-not-copilot"));
    let dir = marker_dir(&sandbox);
    assert!(!dir.join(&pid).exists());
    let written: Vec<_> = fs::read_dir(&dir)
        .map(|entries| entries.flatten().map(|e| e.file_name()).collect())
        .unwrap_or_default();
    assert!(written.is_empty(), "{written:?}");
}

/// A stand-in Codex as measured on 0.169.0: the native binary named `codex` in the process table
/// starts its hooks and its MCP servers as its own children, with no shell between them and no
/// variable naming its pid or its session (HK-7.43). A link to bash, so the process table names it
/// by the link.
fn codex_client(sandbox: &Sandbox, name: &str, payload: &str) -> (String, String) {
    let bin = sandbox.path().join("bin");
    fs::create_dir_all(&bin).unwrap();
    let codex = bin.join(name);
    if !codex.exists() {
        std::os::unix::fs::symlink("/bin/bash", &codex).unwrap();
    }
    run_client(sandbox, &codex, "", "codex", payload)
}

/// Codex hands its hooks no pid and no session variable: the marker goes under the nearest process
/// named `codex`, with the session of the payload, where the bridge Codex starts reads it.
#[test]
fn codex_s_session_is_marked_under_the_codex_process() {
    let sandbox = sandbox();
    let (pid, signature) = codex_client(&sandbox, "codex", &start("s-codex"));
    let marker = fs::read_to_string(marker_dir(&sandbox).join(&pid));
    assert_eq!(
        marker.ok().as_deref(),
        Some(format!("s-codex\n{signature}\n").as_str())
    );
}

/// Control: Codex's hook under a process that is not Codex's (its npm wrapper is `node`) writes no
/// marker.
#[test]
fn a_process_that_is_not_codex_gets_no_codex_marker() {
    let sandbox = sandbox();
    let (pid, _) = codex_client(&sandbox, "node", &start("s-not-codex"));
    let dir = marker_dir(&sandbox);
    assert!(!dir.join(&pid).exists());
}

/// A stand-in agent known by its process's name, as measured (HK-7.43): Factory Droid's process is
/// `droid`, Junie's `junie`, Kimi Code's `kimi-code` (its Node runtime sets the title), Grok's `grok`,
/// Goose's `goose`, Antigravity's `agy` (its installer's copy) or `antigravity` (its archive's name),
/// Crush's `crush`. All but Crush run their hooks through `sh -c` (`via_sh`); Crush's own interpreter
/// starts the program as its direct child. A link to bash, so the process table names it by the link.
fn named_client(
    sandbox: &Sandbox,
    (name, via_sh): (&str, bool),
    agent: &str,
    payload: &str,
) -> (String, String) {
    let bin = sandbox.path().join("bin");
    fs::create_dir_all(&bin).unwrap();
    let client = bin.join(name);
    if !client.exists() {
        std::os::unix::fs::symlink("/bin/bash", &client).unwrap();
    }
    let script = sandbox.path().join("client.sh");
    run_client_script(sandbox, (&client, &script), "", (agent, via_sh), payload)
}

/// A stand-in agent that is a script Node runs, as measured (HK-7.43): a copy of bash under the name
/// `node` running a script at `script` (under the sandbox), so its command line reads `node
/// <script>` and its executable is `node`; `comm`, where given, is the name its runtime gives the
/// main thread in the process table (CodeBuddy's is `MainThread`). CodeBuddy's and Gemini CLI's hooks
/// run through a shell, whose command line names the agent as well — the shell is not the client.
#[cfg(target_os = "linux")]
fn script_client(
    sandbox: &Sandbox,
    script: &str,
    comm: Option<&str>,
    agent: &str,
    payload: &str,
) -> (String, String) {
    let bin = sandbox.path().join("bin");
    fs::create_dir_all(&bin).unwrap();
    let node = bin.join("node");
    if !node.exists() {
        support::copy_executable(std::path::Path::new("/bin/bash"), &node);
    }
    let renamed = comm
        .map(|name| format!("printf {name} > /proc/$$/comm\n"))
        .unwrap_or_default();
    let script = sandbox.path().join(script);
    let via_sh = matches!(agent, "codebuddy" | "gemini-cli" | "kiro");
    run_client_script(
        sandbox,
        (&node, &script),
        &renamed,
        (agent, via_sh),
        payload,
    )
}

fn marked(sandbox: &Sandbox, pid: &str) -> Option<String> {
    fs::read_to_string(marker_dir(sandbox).join(pid)).ok()
}

/// Factory Droid, Junie and Kimi Code start their hooks (through `sh -c`) and Council's bridge under
/// one process of theirs, named for the agent, and hand the hooks no pid or session variable: the
/// marker goes under that process with the payload's session.
#[test]
fn droid_junie_and_kimi_are_marked_under_their_named_process() {
    for (name, agent) in [
        ("droid", "factory-droid"),
        ("junie", "junie"),
        ("kimi-code", "kimi-code"),
    ] {
        let sandbox = sandbox();
        let session = format!("s-{agent}");
        let (pid, signature) = named_client(&sandbox, (name, true), agent, &start(&session));
        assert_eq!(
            marked(&sandbox, &pid).as_deref(),
            Some(format!("{session}\n{signature}\n").as_str()),
            "{agent} under a process named {name}"
        );
    }
}

/// Qwen Code runs as `node …/qwen-code/lib/cli-entry.js` (its own bundled Node, the hook its direct
/// child): neither the process's name nor its executable names it, the path of the script does.
#[cfg(target_os = "linux")]
#[test]
fn qwen_is_known_by_the_path_of_the_script_node_runs() {
    let sandbox = sandbox();
    let script = "lib/qwen-code/lib/cli-entry.js";
    let (pid, signature) = script_client(&sandbox, script, None, "qwen-code", &start("s-qwen"));
    assert_eq!(
        marked(&sandbox, &pid).as_deref(),
        Some(format!("s-qwen\n{signature}\n").as_str())
    );
}

/// CodeBuddy runs as `node …/codebuddy-code/bin/codebuddy`, and its runtime names the main thread
/// `MainThread` in the process table.
#[cfg(target_os = "linux")]
#[test]
fn codebuddy_is_known_by_its_script_where_the_process_table_names_its_main_thread() {
    let sandbox = sandbox();
    let script = "node_modules/@tencent-ai/codebuddy-code/bin/codebuddy";
    let (pid, signature) = script_client(
        &sandbox,
        script,
        Some("MainThread"),
        "codebuddy",
        &start("s-codebuddy"),
    );
    assert_eq!(
        marked(&sandbox, &pid).as_deref(),
        Some(format!("s-codebuddy\n{signature}\n").as_str())
    );
}

/// Control: Node running a script of something else is no CodeBuddy, and no marker is written.
#[cfg(target_os = "linux")]
#[test]
fn node_running_another_script_is_not_codebuddy() {
    let sandbox = sandbox();
    let script = "node_modules/some-tool/bin/tool";
    let (pid, _) = script_client(
        &sandbox,
        script,
        Some("MainThread"),
        "codebuddy",
        &start("s-other"),
    );
    assert!(marked(&sandbox, &pid).is_none());
}

/// Control: an agent that is not a script (Codex's native binary) is not taken from a script's path —
/// Node running a script named `codex` (Codex's npm wrapper is exactly that) is not Codex's process,
/// whose child the bridge is.
#[cfg(target_os = "linux")]
#[test]
fn a_script_named_for_an_agent_that_is_no_script_is_not_its_client() {
    let sandbox = sandbox();
    let script = "node_modules/@openai/codex/bin/codex";
    let (pid, _) = script_client(&sandbox, script, None, "codex", &start("s-wrapper"));
    assert!(marked(&sandbox, &pid).is_none());
}

/// Grok, Goose and Antigravity start their hooks through `sh -c` and Council's bridge directly under one
/// process named for the agent, and Crush starts both as its direct children (measured 2026-12-07,
/// HK-7.43): the marker goes under that process with the payload's session. Antigravity is known by
/// either name it runs under — `agy`, the copy its official installer writes, and `antigravity`, the
/// file in its archive.
#[test]
fn grok_goose_antigravity_and_crush_are_marked_under_their_named_process() {
    for (name, via_sh, agent, payload) in [
        ("grok", true, "grok-build", GROK_START),
        ("agy", true, "antigravity", AGY_START),
        ("antigravity", true, "antigravity", AGY_START),
        ("crush", false, "crush", CRUSH_START),
    ] {
        let sandbox = sandbox();
        let (pid, signature) = named_client(&sandbox, (name, via_sh), agent, payload);
        assert_eq!(
            marked(&sandbox, &pid).as_deref(),
            Some(format!("s-{agent}\n{signature}\n").as_str()),
            "{agent} under a process named {name}"
        );
    }
}

const GROK_START: &str = r#"{"hookEventName":"session_start","sessionId":"s-grok-build","cwd":"/work","hook_event_name":"SessionStart","session_id":"s-grok-build"}"#;
const AGY_START: &str = r#"{"conversationId":"s-antigravity","hookEventName":"SessionStart","cwd":"/work","workspacePaths":["/work"]}"#;
const CRUSH_START: &str = r#"{"event":"SessionStart","hook_event_name":"SessionStart","session_id":"s-crush","cwd":"/work","source":"startup"}"#;

/// Goose numbers its sessions by day in the person's own database, so its hooks key the id with the
/// install's mark (`Dialect::local_sessions`): the marker carries the keyed id the hooks report, the one
/// the server's session rows hold.
#[test]
fn goose_is_marked_under_its_process_with_the_session_its_hooks_report() {
    let sandbox = sandbox();
    let root = std::path::Path::new(&sandbox.var("HOME")).join(".claude/hooks");
    fs::create_dir_all(&root).unwrap();
    fs::write(
        root.join(".ai-council-machine-id"),
        "0123abcd-4567-89ab-cdef-0123456789ab\n",
    )
    .unwrap();
    let payload = r#"{"event":"SessionStart","session_id":"20261202_1","matcher_context":null,"working_dir":"/work"}"#;
    let (pid, signature) = named_client(&sandbox, ("goose", true), "goose", payload);
    assert_eq!(
        marked(&sandbox, &pid).as_deref(),
        Some(format!("goose-0123abcd4567-20261202_1\n{signature}\n").as_str())
    );
}

const GEMINI_START: &str = r#"{"session_id":"s-gemini","cwd":"/work","hook_event_name":"SessionStart","source":"startup"}"#;

/// Gemini CLI runs as `node …/.bin/gemini` (it relaunches itself as a child of that same command line
/// with more memory, and both its hooks — through `bash -c` — and Council's bridge are children of the
/// relaunched process, measured on 0.70.0): neither the process's name nor its executable names it, the
/// path of the script does.
#[cfg(target_os = "linux")]
#[test]
fn gemini_is_known_by_the_path_of_the_script_node_runs() {
    let sandbox = sandbox();
    let script = "node_modules/.bin/gemini";
    let (pid, signature) = script_client(&sandbox, script, None, "gemini-cli", GEMINI_START);
    assert_eq!(
        marked(&sandbox, &pid).as_deref(),
        Some(format!("s-gemini\n{signature}\n").as_str())
    );
}

/// Control: Node running a script of something else is no Gemini CLI, and no marker is written.
#[cfg(target_os = "linux")]
#[test]
fn node_running_another_script_is_not_gemini() {
    let sandbox = sandbox();
    let script = "node_modules/.bin/tool";
    let (pid, _) = script_client(&sandbox, script, None, "gemini-cli", GEMINI_START);
    assert!(marked(&sandbox, &pid).is_none());
}

const PI_START: &str = r#"{"hook_event_name":"session_start","session_id":"s-pi","cwd":"/work","event":{"type":"session_start","reason":"startup"}}"#;
const OMP_START: &str = r#"{"hook_event_name":"session_start","session_id":"s-oh-my-pi","cwd":"/work","event":{"type":"session_start"}}"#;
const OPENCODE_PROMPT: &str = r#"{"hook_event_name":"session.prompt","session_id":"s-opencode","cwd":"/work","event":{"sessionID":"s-opencode","messageID":"msg_1","prompt":{"text":"go","files":[]},"delivery":"steer"}}"#;
const KILO_CREATED: &str = r#"{"hook_event_name":"session.created","session_id":"s-kilo-code","cwd":"/work","event":{"type":"session.created","sessionID":"s-kilo-code","directory":"/work"}}"#;
const OPENCLAW_PROMPT: &str = r#"{"hook_event_name":"before_prompt_build","session_id":"s-openclaw","cwd":"/work","event":{"prompt":"go","messages":[]}}"#;
const DSH_CREATED: &str = r#"{"hook_event_name":"agent/created","session_id":"s-deepseek-harness","cwd":"/work","event":{"source":"startup"}}"#;

/// pi, oh-my-pi, opencode and Kilo Code run Council's plugin in their own process, named for the
/// agent, which starts the hook program directly (opencode's is its `opencode serve` child); the
/// session is the payload's, on the event that carries one first — opencode has no session start, so
/// its marker is written on each prompt (measured on pi 1.6.0, oh-my-pi 19.1.0, opencode 2.3.2 and Kilo
/// Code 7.8.40, HK-7.43).
#[test]
fn the_plugin_agents_are_marked_under_their_named_process() {
    for (name, agent, payload) in [
        ("pi", "pi", PI_START),
        ("omp", "oh-my-pi", OMP_START),
        ("opencode", "opencode", OPENCODE_PROMPT),
        ("kilo", "kilo-code", KILO_CREATED),
    ] {
        let sandbox = sandbox();
        let (pid, signature) = named_client(&sandbox, (name, false), agent, payload);
        assert_eq!(
            marked(&sandbox, &pid).as_deref(),
            Some(format!("s-{agent}\n{signature}\n").as_str()),
            "{agent} under a process named {name}"
        );
    }
}

/// OpenClaw's process titles itself `openclaw` while its executable is `node` (measured on 2026.12.1,
/// HK-7.43): the title is what names it, before a prompt is built — OpenClaw has no session start.
#[cfg(target_os = "linux")]
#[test]
fn openclaw_is_known_by_the_title_its_process_gives_itself() {
    let sandbox = sandbox();
    let (pid, signature) = script_client(
        &sandbox,
        "host/entry.js",
        Some("openclaw"),
        "openclaw",
        OPENCLAW_PROMPT,
    );
    assert_eq!(
        marked(&sandbox, &pid).as_deref(),
        Some(format!("s-openclaw\n{signature}\n").as_str())
    );
}

/// Control: a Node process titled otherwise, running a script that does not name OpenClaw either, is
/// no OpenClaw.
#[cfg(target_os = "linux")]
#[test]
fn node_titled_otherwise_is_not_openclaw() {
    let sandbox = sandbox();
    let (pid, _) = script_client(&sandbox, "host/entry.js", None, "openclaw", OPENCLAW_PROMPT);
    assert!(marked(&sandbox, &pid).is_none());
}

/// DeepSeek Harness from npm is the script `…/.bin/dsh` Node runs, its main thread named `MainThread`
/// in the process table (measured on 0.2.2-rc.5 headless, HK-7.43): the script names it.
#[cfg(target_os = "linux")]
#[test]
fn deepseek_harness_is_known_by_the_path_of_the_script_node_runs() {
    let sandbox = sandbox();
    let script = "node_modules/.bin/dsh";
    let (pid, signature) = script_client(
        &sandbox,
        script,
        Some("MainThread"),
        "deepseek-harness",
        DSH_CREATED,
    );
    assert_eq!(
        marked(&sandbox, &pid).as_deref(),
        Some(format!("s-deepseek-harness\n{signature}\n").as_str())
    );
}

/// Cursor CLI's launcher runs `exec -a "$0" node … <its versions folder>/index.js`; the process table
/// names the process `MainThread` and its executable cannot be read (measured on 2026.12.02, HK-7.43), so
/// the path of the script its official installer lays out — `~/.local/share/cursor-agent/versions/<v>/` —
/// is what names it. Where Cursor starts its hooks is from its documentation (HK-D14): it runs none
/// before a sign-in.
#[cfg(target_os = "linux")]
#[test]
fn cursor_is_known_by_the_path_of_the_script_its_launcher_runs() {
    let sandbox = sandbox();
    let script = ".local/share/cursor-agent/versions/2026.12.02-8b70b6c/index.js";
    let start = include_str!("payloads/cursor/session-start.json");
    let (pid, signature) = script_client(&sandbox, script, Some("MainThread"), "cursor", start);
    assert_eq!(
        marked(&sandbox, &pid).as_deref(),
        Some(format!("c-1f0d7e3a\n{signature}\n").as_str())
    );
}

/// Control: a `MainThread` Node running an `index.js` that is not Cursor's is no Cursor.
#[cfg(target_os = "linux")]
#[test]
fn node_running_another_index_is_not_cursor() {
    let sandbox = sandbox();
    let script = ".local/share/some-tool/versions/1.0/index.js";
    let start = include_str!("payloads/cursor/session-start.json");
    let (pid, _) = script_client(&sandbox, script, Some("MainThread"), "cursor", start);
    assert!(marked(&sandbox, &pid).is_none());
}

/// Devin CLI starts its SessionStart hooks and Council's bridge as direct children of one `devin`
/// process — measured live on 3000.16.11 through `devin acp`, which runs them on a new session with no
/// sign-in; the payload is the one recorded there.
#[test]
fn devin_is_marked_under_its_process_with_the_recorded_session() {
    let sandbox = sandbox();
    let start = include_str!("payloads/devin/session-start.json");
    let (pid, signature) = named_client(&sandbox, ("devin", false), "devin", start);
    assert_eq!(
        marked(&sandbox, &pid).as_deref(),
        Some(format!("mildly-reindeer\n{signature}\n").as_str())
    );
}

/// Kiro CLI's V3 engine — the script `…/@kiro/agent/dist/server/acp-server.js` a runtime the CLI
/// unpacks runs — starts its hooks through a shell (`shell: true`) and its stdio MCP servers directly
/// (read in its code, 3.8.1; HK-D22): the script names it.
#[cfg(target_os = "linux")]
#[test]
fn kiro_is_known_by_the_path_of_its_engine_s_script() {
    let sandbox = sandbox();
    let script = "kas/node_modules/@kiro/agent/dist/server/acp-server.js";
    let start = include_str!("payloads/kiro/session-start.json");
    let (pid, signature) = script_client(&sandbox, script, None, "kiro", start);
    assert_eq!(
        marked(&sandbox, &pid).as_deref(),
        Some(format!("3f8c2a91-6d4e-4b7a-9e15-0c2d7f4a8b63\n{signature}\n").as_str())
    );
}

/// A stand-in Amp as measured (0.0.1796227245, HK-7.43): the main `amp` process starts Council's MCP
/// bridge, and runs its plugins — Council's hooks among them — in a helper process of its own program
/// (`amp run …/plugin-runtime.ts`). Both are copies of bash named `amp`; the main one starts the helper as
/// its child, the helper runs the hook. Returns the main process's pid and signature, and the helper's.
#[cfg(target_os = "linux")]
fn amp_client(sandbox: &Sandbox, payload: &str) -> ((String, String), String) {
    let bin = sandbox.path().join("bin");
    fs::create_dir_all(&bin).unwrap();
    let amp = bin.join("amp");
    if !amp.exists() {
        support::copy_executable(std::path::Path::new("/bin/bash"), &amp);
    }
    let helper_facts = sandbox.path().join("helper-facts");
    let helper = sandbox.path().join("plugin-runtime.sh");
    fs::write(
        &helper,
        format!(
            "printf '%s' '{payload}' | {PROGRAM:?} --agent amp session-marker\n\
             echo $$ > {helper_facts:?}\n"
        ),
    )
    .unwrap();
    let main = sandbox.path().join("amp-main.sh");
    // The main process also runs the hook on an empty payload (`run_client_script`'s own), which
    // writes nothing: there is no session in it.
    let (pid, signature) = run_client_script(
        sandbox,
        (&amp, &main),
        &format!("{amp:?} {helper:?}\n"),
        ("amp", false),
        "",
    );
    let helper = fs::read_to_string(&helper_facts).unwrap().trim().to_owned();
    ((pid, signature), helper)
}

/// Amp's hooks run in its plugin helper, a child of the process that starts the bridge: the session is
/// published under the main `amp`, where the bridge reads it, and not under the helper.
#[cfg(target_os = "linux")]
#[test]
fn amp_is_marked_under_its_main_process_not_the_plugin_helper() {
    let sandbox = sandbox();
    let start = include_str!("payloads/amp/session-start.json");
    let ((main, signature), helper) = amp_client(&sandbox, start);
    assert_ne!(main, helper);
    assert_eq!(
        marked(&sandbox, &main).as_deref(),
        Some(format!("T-0f3a2b1c-4d5e-6f70-8192-a3b4c5d6e7f8\n{signature}\n").as_str())
    );
    assert!(marked(&sandbox, &helper).is_none());
}

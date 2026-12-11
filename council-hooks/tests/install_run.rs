//! `council-hooks install --link|--archive …` and `install --uninstall`: the whole install the bash
//! installer used to run (HK-D16, HK-4.1 step 1c). The machine is the sandbox's: HOME holds only the
//! agents a test plants, and PATH is an empty directory, so no agent on this machine's PATH is found.
//! The source is a checkout whose `scripts/hooks/<package>` is a link to this tree's package, so the
//! links an install from a checkout makes land in the sandbox, not in this repository.

mod support;

use std::fs;
use std::path::{Path, PathBuf};
use std::process::Output;

use serde_json::Value;

use support::{stdout, Sandbox};

const PACKAGE: &str = "ai-council-conventions";

struct Machine {
    sandbox: Sandbox,
    scripts: PathBuf,
}

impl Machine {
    /// A machine holding the agents' directories `dirs` under HOME.
    fn with(dirs: &[&str]) -> Self {
        let mut sandbox = Sandbox::new();
        let empty = sandbox.path().join("empty-path");
        fs::create_dir_all(&empty).unwrap();
        sandbox.set("PATH", &empty.display().to_string());
        let scripts = sandbox.path().join("checkout/scripts");
        fs::create_dir_all(scripts.join("hooks")).unwrap();
        let package = Path::new(env!("CARGO_MANIFEST_DIR"))
            .join("../scripts/hooks")
            .join(PACKAGE);
        link(
            &package.canonicalize().unwrap(),
            &scripts.join("hooks").join(PACKAGE),
        );
        let machine = Self { sandbox, scripts };
        for dir in dirs {
            fs::create_dir_all(machine.home().join(dir)).unwrap();
        }
        machine
    }

    fn home(&self) -> PathBuf {
        PathBuf::from(self.sandbox.var("HOME"))
    }

    fn root(&self) -> PathBuf {
        self.home().join(".claude/hooks")
    }

    fn install(&self) -> Output {
        let scripts = self.scripts.display().to_string();
        self.sandbox
            .program(&["install", "--link", &scripts, "--program", "test-platform"])
    }

    fn uninstall(&self) -> Output {
        let scripts = self.scripts.display().to_string();
        self.sandbox
            .program(&["install", "--uninstall", "--link", &scripts])
    }

    fn report(&self) -> Value {
        let text = fs::read_to_string(self.root().join(".ai-council-install-report.json")).unwrap();
        serde_json::from_str(&text).unwrap()
    }

    fn reported(&self, id: &str) -> Value {
        let report = self.report();
        let agents = report["agents"].as_array().unwrap();
        agents
            .iter()
            .find(|agent| agent["id"] == id)
            .cloned()
            .unwrap_or(Value::Null)
    }
}

/// The strings of one list the report holds for one agent.
fn listed(agent: &Value, list: &str) -> Vec<String> {
    let items = agent[list].as_array().cloned().unwrap_or_default();
    items
        .iter()
        .filter_map(|item| item.as_str().map(str::to_owned))
        .collect()
}

fn assert_says(output: &Output, text: &str) {
    assert!(stdout(output).contains(text), "{}", stdout(output));
}

/// The names in a directory.
fn names_in(dir: &Path) -> Vec<String> {
    let entries = fs::read_dir(dir).unwrap().flatten();
    entries
        .map(|entry| entry.file_name().to_string_lossy().into_owned())
        .collect()
}

#[cfg(unix)]
fn link(target: &Path, at: &Path) {
    std::os::unix::fs::symlink(target, at).unwrap();
}

#[cfg(windows)]
fn link(target: &Path, at: &Path) {
    std::os::windows::fs::symlink_dir(target, at).unwrap();
}

fn stderr(output: &Output) -> String {
    String::from_utf8_lossy(&output.stderr).into_owned()
}

fn said(output: &Output) -> String {
    format!("{}\n{}", stdout(output), stderr(output))
}

#[test]
fn a_machine_with_no_agent_is_refused_before_anything_is_written() {
    let machine = Machine::with(&[]);

    let output = machine.install();

    assert_eq!(output.status.code(), Some(1), "{}", said(&output));
    assert!(
        stderr(&output).contains("no agent Council can install into was found"),
        "{}",
        said(&output)
    );
    assert!(
        !machine.home().join(".claude").exists(),
        "a refused install wrote into the machine"
    );
}

#[test]
fn an_agent_whose_bridge_needs_a_key_gets_the_rest_and_says_what_the_key_would_add() {
    let machine = Machine::with(&[".dsh"]);

    let output = machine.install();

    assert_eq!(output.status.code(), Some(0), "{}", said(&output));
    let out = stdout(&output);
    let named = format!(
        "  - DeepSeek Harness (directory {}): Council installed hooks, skill, rules",
        machine.home().join(".dsh").display()
    );
    assert!(out.contains(&named), "{out}");
    assert!(
        out.contains(
            "      not installed: mcp — no API key was given, and the DeepSeek Harness app"
        ),
        "{out}"
    );
}

#[test]
fn the_agents_found_are_listed_with_what_was_put_into_each() {
    let machine = Machine::with(&[".claude", ".dsh"]);

    let output = machine.install();

    assert_eq!(output.status.code(), Some(0), "{}", said(&output));
    let out = stdout(&output);
    let claude = format!(
        "  - Claude Code (directory {}): Council installed hooks, mcp, skill",
        machine.home().join(".claude").display()
    );
    assert!(out.contains(&claude), "{out}");
    assert!(
        out.contains("      not installed: rules (Council leaves it out)"),
        "{out}"
    );
    let deepseek = format!(
        "  - DeepSeek Harness (directory {}): Council installed hooks, skill, rules",
        machine.home().join(".dsh").display()
    );
    assert!(out.contains(&deepseek), "{out}");
    assert!(
        !out.contains("OpenClaw"),
        "control: an agent nobody planted is not listed\n{out}"
    );
    assert_eq!(
        machine.reported("claude-code")["installed"],
        serde_json::json!(["hooks", "mcp", "skill"])
    );
}

#[test]
fn the_program_puts_itself_in_place_and_answers_there() {
    let machine = Machine::with(&[".claude"]);

    let output = machine.install();

    assert_eq!(output.status.code(), Some(0), "{}", said(&output));
    let program = machine
        .root()
        .join("ai-council-bin")
        .join(format!("council-hooks{}", std::env::consts::EXE_SUFFIX));
    let answer = std::process::Command::new(&program)
        .arg("version")
        .output()
        .unwrap();
    assert!(answer.status.success(), "{}", said(&answer));
    let state: Value = serde_json::from_str(
        &fs::read_to_string(machine.root().join(".ai-council-hooks-state.json")).unwrap(),
    )
    .unwrap();
    assert_eq!(
        state["program"], "test-platform",
        "the platform the loader chose is recorded: {state}"
    );
    let left: Vec<_> = fs::read_dir(machine.root().join("ai-council-bin"))
        .unwrap()
        .flatten()
        .map(|entry| entry.file_name())
        .collect();
    assert_eq!(
        left.len(),
        1,
        "the temporary copy was not left behind: {left:?}"
    );
}

/// The person reads a measure and functions by why, never a hook's name.
fn person_reads_functions_not_hooks(out: &str) {
    assert!(
        out.contains("      Council's functions here: ") && out.contains(" of 8 work"),
        "the person reads a measure, not a list of hooks: {out}"
    );
    let not_yet = out
        .lines()
        .find(|line| line.trim_start().starts_with("not yet in Grok Build"))
        .unwrap_or_else(|| panic!("{out}"));
    assert!(not_yet.contains("Knowledge about files"), "{not_yet}");
    assert!(
        !out.contains(" hook — "),
        "no hook is named to the person: {out}"
    );
}

/// Council gets the function in the person's words, its state, and the technical reason under them.
fn function_is_reported_in_words_and_with_its_reasons(grok: &Value) {
    let files = grok["functions"]
        .as_array()
        .unwrap()
        .iter()
        .find(|function| function["id"] == "file-knowledge")
        .unwrap_or_else(|| panic!("{grok}"));
    assert_eq!(files["state"], "not-yet", "{files}");
    assert_eq!(files["name"], "Knowledge about files", "{files}");
    let why = files["why"][0].as_str().unwrap();
    assert!(
        why.starts_with("context hook — AI Council's to do: "),
        "{files}"
    );
}

#[test]
fn a_hook_the_agent_cannot_run_is_said_to_the_person_and_reported_to_council() {
    let machine = Machine::with(&[".grok"]);

    let output = machine.install();

    assert_eq!(output.status.code(), Some(0), "{}", said(&output));
    person_reads_functions_not_hooks(&stdout(&output));
    let grok = machine.reported("grok-build");
    function_is_reported_in_words_and_with_its_reasons(&grok);
    let missing = grok["missing"].as_array().unwrap();
    assert!(
        missing.iter().any(|item| item
            .as_str()
            .unwrap()
            .starts_with("context hook — AI Council's to do: ")),
        "{grok}"
    );
    assert!(
        grok["installed"]
            .as_array()
            .unwrap()
            .contains(&Value::from("hooks")),
        "control: the level itself is installed: {grok}"
    );
}

#[test]
fn a_level_its_target_refused_is_not_named_installed_and_is_a_problem_of_the_computer() {
    let machine = Machine::with(&[".claude", ".codex"]);
    let config = machine.home().join(".codex/config.toml");
    fs::write(config, "this is = = not toml\n").unwrap();

    let output = machine.install();

    assert_eq!(output.status.code(), Some(0), "{}", said(&output));
    let codex = machine.reported("codex");
    assert!(
        !listed(&codex, "installed").contains(&"mcp".to_owned()),
        "{codex}"
    );
    let refusal = "mcp: not installed — ";
    assert!(
        listed(&codex, "missing")
            .iter()
            .any(|item| item.starts_with(refusal)),
        "{codex}"
    );
    let refused = fs::read_to_string(machine.root().join(".ai-council-install-refused")).unwrap();
    let sentence = "Codex CLI runs without Council's MCP server — the install could not write it: ";
    assert!(refused.contains(sentence), "{refused}");
    let claude = machine.reported("claude-code");
    assert!(
        listed(&claude, "installed").contains(&"mcp".to_owned()),
        "control: another agent's MCP is installed"
    );
}

/// HK-7.22: an MCP server registered in its direct HTTP form because the session bridge failed its
/// probe works, and its calls are not linked to the session. That is installed, not refused — and
/// it is said in all three places the person reads: the session, and Council's record of the
/// computer (the same sentences, `problems`), which both screens show.
#[test]
fn an_mcp_server_left_unattributed_is_installed_and_said_in_the_session_and_to_council() {
    let mut machine = Machine::with(&[".claude"]);
    let (council, url) = support::council::Council::serve(&[]);
    machine.sandbox.set("AI_COUNCIL_URL", &url);
    machine.sandbox.set("AI_COUNCIL_API_TOKEN", "aic_person");
    machine
        .sandbox
        .set("AI_COUNCIL_MCP_URL", "http://127.0.0.1:9/mcp");

    let output = machine.install();

    assert_eq!(output.status.code(), Some(0), "{}", said(&output));
    let claude = machine.reported("claude-code");
    assert!(
        listed(&claude, "installed").contains(&"mcp".to_owned()),
        "the MCP server is in place and its tools work: {claude}"
    );
    let sentence = "Claude Code has Council's MCP server, but it works only partly: ";
    council_was_told(&council, sentence);
    let session = machine.sandbox.hook(
        &["--agent", "claude-code", "install-status"],
        r#"{"session_id":"s-722","hook_event_name":"SessionStart","source":"startup"}"#,
    );
    let line = stdout(&session);
    assert!(line.contains(sentence), "the session is not told: {line}");
    assert!(line.contains("not tied to the session"), "{line}");
}

/// The computer's report reached Council with a problem that starts with `sentence`.
fn council_was_told(council: &support::council::Council, sentence: &str) {
    let sent = council
        .wait_for("PUT /api/v1/profile/machines/")
        .expect("the computer was never reported");
    let body: Value = serde_json::from_str(&sent.body).unwrap();
    let problems = body["problems"].as_array().unwrap();
    assert!(
        problems
            .iter()
            .any(|problem| problem.as_str().unwrap().starts_with(sentence)),
        "Council was not told: {problems:?}"
    );
}

#[test]
fn an_agent_found_since_the_last_install_is_named_and_one_that_left_is_taken_out() {
    let machine = Machine::with(&[".claude"]);
    assert_eq!(machine.install().status.code(), Some(0));
    fs::create_dir_all(machine.home().join(".grok")).unwrap();

    let second = machine.install();

    let new = "AI Council is now also in Grok Build (hooks, mcp, skill, rules): the agent was found on this machine since the last install.";
    assert_says(&second, &format!("Since the last install:\n  - {new}"));
    let notice = machine.root().join(".ai-council-update-notice");
    assert!(
        fs::read_to_string(&notice).unwrap().contains(new),
        "the notice names the new agent"
    );
    fs::remove_file(&notice).unwrap();
    fs::remove_dir_all(machine.home().join(".grok")).unwrap();

    let third = machine.install();

    let gone =
        "Grok Build is no longer on this machine, so Council took out what it had left for it.";
    assert_says(&third, &format!("  - {gone}"));
    assert!(
        fs::read_to_string(&notice).unwrap().contains(gone),
        "the notice names the agent that left"
    );
    assert!(
        !stdout(&third).contains("now also in"),
        "control: nothing is new on the third run"
    );
}

#[test]
fn a_first_install_says_nothing_since_the_last() {
    let machine = Machine::with(&[".claude", ".grok"]);

    let output = machine.install();

    assert!(
        !stdout(&output).contains("Since the last install"),
        "{}",
        stdout(&output)
    );
}

#[test]
fn grok_and_cursor_are_told_how_to_stop_running_claude_code_s_hooks_unless_grok_already_did() {
    let machine = Machine::with(&[".claude", ".cursor", ".grok"]);

    let told = stdout(&machine.install());

    assert!(
        told.contains("  - Cursor: Settings -> Agents -> Third-Party Imports (on by default)."),
        "{told}"
    );
    let grok = format!(
        "  - Grok Build: add to {}",
        machine.home().join(".grok/config.toml").display()
    );
    assert!(told.contains(&grok), "{told}");

    let off = Machine::with(&[".claude", ".cursor", ".grok"]);
    fs::write(
        off.home().join(".grok/config.toml"),
        "[compat.claude]\nhooks = false\n",
    )
    .unwrap();
    let told = stdout(&off.install());
    assert!(
        told.contains("  - Cursor:"),
        "control: the section is still printed for Cursor\n{told}"
    );
    assert!(!told.contains("Grok Build: add to"), "{told}");
}

#[test]
fn the_uninstall_takes_council_s_tree_out_and_keeps_the_person_s_edited_copies() {
    let machine = Machine::with(&[".claude"]);
    assert_eq!(machine.install().status.code(), Some(0));
    let edited = machine.root().join(".ai-council-hooks-edited-20261126");
    fs::create_dir_all(&edited).unwrap();
    let theirs = machine.root().join("my-own-hook.sh");
    fs::write(&theirs, "#!/bin/sh\n").unwrap();

    let output = machine.uninstall();

    assert_eq!(output.status.code(), Some(0), "{}", said(&output));
    let left = names_in(&machine.root());
    assert_eq!(
        left.len(),
        2,
        "only the edited copies and the person's own hook stay: {left:?}"
    );
    assert!(edited.is_dir() && theirs.is_file());
    assert_says(
        &output,
        &format!("[keep] {} — your edited hooks, kept", edited.display()),
    );
    let settings = fs::read_to_string(machine.home().join(".claude/settings.json")).unwrap();
    assert!(
        !settings.contains("ai-council"),
        "Claude Code's target was taken out too: {settings}"
    );
    let package = machine.scripts.join("hooks").join(PACKAGE);
    assert!(
        package.exists(),
        "the checkout's package is not followed through its link"
    );
}

/// The person's own lines of `~/.aider.conf.yml`, before Council listed its rules file in `read:`.
const PERSON_AIDER: &str = "# my aider\nread:\n  - CONVENTIONS.md\nauto-commits: false\n";
/// The person's own rules file beside Council's in Roo Code's rules directory.
const PERSON_ROO: &str = "# my rules\nAlways answer in haiku.\n";

/// What the program carried before HK-D19 left on a machine for Roo Code, Aider and the archived
/// kimi-cli, recorded from that program's own install (`tests/fixtures/retired/`, `@HOME@` standing
/// for HOME): the files, the skills' links into Council's tree, and the agents' rows added to the
/// install's report. The person's own MCP server sits beside Council's in kimi-cli's file.
fn plant_what_an_older_install_left(machine: &Machine) {
    let fixtures = Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/fixtures/retired");
    let home = machine.home();
    for file in [".roo/rules/ai-council.md", ".aider/ai-council.md"] {
        fs::create_dir_all(home.join(file).parent().unwrap()).unwrap();
        fs::copy(fixtures.join("home").join(file), home.join(file)).unwrap();
    }
    let conf = fs::read_to_string(fixtures.join("aider.conf.yml")).unwrap();
    let conf = conf.replace("@HOME@", &home.display().to_string());
    fs::write(home.join(".aider.conf.yml"), conf).unwrap();
    let mut kimi: Value =
        serde_json::from_str(&fs::read_to_string(fixtures.join("home/.kimi/mcp.json")).unwrap())
            .unwrap();
    kimi["mcpServers"]["my-server"] = serde_json::json!({"command": "my-server"});
    fs::create_dir_all(home.join(".kimi")).unwrap();
    fs::write(home.join(".kimi/mcp.json"), kimi.to_string()).unwrap();
    let skill = machine.root().join(PACKAGE).join("skills/ai-council");
    for skills in [".roo/skills", ".kimi/skills"] {
        fs::create_dir_all(home.join(skills)).unwrap();
        let _ = fs::remove_file(home.join(skills).join("ai-council"));
        link(&skill, &home.join(skills).join("ai-council"));
    }
    let rows: Value =
        serde_json::from_str(&fs::read_to_string(fixtures.join("report-agents.json")).unwrap())
            .unwrap();
    let mut report = machine.report();
    let agents = report["agents"].as_array_mut().unwrap();
    agents.extend(rows.as_array().unwrap().iter().cloned());
    let at = machine.root().join(".ai-council-install-report.json");
    fs::write(at, report.to_string()).unwrap();
}

/// Council's own entries for Roo Code and Aider are gone, the person's files are as they were.
fn assert_only_council_s_were_taken_out(machine: &Machine) {
    let home = machine.home();
    for gone in [
        ".roo/rules/ai-council.md",
        ".roo/skills/ai-council",
        ".aider/ai-council.md",
        ".kimi/skills/ai-council",
    ] {
        assert!(
            fs::symlink_metadata(home.join(gone)).is_err(),
            "{gone} was left"
        );
    }
    let read = |file: &str| fs::read_to_string(home.join(file)).unwrap();
    assert_eq!(read(".aider.conf.yml"), PERSON_AIDER);
    assert_eq!(read(".roo/rules/mine.md"), PERSON_ROO);
    let kimi: Value = serde_json::from_str(&read(".kimi/mcp.json")).unwrap();
    assert_eq!(
        kimi["mcpServers"],
        serde_json::json!({"my-server": {"command": "my-server"}}),
        "Council's server out of kimi-cli's file, the person's kept"
    );
}

#[test]
fn council_is_taken_out_of_an_agent_it_no_longer_supports_and_nothing_of_the_person_s_goes() {
    let machine = Machine::with(&[".claude", ".roo/rules"]);
    fs::write(machine.home().join(".roo/rules/mine.md"), PERSON_ROO).unwrap();
    assert_eq!(machine.install().status.code(), Some(0));
    plant_what_an_older_install_left(&machine);

    let update = machine.install();

    assert_eq!(update.status.code(), Some(0), "{}", said(&update));
    assert_only_council_s_were_taken_out(&machine);
    let notice = fs::read_to_string(machine.root().join(".ai-council-update-notice")).unwrap();
    for (id, name) in [
        ("roo-code", "Roo Code"),
        ("aider", "Aider"),
        ("kimi", "Kimi CLI"),
    ] {
        let sentence = format!("AI Council no longer supports {name}");
        assert_says(&update, &sentence);
        assert!(notice.contains(&sentence), "{notice}");
        assert!(machine.reported(id).is_null());
    }
    let again = machine.install();
    assert!(!stdout(&again).contains("no longer supports"), "said once");
}

#[test]
fn the_uninstall_takes_council_out_of_an_agent_it_no_longer_supports_too() {
    let machine = Machine::with(&[".claude", ".roo/rules"]);
    fs::write(machine.home().join(".roo/rules/mine.md"), PERSON_ROO).unwrap();
    assert_eq!(machine.install().status.code(), Some(0));
    plant_what_an_older_install_left(&machine);

    let output = machine.uninstall();

    assert_eq!(output.status.code(), Some(0), "{}", said(&output));
    assert_only_council_s_were_taken_out(&machine);
}

#[test]
fn an_option_it_cannot_read_is_refused_before_anything_is_written() {
    let machine = Machine::with(&[".claude"]);

    let output = machine.sandbox.program(&["install", "--everything", "x"]);

    assert_eq!(output.status.code(), Some(2), "{}", said(&output));
    assert!(!machine.root().exists());
}

/// The logs an older program kept in the shared temp directory — beside the state root, in `/tmp`
/// on a person's machine — are closed to other users by the install that moves the log into the
/// hooks root (HK-D17), and kept: nothing writes them any more, so nothing else would close them.
#[cfg(unix)]
#[test]
fn the_install_closes_the_logs_an_older_program_left_in_the_shared_directory() {
    use std::os::unix::fs::PermissionsExt;
    let machine = Machine::with(&[".claude"]);
    let state_root = PathBuf::from(machine.sandbox.var("AI_COUNCIL_STATE_ROOT"));
    let shared = state_root.parent().unwrap();
    let old = shared.join("ai-council-hooks.log");
    fs::write(&old, "a prompt the older program logged\n").unwrap();
    fs::set_permissions(&old, fs::Permissions::from_mode(0o664)).unwrap();

    let output = machine.install();

    assert_eq!(output.status.code(), Some(0), "{}", stderr(&output));
    let mode = fs::metadata(&old).unwrap().permissions().mode() & 0o777;
    assert_eq!(mode, 0o600);
    assert!(fs::read_to_string(&old).unwrap().contains("a prompt"));
}

/// The whole install builds the hook program (link) or takes it from the archive (download) — it
/// never assembles one itself. A run started by hand from a checkout, which is not the loader's,
/// therefore installs the program already on the disk and reports numbers taken from it
/// (measured 2026-12-11: a build two days older than the tree, "Codex 4 of 8" from it, rc 0).
/// One intent, one command: it is refused here, before the key is asked and before anything is
/// written, and the person is given both roads by name.
#[test]
fn a_run_started_by_hand_from_a_checkout_is_sent_to_the_loader() {
    let machine = Machine::with(&[".claude"]);
    let scripts = machine.scripts.display().to_string();

    let output = machine.sandbox.program(&["install", "--link", &scripts]);

    let words = said(&output);
    assert_eq!(output.status.code(), Some(2), "{words}");
    assert!(words.contains("scripts/install-hooks.sh"), "{words}");
    assert!(words.contains("Profile → API Keys"), "{words}");
    assert!(
        !machine
            .root()
            .join(".ai-council-install-report.json")
            .exists(),
        "the refused run wrote a report of the program already on the disk: {words}"
    );

    // Control: the same machine, the same checkout, driven by the loader's own call installs.
    assert_eq!(machine.install().status.code(), Some(0));
    assert!(machine
        .root()
        .join(".ai-council-install-report.json")
        .exists());
}

//! `finish-analysis` (at the end of a turn, fire-and-forget): send the project's changed files as one
//! L4-L10 batch, as `finish_analysis.sh` did. The files are the list the reanalyze hook wrote
//! (`<state root>/_projects/changed-<project>`) with what `git diff --name-only HEAD` shows in the
//! project's directory, excluded paths left out, each once.
//!
//! The hook itself only starts a detached copy, `finish-analysis --turn <cwd>`, and exits: an agent that
//! exits right after Stop (`claude -p`) takes down an async hook still running then. The copy does the
//! rest. The same set inside `batch_debounce_minutes` (5) of the last batch of this project's tree is not
//! sent again; a different set is. The batch takes the list (emptied), and a second detached copy —
//! `council-hooks --agent <id> finish-analysis --send <project> <file>…` — POSTs
//! `{"project_id","layers","changed_files"}` to `/api/v1/analysis` and appends the stand's answer to
//! the side log `ai-council-finish-analysis-hook.log` in the line the bash hook wrote and smoke leg 16x
//! reads: `<time> project=<id> curl=<0|7> <answer> HTTP <code>`.
//!
//! What it does not do: run on an event that ends no turn (Grok's Stop on shutdown) — the adapter
//! names the moment; learn whether the batch ran — the stand's switch may answer "ignored", which the
//! side log keeps.

use std::collections::BTreeSet;
use std::env;
use std::fs;
use std::path::{Path, PathBuf};
use std::time::Duration;

use serde_json::json;

use crate::budget::Budget;
use crate::config::{self, Config};
use crate::detach;
use crate::env::Env;
use crate::event::{Event, Inbound, Moment};
use crate::git;
use crate::hook::{read_stdin, Hook};
use crate::http::Http;
use crate::log::HookLog;
use crate::places::Places;
use crate::project::{self, Project};
use crate::reanalysis::{digest_of, switched_on, touched_within};
use crate::state;

const NAME: &str = "finish-analysis";
const LAYERS: [&str; 6] = ["L4", "L5", "L7", "L8", "L9", "L10"];
/// What finding the project may take before the hook exits.
const ALLOWANCE: Duration = Duration::from_secs(3);
/// The detached copy's question, as the bash hook's `curl --max-time 10`.
const SEND_FOR: Duration = Duration::from_secs(10);
/// The window when `batch_debounce_minutes` names no positive number, as bash takes it.
const FALLBACK_WINDOW: Duration = Duration::from_secs(300);

pub fn run(hook: &Hook, args: &[String]) -> i32 {
    match args.first().map(String::as_str) {
        Some("--send") => return send(hook.env, &args[1..]),
        Some("--turn") => return turn(hook, args.get(1).map_or("", String::as_str)),
        _ => {}
    }
    let log = HookLog::start(NAME, hook.env);
    let payload = read_stdin();
    match hook.read(&payload) {
        Inbound::StepAside(caller) => log.step(&hook.step_aside_line(&caller)),
        Inbound::Event(event) if event.moment == Moment::TurnEnd => hand_over(hook, &log, &event),
        Inbound::Event(event) => log.step(&format!("{} ends no turn", event.name)),
        Inbound::Empty => log.step("no payload"),
    }
    log.end(0);
    0
}

/// What a run knows once the project is found.
struct Turn<'a> {
    env: &'a Env,
    config: Config,
    log: &'a HookLog,
    dir: PathBuf,
    project: Project,
    projects: PathBuf,
}

/// The hook's whole work at the end of a turn: start the detached copy and exit. An agent that
/// exits right after Stop (`claude -p`) takes down an async hook still running then, so nothing —
/// not the project, not git — is asked before the copy is started (defect
/// `knowledge/note/8c37fef441ef47f497050d8cbe89b95a`).
fn hand_over(hook: &Hook, log: &HookLog, event: &Event) {
    let program = env::current_exe().unwrap_or_else(|_| PathBuf::from("council-hooks"));
    let args = [
        "--agent",
        hook.agent.id.as_str(),
        NAME,
        "--turn",
        &event.cwd,
    ];
    match detach::spawn(&program, &args) {
        Ok(_) => log.step("the turn is handed to a detached copy"),
        Err(error) => log.step(&format!("the turn could not be handed over: {error}")),
    }
}

/// The detached copy: `--turn <cwd>` — the set, the debounce and the batch.
fn turn(hook: &Hook, cwd: &str) -> i32 {
    let log = HookLog::start(NAME, hook.env);
    hand_off(hook, &log, cwd);
    log.end(0);
    0
}

fn hand_off(hook: &Hook, log: &HookLog, cwd: &str) {
    let program = env::current_exe().unwrap_or_else(|_| PathBuf::from("council-hooks"));
    let Some(turn) = turn_of(hook.env, log, cwd, &program) else {
        return;
    };
    let files = changed(&turn);
    if files.is_empty() {
        return log.step("no changed files in session or git");
    }
    log.step(&format!("found {} changed files in session", files.len()));
    if due(&turn, &files) {
        start(&turn, &program, &hook.agent.id, &files);
    }
}

/// The switch, the project and its state directory — or the reason the turn sends nothing.
fn turn_of<'a>(env: &'a Env, log: &'a HookLog, cwd: &str, program: &Path) -> Option<Turn<'a>> {
    let config = Config::load(env, &config::file_beside(program));
    if !switched_on(env, &config) {
        log.step(
            "hook-triggered analysis is switched off (AI_COUNCIL_REANALYZE_ENABLED / reanalyze_enabled)",
        );
        return None;
    }
    let dir = project::hook_dir(env, cwd);
    let Some(project) = project::find(env, &config, log, &dir, ALLOWANCE) else {
        log.step("no project_id for this directory");
        return None;
    };
    let projects = state::ensure_project_state_dir(&Places::resolve(env).state_root).ok()?;
    Some(Turn {
        env,
        config,
        log,
        dir,
        project,
        projects,
    })
}

fn list_file(turn: &Turn) -> PathBuf {
    crate::state::project_changed_file(&turn.projects, &turn.project.id)
}

/// The list the reanalyze hook wrote, with git's uncommitted changes, each once, sorted.
fn changed(turn: &Turn) -> Vec<String> {
    let listed = fs::read_to_string(list_file(turn)).unwrap_or_default();
    let mut files: BTreeSet<String> = listed
        .lines()
        .filter(|l| !l.is_empty())
        .map(str::to_owned)
        .collect();
    let from_git = git::changed_files(&turn.dir, &turn.config.exclude);
    if !from_git.is_empty() {
        turn.log.step(&format!(
            "git detected {} uncommitted changed files",
            from_git.len()
        ));
    }
    files.extend(from_git);
    files.into_iter().collect()
}

/// Whether the set is to be sent now: outside the window of this tree's last batch, or a different
/// set; and with a key. A set that is sent is recorded and takes the list.
fn due(turn: &Turn, files: &[String]) -> bool {
    let marker = batch_marker(turn);
    let set_file = PathBuf::from(format!("{}.set", marker.display()));
    let fingerprint = digest_of(&files.join("\n"), 32);
    let minutes = debounce_minutes(turn);
    if touched_within(&marker, window(turn, &minutes)) {
        if fs::read_to_string(&set_file).unwrap_or_default() == fingerprint {
            turn.log.step(&format!(
                "debounce skip (within {minutes}min, same change set)"
            ));
            return false;
        }
        turn.log
            .step("debounce override: the change set differs from the last one sent");
    }
    if turn.config.token.is_none() {
        turn.log.step("no auth token");
        return false;
    }
    let _ = fs::write(&marker, b"");
    let _ = fs::write(&set_file, &fingerprint);
    let _ = fs::write(list_file(turn), b"");
    true
}

/// `hook_project_batch_marker <project> <tree>`: the tree is the digest of the checkout's top level.
fn batch_marker(turn: &Turn) -> PathBuf {
    let top = git::run(&turn.dir, &["rev-parse", "--show-toplevel"]).unwrap_or_default();
    let top = top.trim_end_matches('\n');
    let tree = if top.is_empty() {
        String::new()
    } else {
        format!("-{}", digest_of(top, 16))
    };
    turn.projects
        .join(format!("last-batch-{}{tree}", turn.project.id))
}

/// `AI_COUNCIL_BATCH_DEBOUNCE`, else `batch_debounce_minutes`, else 5: minutes, as given.
fn debounce_minutes(turn: &Turn) -> String {
    turn.env.get("AI_COUNCIL_BATCH_DEBOUNCE").map_or_else(
        || turn.config.value("batch_debounce_minutes", "5"),
        str::to_owned,
    )
}

/// The window the minutes name, in whole seconds; not a positive number of seconds — 300 s.
fn window(turn: &Turn, minutes: &str) -> Duration {
    match minutes.trim().parse::<f64>() {
        Ok(m) if m * 60.0 >= 1.0 => Duration::from_secs_f64((m * 60.0).trunc()),
        _ => {
            turn.log.step(&format!(
                "batch debounce '{minutes}' is not a positive number — using 300s"
            ));
            FALLBACK_WINDOW
        }
    }
}

fn start(turn: &Turn, program: &Path, agent: &str, files: &[String]) {
    let mut args = vec!["--agent", agent, NAME, "--send", &turn.project.id];
    args.extend(files.iter().map(String::as_str));
    let answers = crate::side_log::path(turn.env, NAME);
    match detach::spawn(program, &args) {
        Ok(_) => turn.log.step(&format!(
            "sent the L4-L10 batch ({} files); the stand's answer is appended to {}",
            files.len(),
            answers.display()
        )),
        Err(error) => turn
            .log
            .step(&format!("the batch could not be started: {error}")),
    }
}

/// The detached copy: one POST, and the stand's answer — or why there was none — as one line.
fn send(env: &Env, args: &[String]) -> i32 {
    let Some((project, files)) = args.split_first() else {
        return 2;
    };
    let program = env::current_exe().unwrap_or_default();
    let config = Config::load(env, &config::file_beside(&program));
    let url = format!("{}/api/v1/analysis", config.api_url);
    let body = json!({"project_id": project, "layers": LAYERS, "changed_files": files}).to_string();
    let answer =
        Http::new(&config)
            .patient()
            .post_json_within(&url, &body, &Budget::unbounded(), SEND_FOR);
    let (rc, text, code) = match answer {
        Ok(answer) => (0, answer.body, answer.status),
        Err(failure) => (7, format!("curl: (7) {failure:?}"), 0),
    };
    let text = text.replace(['\n', '\r'], " ");
    crate::side_log::append_line(
        env,
        NAME,
        &format!("project={project} curl={rc} {text} HTTP {code:03}"),
    );
    0
}

//! `reanalyze` (after a tool wrote files, fire-and-forget): keep the graph current one file at a
//! time, as `reanalyze.sh` did. For each file the tool wrote — a write tool's paths
//! (`ToolKind::Writes`), or the files a shell command wrote, read out of its text by `crate::written`
//! (`ToolKind::Shell`), every agent alike:
//!
//! 1. a path the project does not count (`crate::exclude`) is skipped;
//! 2. its path in the project: from the hook's directory, or for a file outside it by what git knows
//!    (`crate::placement`); a file that is not the project's is not re-analysed, with the reason;
//! 3. the path is appended to `<state root>/_projects/changed-<project>` — the list the Stop hook
//!    (`finish_analysis.sh`) sends as one batch — BEFORE anything may decline to send it;
//! 4. a file sent less than `reanalyze_dedup_seconds` ago (`_projects/reanalyze-seen/`) is not sent
//!    again;
//! 5. a detached copy, `council-hooks --agent <id> reanalyze --send <project> <path>…`, POSTs
//!    `{"file_path"}` to `/api/v1/projects/<project>/reanalyze-file` for each.
//!
//! What it does not do: see a file a shell command wrote in a way its text does not say — a path
//! built by a variable or a glob, a write by a program the command started, a file it removed
//! after writing (`crate::written` names what it cannot read); run at all on a shell command whose
//! tool the agent's registration does not match; wait for Council, or learn whether it analysed —
//! the stand's `AI_COUNCIL_AUTO_REANALYSIS_ENABLED` may turn the route off, and only the gateway's
//! log says so.

use std::env;
use std::fs::{self, OpenOptions};
use std::io::Write;
use std::path::{Path, PathBuf};
use std::time::Duration;

use serde_json::json;

use crate::budget::Budget;
use crate::config::{self, Config};
use crate::detach;
use crate::env::Env;
use crate::event::{Event, Inbound, ToolKind};
use crate::hook::{read_stdin, Hook};
use crate::http::Http;
use crate::log::HookLog;
use crate::placement;
use crate::places::Places;
use crate::project::{self, Project};
use crate::state;

const NAME: &str = "reanalyze";
/// What finding the project and the project's repositories may take before the hook exits.
const ALLOWANCE: Duration = Duration::from_secs(3);
/// The detached copy's question per file, as the bash hook's `curl --max-time 1`.
const SEND_FOR: Duration = Duration::from_secs(1);

pub fn run(hook: &Hook, args: &[String]) -> i32 {
    if args.first().map(String::as_str) == Some("--send") {
        return send(hook.env, &args[1..]);
    }
    let log = HookLog::start(NAME, hook.env);
    let payload = read_stdin();
    match hook.read(&payload) {
        Inbound::StepAside(caller) => log.step(&hook.step_aside_line(&caller)),
        Inbound::Event(event) => {
            log.input(&payload);
            hand_off(hook, &log, &event);
        }
        Inbound::Empty => log.step("no payload"),
    }
    log.end(0);
    0
}

/// What a run knows once the project is found.
struct Run<'a> {
    env: &'a Env,
    config: Config,
    log: &'a HookLog,
    dir: PathBuf,
    project: Project,
}

fn hand_off(hook: &Hook, log: &HookLog, event: &Event) {
    let program = env::current_exe().unwrap_or_else(|_| PathBuf::from("council-hooks"));
    let config = Config::load(hook.env, &config::file_beside(&program));
    if !crate::reanalysis::switched_on(hook.env, &config) {
        return log.step(
            "hook-triggered analysis is switched off (AI_COUNCIL_REANALYZE_ENABLED / reanalyze_enabled)",
        );
    }
    let dir = project::hook_dir(hook.env, &event.cwd);
    let paths = counted_paths(hook.env, event, &dir, &config, log);
    if paths.is_empty() {
        return;
    }
    let Some(project) = project::find(hook.env, &config, log, &dir, ALLOWANCE) else {
        return log.step("no project_id for this directory");
    };
    let run = Run {
        env: hook.env,
        config,
        log,
        dir,
        project,
    };
    let due: Vec<String> = paths.iter().filter_map(|path| due(&run, path)).collect();
    start(&run, &program, &hook.agent.id, &due);
}

/// The written paths the project counts as its code; the rest are named in the log.
fn counted_paths(
    env: &Env,
    event: &Event,
    dir: &Path,
    config: &Config,
    log: &HookLog,
) -> Vec<String> {
    // A path that names no file — none given (a failed write), or the session's directory itself —
    // is no file of the project.
    let cwd = event.cwd.trim_end_matches('/');
    let written: Vec<String> = match event.tool.as_ref().map(|tool| &tool.kind) {
        Some(ToolKind::Writes { paths }) => paths.clone(),
        Some(ToolKind::Shell { command }) => shell_writes(env, event, dir, command, log),
        _ => Vec::new(),
    };
    let written: Vec<String> = written
        .into_iter()
        .filter(|path| !path.trim_end_matches('/').is_empty() && path.trim_end_matches('/') != cwd)
        .collect();
    if written.is_empty() {
        log.step("no file_path found");
    }
    written
        .into_iter()
        .filter(|path| {
            let excluded = crate::exclude::is_excluded(path, &config.exclude);
            if excluded {
                log.step(&format!("excluded by pattern: {path}"));
            }
            !excluded
        })
        .collect()
}

/// The files a shell command wrote, read out of its text by the reader `agent-telemetry` uses
/// (`crate::written`): writes only, and only files that are there after the command.
fn shell_writes(env: &Env, event: &Event, dir: &Path, command: &str, log: &HookLog) -> Vec<String> {
    let start = if event.cwd.is_empty() {
        dir.display().to_string()
    } else {
        event.cwd.clone()
    };
    let files = crate::written::written_files(command, &start, env.get("HOME").unwrap_or(""));
    if files.is_empty() {
        log.step("the shell command wrote nothing this can name");
    }
    files
}

/// The file's path in the project when it is to be sent now; it is listed either way.
fn due(run: &Run, file: &str) -> Option<String> {
    let path = project_path(run, file)?;
    run.log
        .step(&format!("file={path} project={}", run.project.id));
    let projects = state::ensure_project_state_dir(&Places::resolve(run.env).state_root).ok()?;
    list(
        &state::project_changed_file(&projects, &run.project.id),
        &path,
    );
    let seen = projects.join("reanalyze-seen");
    let _ = fs::create_dir_all(&seen);
    let marker = seen.join(crate::reanalysis::digest_of(
        &format!("{}:{path}", run.project.id),
        32,
    ));
    if crate::reanalysis::touched_within(&marker, dedup_window(run)) {
        run.log.step(&format!(
            "dedup skip for file={path} (within {}s)",
            dedup_window(run).as_secs()
        ));
        return None;
    }
    if run.config.token.is_none() {
        run.log.step("no auth token");
        return None;
    }
    let _ = fs::write(&marker, b"");
    Some(path)
}

/// The file's path in the project, or None — said in the log — when it is not the project's.
fn project_path(run: &Run, file: &str) -> Option<String> {
    let asked = placement::Asked {
        env: run.env,
        config: &run.config,
        dir: &run.dir,
        project: &run.project,
        allowance: ALLOWANCE,
    };
    match placement::project_path(&asked, file) {
        Ok(path) => Some(path),
        Err(why) => {
            run.log.step(&format!("not re-analysed, {file}: {why}"));
            None
        }
    }
}

fn dedup_window(run: &Run) -> Duration {
    let seconds = run.env.get("AI_COUNCIL_REANALYZE_DEDUP").map_or_else(
        || run.config.value("reanalyze_dedup_seconds", "10"),
        str::to_owned,
    );
    Duration::from_secs(seconds.trim().parse().unwrap_or(10))
}

/// One line, appended: concurrent hooks of one project write to the same list.
fn list(file: &Path, path: &str) {
    if let Ok(mut out) = OpenOptions::new().create(true).append(true).open(file) {
        let _ = out.write_all(format!("{path}\n").as_bytes());
    }
}

fn start(run: &Run, program: &Path, agent: &str, due: &[String]) {
    if due.is_empty() {
        return;
    }
    let mut args = vec!["--agent", agent, NAME, "--send", &run.project.id];
    args.extend(due.iter().map(String::as_str));
    match detach::spawn(program, &args) {
        Ok(_) => run.log.step("triggered reanalysis (fire-and-forget)"),
        Err(error) => run
            .log
            .step(&format!("the reanalysis could not be started: {error}")),
    }
}

/// The detached copy: one POST per file; a failure, and only a failure, goes to the side log.
fn send(env: &Env, args: &[String]) -> i32 {
    let Some((project, paths)) = args.split_first() else {
        return 2;
    };
    let program = env::current_exe().unwrap_or_default();
    let config = Config::load(env, &config::file_beside(&program));
    let http = Http::new(&config).patient();
    let url = format!(
        "{}/api/v1/projects/{project}/reanalyze-file",
        config.api_url
    );
    for path in paths {
        let body = json!({"file_path": path}).to_string();
        let answer = http.post_json_within(&url, &body, &Budget::unbounded(), SEND_FOR);
        let status = answer.map_or(0, |answer| answer.status);
        if !(200..300).contains(&status) {
            crate::side_log::append(env, NAME, &format!("{path} in {project}: http={status:03}"));
        }
    }
    0
}

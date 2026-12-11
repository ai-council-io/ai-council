//! `agent-telemetry` (fire-and-forget): the session's events Council counts — a file read, a file
//! written (by a write tool or by a shell command, `crate::written`), the session's start and end
//! with the checkout's `HEAD`, a prompt's size in bytes — POSTed one body each to
//! `/api/v1/telemetry/hook-events`, as `agent-telemetry.sh` did. Bodies another hook filed in the
//! session's `hook-event-outbox` go out with them, verbatim: whoever filed one owns its clock — and
//! so do the bodies of a dropped session (`state::ORPHANED_EVENTS`), whichever session sends next.
//!
//! `occurred_at_ms` is read first, before the payload is (AF-93). Only a Council project is reported:
//! at the session's start the project is found as every hook finds it, network allowed; at any
//! other event only as far as it is known without the network (`project::known`), so no request
//! stands in front of a read or a prompt. A reported session is marked in its state directory
//! (`state::TELEMETRY_REPORTED`), and the sweep of abandoned sessions files its end from that mark.
//! A file is named from the session's directory, else by
//! its placement in the project (`placement::project_path`), else by its absolute path. A detached
//! copy — `council-hooks --agent <id> agent-telemetry --send <bodies>` — sends each body, retrying
//! a request that never left (`Failure::Unreached`) or that Council could not take then (429, 502,
//! 503, 504),
//! and keeps what it heard in the side log `ai-council-telemetry-hook.log`.
//!
//! What it does not do: send a prompt's text, a file's content or a command — sizes and paths
//! only; record a shell command's read that names no file inside the tree — a `$VAR`, a glob, a
//! directory operand, a script inside `-c` (the blind spot `bash_reads` declares), or a read of a
//! file that is not there; count a continuation of a turn as a prompt (nothing new was typed);
//! report an event before anything has found the session's project — it is dropped, not sent
//! unattributed; resend a body after a request that may have reached Council (a timeout): the body
//! carries no key to deduplicate on.

use std::env;
use std::fs;
use std::path::{Path, PathBuf};
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use serde_json::{json, Value};

use crate::budget::Budget;
use crate::config::{self, Config};
use crate::detach;
use crate::env::Env;
use crate::event::{Event, Inbound, Moment, ToolCall, ToolKind};
use crate::hook::{read_stdin, Hook};
use crate::http::{Failure, Http};
use crate::log::HookLog;
use crate::placement;
use crate::places::Places;
use crate::project::{self, Project};
use crate::state;

const NAME: &str = "agent-telemetry";
const SIDE_LOG: &str = "telemetry";
/// What finding the project at the session's start, and placing a file, may take.
const ALLOWANCE: Duration = Duration::from_secs(3);

pub fn run(hook: &Hook, args: &[String]) -> i32 {
    let occurred_at_ms = now_ms();
    if args.first().map(String::as_str) == Some("--send") {
        return send(hook.env, &args[1..]);
    }
    let log = HookLog::start(NAME, hook.env);
    let payload = read_stdin();
    match hook.read(&payload) {
        Inbound::StepAside(caller) => log.step(&hook.step_aside_line(&caller)),
        Inbound::Event(event) => {
            log.input(&payload);
            hand_off(hook, &log, &event, occurred_at_ms);
        }
        Inbound::Empty => log.step("no payload"),
    }
    log.end(0);
    0
}

/// What a run knows once the session's project is found.
struct Session<'a> {
    env: &'a Env,
    config: Config,
    log: &'a HookLog,
    dir: PathBuf,
    project: Project,
    state_dir: PathBuf,
    root: PathBuf,
}

/// The session's own events, of one type. Every type is written as an `event_type: "…"` field, the
/// form `test_client_and_gateway_agree.py` reads the names this hook sends from.
struct Own {
    event_type: &'static str,
    payloads: Vec<Value>,
}

/// The files a tool call read or wrote, absolute, and the event type they are reported as.
struct Touched {
    event_type: &'static str,
    files: Vec<String>,
}

fn hand_off(hook: &Hook, log: &HookLog, event: &Event, occurred_at_ms: u128) {
    let program = env::current_exe().unwrap_or_else(|_| PathBuf::from("council-hooks"));
    let Some(session) = session_of(hook.env, log, event, &program) else {
        return;
    };
    let own = own_events(&session, event, &hook.agent.id);
    let waiting = [
        session.state_dir.join(state::EVENT_OUTBOX),
        session.root.join(state::ORPHANED_EVENTS),
    ];
    if own.is_none() && waiting.iter().all(|dir| files_in(dir).is_empty()) {
        return log.step("no event_type determined");
    }
    if session.config.token.is_none() {
        return log.step("no auth token, skipping telemetry");
    }
    let mut bodies: Vec<String> = waiting.iter().flat_map(|dir| carried(dir, log)).collect();
    if let Some(own) = &own {
        bodies.splice(0..0, bodies_of(own, event, occurred_at_ms));
    }
    let event_type = own.as_ref().map_or("", |own| own.event_type);
    log.step(&format!(
        "emit event_type={event_type} session={}",
        event.session_id
    ));
    mark_reported(&session);
    start(&session, &program, &hook.agent.id, &bodies);
}

/// A session whose events go to Council says so in its directory. The sweep of abandoned sessions
/// (`crate::purge`) files the end of a session marked here — the only witness an agent that hands a
/// hook no `SessionEnd` (Codex does not) leaves of it.
fn mark_reported(session: &Session) {
    let _ = fs::write(
        session.state_dir.join(state::TELEMETRY_REPORTED),
        format!("{}\n", session.project.id),
    );
}

/// The project and the session's state directory — or why nothing is reported.
fn session_of<'a>(
    env: &'a Env,
    log: &'a HookLog,
    event: &Event,
    program: &Path,
) -> Option<Session<'a>> {
    let config = Config::load(env, &config::file_beside(program));
    let dir = project::hook_dir(env, &event.cwd);
    let root = Places::resolve(env).state_root;
    let state_dir = state::ensure_session_dir(&root, &event.session_id).ok()?;
    let found = if event.moment == Moment::SessionStart {
        project::find(env, &config, log, &dir, ALLOWANCE)
            .or_else(|| project::known(env, &config, &root, &dir))
    } else {
        project::known(env, &config, &root, &dir)
    };
    let Some(project) = found else {
        not_a_project(
            log,
            &dir,
            &state_dir.join(state::EVENT_OUTBOX),
            event.moment,
        );
        return None;
    };
    Some(Session {
        env,
        config,
        log,
        dir,
        project,
        state_dir,
        root,
    })
}

/// Bodies another hook filed are NOT shipped from outside a project: the exit is above the detach.
/// The next call back inside it ships them; this line is the only place their wait shows.
fn not_a_project(log: &HookLog, dir: &Path, outbox: &Path, moment: Moment) {
    let name = dir
        .file_name()
        .map(|n| n.to_string_lossy().into_owned())
        .unwrap_or_default();
    if moment != Moment::SessionStart && !files_in(outbox).is_empty() {
        return log.step(&format!(
            "not a Council project ({name}) — nothing sent, and body(ies) another hook filed stay waiting"
        ));
    }
    log.step(&format!("not a Council project ({name}) — nothing sent"));
}

/// `agent` is the id the registration names: the session's start says which agent it is, so the
/// server records a Codex session as Codex rather than as the client the hooks first ran under.
fn own_events(session: &Session, event: &Event, agent: &str) -> Option<Own> {
    let log = session.log;
    match event.moment {
        Moment::AfterTool => tool_events(session, event),
        Moment::SessionStart => Some(Own {
            event_type: "session_start",
            payloads: vec![
                json!({"git_head": git_head(&session.dir), "project_id": session.project.id, "agent": agent}),
            ],
        }),
        Moment::SessionEnd => Some(Own {
            event_type: "session_end",
            payloads: vec![json!({"git_head": git_head(&session.dir)})],
        }),
        Moment::Prompt => prompt_event(event, log),
        Moment::Continuation => {
            log.step("a continuation of the turn, nothing new was typed");
            None
        }
        _ => {
            log.step(&format!("ignored hook_type: {}", event.name));
            None
        }
    }
}

/// The prompt's size in bytes, a string as the bash hook sent it; its text goes nowhere.
fn prompt_event(event: &Event, log: &HookLog) -> Option<Own> {
    let Some(prompt) = &event.prompt else {
        log.step("the agent hands this hook no prompt text, its size is not recorded");
        return None;
    };
    Some(Own {
        event_type: "user_prompt_length",
        payloads: vec![json!({"byte_count": prompt.len().to_string()})],
    })
}

fn tool_events(session: &Session, event: &Event) -> Option<Own> {
    let log = session.log;
    let Some(tool) = &event.tool else {
        log.step("ignored tool: ");
        return None;
    };
    let touched = touched(session, event, tool)?;
    let payloads = touched
        .files
        .iter()
        .map(|file| json!({"file_path": session_path(session, file)}))
        .collect();
    Some(Own {
        event_type: touched.event_type,
        payloads,
    })
}

/// What the tool read or wrote, absolute — or why it names nothing.
fn touched(session: &Session, event: &Event, tool: &ToolCall) -> Option<Touched> {
    let log = session.log;
    let mut touched = match &tool.kind {
        ToolKind::Reads { path } => Touched {
            event_type: "file_read",
            files: vec![path.clone()],
        },
        ToolKind::Writes { paths } => Touched {
            event_type: "file_edit",
            files: paths.clone(),
        },
        ToolKind::Shell { command } => return shell_touched(session, event, command),
        ToolKind::Other => {
            log.step(&format!("ignored tool: {}", tool.name));
            return None;
        }
    };
    touched.files.retain(|f| !f.is_empty());
    if touched.files.is_empty() {
        log.step("no file_path in PostToolUse");
        return None;
    }
    Some(touched)
}

/// What a shell command did to the project, read out of its text: the files it wrote (AF-331), else
/// the project's files it read through its operands — the reader the KB-first gate uses
/// (`bash_reads`). A command that SPELLED a write and left no file behind recorded nothing: the
/// destination of a redirect is not a read. Neither reader sees a `$VAR`, a glob, a directory
/// operand (a recursive `grep -rn … src` names a directory) or a script inside `-c`; those are
/// recorded as nothing rather than guessed at.
fn shell_touched(session: &Session, event: &Event, command: &str) -> Option<Touched> {
    let start = shell_start(session, event);
    let home = session.env.get("HOME").unwrap_or("");
    let wrote = crate::written::written_files(command, &start, home);
    if !wrote.is_empty() {
        return Some(Touched {
            event_type: "file_edit",
            files: wrote,
        });
    }
    if !crate::written::written_paths(command).is_empty() {
        session.log.step("bash command wrote nothing this can name");
        return None;
    }
    let root = session.dir.to_string_lossy();
    let read = crate::bash_reads::reads(command, &root)?;
    let files = files_read(command, &start, home, &read);
    if files.is_empty() {
        session
            .log
            .step("bash command read nothing of the project this can name");
        return None;
    }
    Some(Touched {
        event_type: "file_read",
        files,
    })
}

/// The operands `bash_reads` named, absolute — from the command's own directory, as `written_files`
/// does — and only the ones that are files now. `*` (a read that names no operand) and a directory
/// operand are no file and are left out.
fn files_read(command: &str, start: &str, home: &str, read: &[String]) -> Vec<String> {
    let code = crate::written::shell_code(command);
    let Some(directory) = crate::written::command_directory(&code, start, home) else {
        return Vec::new();
    };
    read.iter()
        .filter_map(|operand| operand.strip_prefix('+'))
        .map(|operand| crate::written::normal_path(&absolute(operand, &directory, home)))
        .filter(|file| Path::new(file).is_file())
        .collect()
}

/// One operand as a path: an absolute one as it stands, `~` from the home directory, else from where
/// the command runs.
fn absolute(operand: &str, directory: &str, home: &str) -> String {
    if operand.starts_with('/') {
        operand.to_owned()
    } else if let Some(rest) = operand.strip_prefix("~/") {
        format!("{home}/{rest}")
    } else {
        format!("{directory}/{operand}")
    }
}

/// Where the command ran: the payload's `cwd`, else the session's directory.
fn shell_start(session: &Session, event: &Event) -> String {
    if event.cwd.is_empty() {
        session.dir.display().to_string()
    } else {
        event.cwd.clone()
    }
}

/// The file as the project names it, else its absolute path, which `cited_files` leaves out.
fn session_path(session: &Session, file: &str) -> String {
    let asked = placement::Asked {
        env: session.env,
        config: &session.config,
        dir: &session.dir,
        project: &session.project,
        allowance: ALLOWANCE,
    };
    placement::project_path(&asked, file).unwrap_or_else(|_| file.to_owned())
}

fn git_head(dir: &Path) -> String {
    crate::git::run(dir, &["rev-parse", "HEAD"])
        .map(|head| head.trim().to_owned())
        .filter(|head| !head.is_empty())
        .unwrap_or_else(|| "unknown".to_owned())
}

/// One body per event, in the bash hook's key order.
fn bodies_of(own: &Own, event: &Event, occurred_at_ms: u128) -> Vec<String> {
    let session = if event.session_id.is_empty() {
        "anonymous"
    } else {
        &event.session_id
    };
    own.payloads
        .iter()
        .map(|payload| {
            format!(
                r#"{{"session_id":{},"event_type":"{}","occurred_at_ms":{occurred_at_ms},"payload":{payload}}}"#,
                Value::from(session),
                own.event_type
            )
        })
        .collect()
}

/// The bodies another hook filed, each MOVED out before it is read, so two senders on neighbouring
/// calls cannot post one twice: the rename is atomic and exactly one of them gets each file.
fn carried(outbox: &Path, log: &HookLog) -> Vec<String> {
    let taken = outbox.join(format!(".taken-{}", std::process::id()));
    let mut bodies = Vec::new();
    for filed in files_in(outbox) {
        if fs::rename(&filed, &taken).is_err() {
            continue;
        }
        let body = fs::read_to_string(&taken).unwrap_or_default();
        let _ = fs::remove_file(&taken);
        bodies.push(body.trim_end_matches('\n').to_owned());
    }
    if !bodies.is_empty() {
        log.step(&format!(
            "carrying {} body(ies) another hook filed",
            bodies.len()
        ));
    }
    bodies
}

/// The `*.json` files of `dir`, sorted; none when it cannot be read.
fn files_in(dir: &Path) -> Vec<PathBuf> {
    let mut found: Vec<PathBuf> = fs::read_dir(dir)
        .map(|it| it.flatten().map(|e| e.path()).collect())
        .unwrap_or_default();
    found.retain(|p| p.is_file() && p.extension().is_some_and(|e| e == "json"));
    found.sort();
    found
}

/// The bodies written to the spool, one per line, and the copy that sends them.
fn start(session: &Session, program: &Path, agent: &str, bodies: &[String]) {
    let spool = match state::ensure_spool_dir(&session.root) {
        Ok(spool) => spool,
        Err(error) => {
            return session
                .log
                .step(&format!("the spool could not be made: {error}"))
        }
    };
    let file = spool.join(format!("telemetry-bodies.{}", std::process::id()));
    let text: String = bodies.iter().map(|b| format!("{b}\n")).collect();
    if let Err(error) = fs::write(&file, text) {
        return session
            .log
            .step(&format!("the bodies could not be written: {error}"));
    }
    let path = file.display().to_string();
    if let Err(error) = detach::spawn(program, &["--agent", agent, NAME, "--send", &path]) {
        session
            .log
            .step(&format!("the telemetry could not be sent: {error}"));
        let _ = fs::remove_file(&file);
    }
}

fn now_ms() -> u128 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map_or(0, |d| d.as_millis())
}

/// The detached copy: each body POSTed in turn, what Council said kept in the side log.
fn send(env: &Env, args: &[String]) -> i32 {
    let [file] = args else {
        return 2;
    };
    let program = env::current_exe().unwrap_or_default();
    let config = Config::load(env, &config::file_beside(&program));
    let http = Http::new(&config).patient();
    let url = format!("{}/api/v1/telemetry/hook-events", config.api_url);
    let text = fs::read_to_string(file).unwrap_or_default();
    for body in text.lines().filter(|line| !line.is_empty()) {
        let said = post(&http, &config, &url, body);
        crate::side_log::append(env, SIDE_LOG, &said);
    }
    let _ = fs::remove_file(file);
    0
}

/// One body, retried while Council could not take it then; what it last said.
fn post(http: &Http, config: &Config, url: &str, body: &str) -> String {
    let mut attempt = 0;
    loop {
        let answer = http.post_json(url, body, &Budget::unbounded());
        let again = match &answer {
            Ok(a) => matches!(a.status, 429 | 502 | 503 | 504),
            Err(Failure::Unreached(_)) => true,
            Err(Failure::NoTimeLeft | Failure::Transport(_)) => false,
        };
        if !again || attempt >= config.retries {
            return said(&answer);
        }
        attempt += 1;
        std::thread::sleep(config.retry_delay);
    }
}

fn said(answer: &Result<crate::http::Answer, Failure>) -> String {
    match answer {
        Ok(a) if (200..300).contains(&a.status) => a.body.replace(['\n', '\r'], " "),
        Ok(a) => format!("error: {} {}", a.status, a.body.replace(['\n', '\r'], " ")),
        Err(failure) => format!("error: {failure:?}"),
    }
}

//! `context` (before Read, Write, Edit, MultiEdit and a shell command; the agent waits for it): what
//! Council holds about the file a call is about, rendered by mcp-server for this reader, as
//! `context.sh` did. In order:
//!
//! 1. the call is marked for the knowledge-base gate beside it, and its outcome is left on every way
//!    out (`crate::outcome`, CD-4);
//! 2. the call's file — the one the tool names, else the first real project file a shell command
//!    names (`crate::call_file`); plan work and excluded paths get nothing;
//! 3. the project, and the file's path in it (`crate::placement` for a file outside the directory);
//! 4. the reader's window (`crate::window`); a file shown inside the minute, or whose context is
//!    still on its way, is not rendered again (`crate::seen`, `crate::queue`);
//! 5. the branch and trees (`crate::git_facts`), what the reader holds, and the render itself
//!    (`crate::render`, retried as curl retried);
//! 6. a small text goes beside the call, a large one is parked whole for the drain; the ledgers and
//!    the report follow the text (`crate::ledger`), the count is charged (`crate::delivery`).
//!
//! What it does not do: deliver a queued text (the drain does); judge whether the call may go on
//! (the gate does); tell the person anything outside the receipt line its agent shows.

use std::io::{self, Write};
use std::path::{Path, PathBuf};
use std::time::{Duration, Instant};

use super::{context_delivery, kb_gate_place};
use crate::budget::Budget;
use crate::config::{self, Config};
use crate::event::{Event, Inbound, Reply, ToolKind};
use crate::hook::{read_stdin, Hook};
use crate::http::Http;
use crate::log::HookLog;
use crate::outcome::Outcome;
use crate::places::Places;
use crate::project::{self, Project};
use crate::render;
use crate::{delivery, placement, queue, seen, state, window};

const NAME: &str = "context";
/// `hook_budget 34`, inside the 35 s the registration gives it.
pub(crate) const BUDGET: Duration = Duration::from_secs(34);

pub fn run(hook: &Hook, _args: &[String]) -> i32 {
    let log = HookLog::start(NAME, hook.env);
    let payload = read_stdin();
    match hook.read(&payload) {
        Inbound::StepAside(caller) => log.step(&hook.step_aside_line(&caller)),
        Inbound::Event(event) => {
            log.input(&payload);
            answer(hook, &log, &event);
        }
        Inbound::Empty => log.step("no payload"),
    }
    log.end(0);
    0
}

/// One call, as far as it has been read.
pub(super) struct Call<'a> {
    pub(super) hook: &'a Hook<'a>,
    pub(super) log: &'a HookLog,
    pub(super) event: &'a Event,
    pub(super) config: Config,
    pub(super) places: Places,
    pub(super) budget: Budget,
}

fn answer(hook: &Hook, log: &HookLog, event: &Event) {
    let program = std::env::current_exe().unwrap_or_else(|_| PathBuf::from("council-hooks"));
    let call = Call {
        hook,
        log,
        event,
        config: Config::load(hook.env, &config::file_beside(&program)),
        places: Places::resolve(hook.env),
        budget: Budget::from_start(Instant::now(), BUDGET, hook.env),
    };
    let reader = &event.reader;
    let mut outcome = Outcome::begin(
        &call.places.state_root,
        &event.session_id,
        &reader.agent_id,
        &reader.call_id,
    );
    let Some(file) = counted_file(&call) else {
        return;
    };
    let Some(place) = placed(&call, &file, &mut outcome) else {
        return;
    };
    deliver(&call, &place, &mut outcome);
}

/// The call's file when the project's context applies to it.
fn counted_file(call: &Call) -> Option<String> {
    let file = file_of(call);
    if file.is_empty() {
        call.log.step("no file_path found");
        return None;
    }
    let tool = call.event.tool.as_ref();
    let writes = tool.is_some_and(|t| matches!(t.kind, ToolKind::Writes { .. }));
    if crate::plan_work::is_plan_work(writes, &file, &call.event.permission_mode, call.hook.env) {
        let name = tool.map_or("", |t| t.name.as_str());
        call.log
            .step(&format!("plan work ({name}) — no project context for it"));
        return None;
    }
    if crate::exclude::is_excluded(&file, &call.config.exclude) {
        call.log.step(&format!("excluded by pattern: {file}"));
        return None;
    }
    Some(file)
}

/// The file the tool names, else the first real project file its shell command names.
fn file_of(call: &Call) -> String {
    match call.event.tool.as_ref().map(|tool| &tool.kind) {
        Some(ToolKind::Reads { path }) => path.clone(),
        Some(ToolKind::Writes { paths }) => paths.first().cloned().unwrap_or_default(),
        Some(ToolKind::Shell { command }) => {
            let cwd = std::env::current_dir().unwrap_or_default();
            crate::call_file::of_command(command, &call.event.cwd, call.hook.env, &cwd)
        }
        _ => String::new(),
    }
}

/// Where the file is: the project, its path there, and its path as the person knows it.
pub(super) struct Place {
    pub(super) project: Project,
    pub(super) dir: PathBuf,
    pub(super) file: String,
    /// The path in the project the server is asked about.
    pub(super) path: String,
    /// The path as the person knows it — from the checkout, or the file as named.
    pub(super) checkout: String,
}

fn placed(call: &Call, file: &str, outcome: &mut Outcome) -> Option<Place> {
    let dir = project::hook_dir(call.hook.env, &call.event.cwd);
    let Some(project) = find_project(call, &dir) else {
        call.log
            .step(&format!("no project_id for {}", project_name(call, &dir)));
        return None;
    };
    let inside = inside_of(file, &dir);
    let checkout = inside.clone().unwrap_or_else(|| file.to_owned());
    outcome.place(&checkout);
    let path = if inside.is_none() && crate::path_text::is_absolute(file) {
        outside_path(call, file, &project, &dir)?
    } else {
        project
            .repo_prefix
            .as_deref()
            .map_or_else(|| checkout.clone(), |p| format!("{p}/{checkout}"))
    };
    call.log
        .step(&format!("file={path} project={}", project.id));
    let file = file.to_owned();
    Some(Place {
        project,
        dir,
        file,
        path,
        checkout,
    })
}

/// The file's path below the hook's directory, `/` between its segments; None when it is not below.
fn inside_of(file: &str, dir: &Path) -> Option<String> {
    Path::new(file)
        .strip_prefix(dir)
        .ok()
        .filter(|rel| !rel.as_os_str().is_empty())
        .map(|rel| crate::path_text::forward(&rel.to_string_lossy()))
}

/// A file outside the hook's directory, placed by what git knows — or why it is not the project's.
fn outside_path(call: &Call, file: &str, project: &Project, dir: &Path) -> Option<String> {
    let facts = placement::file_facts(Path::new(file), dir);
    let prefix = project.repo_prefix.as_deref();
    placement::place(&facts, prefix, || repositories(call, project, dir))
        .map_err(|why| call.log.step(&format!("no context for {file}: {why}")))
        .ok()
}

fn find_project(call: &Call, dir: &Path) -> Option<Project> {
    let http = Http::new(&call.config);
    let ask = project::Ask {
        env: call.hook.env,
        config: &call.config,
        state_root: &call.places.state_root,
        http: &http,
        budget: &call.budget,
        log: call.log,
    };
    project::resolve(&ask, dir)
}

pub(super) fn project_name(call: &Call, dir: &Path) -> String {
    call.hook.env.get("AI_COUNCIL_PROJECT_NAME").map_or_else(
        || {
            dir.file_name()
                .map(|n| n.to_string_lossy().into_owned())
                .unwrap_or_default()
        },
        str::to_owned,
    )
}

fn repositories(call: &Call, project: &Project, dir: &Path) -> Option<Vec<(String, String)>> {
    let asked = placement::Asked {
        env: call.hook.env,
        config: &call.config,
        dir,
        project,
        allowance: BUDGET,
    };
    placement::project_repositories(&asked)
}

/// The reader's state, once its window is known.
pub(super) struct Reader {
    pub(super) session_dir: PathBuf,
    pub(super) agent_dir: PathBuf,
    pub(super) window: PathBuf,
    pub(super) item: String,
    pub(super) key: String,
    pub(super) gate_marker: Option<String>,
    /// The path the server is asked about, as the stand-in for a parked text names it.
    pub(super) path: String,
}

fn deliver(call: &Call, place: &Place, outcome: &mut Outcome) {
    let Some(reader) = reader_of(call, place) else {
        return;
    };
    if already_given(call, place, &reader, outcome) {
        return;
    }
    if call.config.token.is_none() {
        call.log.step("no auth token");
        return outcome.set("failed", "", "this machine holds no Council API token");
    }
    let Some(answer) = context_delivery::rendered_for_channel(call, place, &reader, outcome) else {
        return;
    };
    let facts = render::delivery_facts(&answer.0);
    if facts.spent {
        if let Some(notice) = delivery::announce_spent(&reader.session_dir) {
            emit(call, &Reply::text(notice.to_owned()));
        }
        call.log
            .step("session context-delivery total spent — file context not sent");
        return outcome.set("withheld", "", "");
    }
    context_delivery::hand_over(call, &reader, &answer.1, facts.counts, outcome);
}

fn reader_of(call: &Call, place: &Place) -> Option<Reader> {
    let root = &call.places.state_root;
    let (session, agent) = (&call.event.session_id, &call.event.reader.agent_id);
    let session_dir = state::ensure_session_dir(root, session).ok()?;
    let agent_dir = window::agent_dir(root, session, agent)?;
    let transcript = window::agent_transcript(&call.event.reader.transcript, agent);
    let own = window::Transcript {
        path: &transcript,
        mark: call.hook.compaction(),
    };
    let window = window::window_dir(root, session, agent, own)?;
    let key = seen::key(&place.project.id, &place.path);
    let (item, path) = (format!("context-{key}"), place.path.clone());
    let gate_marker = (!crate::path_text::is_absolute(&place.checkout)).then(|| {
        kb_gate_place::marker_name(
            &place.project.id,
            &kb_gate_place::territory_of(&place.checkout),
        )
    });
    Some(Reader {
        session_dir,
        agent_dir,
        window,
        item,
        key,
        gate_marker,
        path,
    })
}

/// Shown inside the minute, or a copy still on its way: not rendered again.
fn already_given(call: &Call, place: &Place, reader: &Reader, outcome: &mut Outcome) -> bool {
    let root = &call.places.state_root;
    let (session, agent) = (&call.event.session_id, &call.event.reader.agent_id);
    let on_its_way = || queue::on_its_way(root, session, agent, &reader.item);
    if seen::recently(&reader.window, &reader.key) {
        call.log
            .step(&format!("dedup skip for file={}", place.path));
        let kind = if on_its_way() { "on_its_way" } else { "recent" };
        let item = if kind == "on_its_way" {
            reader.item.as_str()
        } else {
            ""
        };
        outcome.set(kind, item, "");
        return true;
    }
    if on_its_way() {
        let path = &place.path;
        call.log.step(&format!(
            "dedup skip for file={path}: a copy of its context is still on its way to this reader"
        ));
        outcome.set("on_its_way", &reader.item, "");
        return true;
    }
    false
}

pub(super) fn emit(call: &Call, reply: &Reply) {
    let Some(answer) = call.hook.render(&call.event.name, reply) else {
        return;
    };
    call.log.output(&reply.context, reply.said.as_deref());
    let _ = io::stdout().write_all(answer.as_bytes());
}

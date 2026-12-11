//! `recall-trigger` (before a tool that acts, awaited): remind an agent of what the base knows about
//! the subject IT IS NAMING — the identifiers it used in its own words a threshold of times, which
//! no entry it has met answers. `recall-trigger.sh` (bash@e51b74dd) ported rule for rule (HK-3.2):
//! the counting is `recall_count`, the tally `recall_state`, the question and the line
//! `recall_trigger_ask`.
//!
//! What it does not do — read before trusting it: bridge a vocabulary gap (it fires only on words
//! the agent already uses); see a term that arrived from outside and was not yet said; tell
//! thinking about a subject from quoting a colleague about it; count the current message on about a
//! third of calls (the client writes it after the hook). It is a nudge, not a gate: every failure
//! ends in silence. The measurements behind each of these are in the bash hook's header and in
//! `knowledge/changelog/f05e9075fc144fa7858a961a9fd1489d`.

use std::path::{Path, PathBuf};
use std::time::{Duration, Instant};

use crate::budget::Budget;
use crate::config::{self, Config};
use crate::event::{Event, Inbound};
use crate::hook::{read_stdin, Hook};
use crate::http::Http;
use crate::log::HookLog;
use crate::places::Places;
use crate::project::{self, Project};
use crate::recall_count::branch_words;
use crate::recall_state::{self, Files, Settings};
use crate::transcript::{Mark, OwnWords};
use crate::window;

const NAME: &str = "recall-trigger";
/// `hook_budget 9`, inside the 10 s the registration gives it.
pub(crate) const BUDGET: Duration = Duration::from_secs(9);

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
    pub(super) http: Http,
    pub(super) budget: Budget,
}

fn answer(hook: &Hook, log: &HookLog, event: &Event) {
    let Some(transcript) = own_transcript(event) else {
        return log.step("no session transcript — silent");
    };
    let Some(form) = record_form(hook) else {
        return log.step("no reader of this agent's own words in its record — silent");
    };
    let program = std::env::current_exe().unwrap_or_else(|_| PathBuf::from("council-hooks"));
    let config = Config::load(hook.env, &config::file_beside(&program));
    let call = Call {
        hook,
        log,
        event,
        http: Http::new(&config),
        config,
        budget: Budget::from_start(Instant::now(), BUDGET, hook.env),
    };
    let places = Places::resolve(hook.env);
    let dir = project::hook_dir(hook.env, &event.cwd);
    let Some(project) = resolved(&call, &places, &dir) else {
        return log.step("no project_id — silent");
    };
    let Some(state_dir) = window::agent_dir(
        &places.state_root,
        &event.session_id,
        &event.reader.agent_id,
    ) else {
        return log.step("no state directory for this agent — silent");
    };
    let _ = std::fs::create_dir_all(&state_dir);
    read_on(&call, (&project, &state_dir, &dir), (&transcript, form));
}

/// How the agent's record marks a compaction and says what the agent itself said.
type RecordForm = (Mark, OwnWords);

/// The agent's record form, when it reads the agent's own words.
fn record_form(hook: &Hook) -> Option<RecordForm> {
    let form = hook.transcript()?;
    Some((form.compaction, form.own_words?))
}

/// The transcript of the agent this call speaks to — a subagent's own, not its parent's.
fn own_transcript(event: &Event) -> Option<PathBuf> {
    let path = window::agent_transcript(&event.reader.transcript, &event.reader.agent_id);
    let path = PathBuf::from(path);
    (!event.session_id.is_empty() && path.is_file()).then_some(path)
}

fn resolved(call: &Call, places: &Places, dir: &Path) -> Option<Project> {
    let ask = project::Ask {
        env: call.hook.env,
        config: &call.config,
        state_root: &places.state_root,
        http: &call.http,
        budget: &call.budget,
        log: call.log,
    };
    project::resolve(&ask, dir)
}

/// The settings gate, the no-growth skip, the engine, then the question.
fn read_on(
    call: &Call,
    (project, state_dir, dir): (&Project, &Path, &Path),
    (transcript, form): (&Path, RecordForm),
) {
    let enabled = env_or(call, "AI_COUNCIL_RECALL_ENABLED", || {
        call.config.value("recall_enabled", "true")
    });
    if enabled != "true" {
        return call.log.step(&format!(
            "recall disabled (AI_COUNCIL_RECALL_ENABLED={enabled})"
        ));
    }
    let threshold = env_or(call, "AI_COUNCIL_RECALL_THRESHOLD", || {
        call.config.value("recall_threshold", "5")
    });
    let files = Files::of(state_dir, &project.id);
    if unchanged(&files, transcript) {
        return call.log.step("transcript unchanged — nothing new to read");
    }
    let settings = settings(call, (&threshold, dir), form);
    let Some(reading) = recall_state::read(transcript, &files, &settings) else {
        return call.log.step("the transcript could not be read — silent");
    };
    if reading.candidates.is_empty() {
        return call.log.step(&format!("nothing at threshold {threshold}"));
    }
    super::recall_trigger_ask::offer(call, (project, &files, state_dir, dir), &reading);
}

fn settings(call: &Call, (threshold, dir): (&str, &Path), form: RecordForm) -> Settings {
    Settings {
        threshold: at_least_one(threshold, 10),
        met_window: at_least_one(
            call.hook.env.get("RECALL_MET_WINDOW").unwrap_or_default(),
            50,
        ) as i64,
        version: env!("COUNCIL_RECALL_CODE").to_owned(),
        branch: branch_words(&work_branch(dir)),
        compaction: form.0,
        own_words: form.1,
    }
}

/// The variable, else what `config` reads — `${VAR:-$(hook_config_value …)}`. The key is named
/// at the call site (`config.value("<key>", …)`), where the gate of declared keys reads it.
fn env_or(call: &Call, variable: &str, config: impl FnOnce() -> String) -> String {
    call.hook
        .env
        .get(variable)
        .map_or_else(config, str::to_owned)
}

/// `max(1, int(text or fallback))`, and `fallback` for text that is not a number.
fn at_least_one(text: &str, fallback: u64) -> u64 {
    if text.is_empty() {
        return fallback;
    }
    text.trim()
        .parse::<i64>()
        .map_or(fallback, |n| n.max(1).unsigned_abs())
}

/// The transcript has not grown since the last pass: `recall-pos` holds its size, and it is not 0.
fn unchanged(files: &Files, transcript: &Path) -> bool {
    let Ok(before) = std::fs::read_to_string(&files.pos) else {
        return false;
    };
    let now = std::fs::metadata(transcript)
        .map(|m| m.len().to_string())
        .unwrap_or_default();
    !before.is_empty() && before == now && before != "0"
}

/// The branch the work is on, from `.git/HEAD` with no process: an address the agent repeats,
/// never a subject. A detached or unreadable HEAD gives none.
fn work_branch(dir: &Path) -> String {
    let head = std::fs::read_to_string(dir.join(".git/HEAD")).unwrap_or_default();
    head.lines()
        .filter_map(|line| line.strip_prefix("ref: refs/heads/"))
        .collect::<Vec<_>>()
        .join("\n")
}

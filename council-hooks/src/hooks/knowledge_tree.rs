//! `knowledge-tree` (after a knowledge-writing MCP tool, fire-and-forget): tell Council what the
//! writer's working tree held when the entries were written (R-KR-55, ADR-195 amendment 2026-10-08).
//!
//! An entry written while the work it describes is not committed reads, against its line, as a
//! claim the code contradicts. Only the writer's tree knows: the hook sees the write's answer — so
//! it knows which texts the write PRODUCED (`<knowledge_stored|updated fqn=…>`, never a neighbour
//! the answer mentions; the tag's `revision=` when the edit was recorded as a revision of the
//! writer's branch, ADR-233) — finds the project, and hands the reading to a detached copy of itself:
//! `council-hooks --agent <id> knowledge-tree --send <cwd> <project> <fqn>…` reads the tree
//! (`crate::tree`) and POSTs `{"fqns", "tree"}` to `/api/v1/projects/<project>/knowledge-tree`,
//! appending what Council answered to the side log `ai-council-knowledge-tree-hook.log`.
//!
//! What it does not do: wait for the reading — the hook exits as soon as the copy is started, and an
//! entry whose reading never arrives carries no mark, as every entry written before this; read an
//! answer the agent's adapter does not hand over (`ToolCall::result` is "" there), which names no
//! entry and so sends nothing.

use std::env;
use std::path::{Path, PathBuf};
use std::time::Duration;

use serde_json::{json, Value};

use crate::budget::Budget;
use crate::config::{self, Config};
use crate::detach;
use crate::env::Env;
use crate::event::{Event, Inbound};
use crate::hook::{read_stdin, Hook};
use crate::http::Http;
use crate::log::HookLog;
use crate::places::Places;
use crate::project;
use crate::state;
use crate::tree;

const NAME: &str = "knowledge-tree";
/// The entries one write may name — `graph_service.domain.uncommitted.MAX_ENTRIES_PER_READING`.
pub const MAX_ENTRIES: usize = 100;
/// The hook's own time, as its registration's timeout gives it.
const ALLOWANCE: Duration = Duration::from_secs(5);
/// One question to Council from the detached copy: the default branch, the reading itself.
const SEND_FOR: Duration = Duration::from_secs(8);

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

fn hand_off(hook: &Hook, log: &HookLog, event: &Event) {
    let places = Places::resolve(hook.env);
    if !session_ready(&places, event, log) {
        return;
    }
    let fqns = entries_of(event);
    if fqns.is_empty() {
        return log.step("the answer names no entry the write produced");
    }
    let program = env::current_exe().unwrap_or_else(|_| PathBuf::from("council-hooks"));
    let config = Config::load(hook.env, &config::file_beside(&program));
    let project_dir = project::hook_dir(hook.env, &event.cwd);
    let Some(project) = project::find(hook.env, &config, log, &project_dir, ALLOWANCE) else {
        return log.step("project not resolved, cannot record the tree");
    };
    if config.token.is_none() {
        return log.step("no auth token, skipping the tree reading");
    }
    let cwd = if event.cwd.is_empty() {
        project_dir
    } else {
        PathBuf::from(&event.cwd)
    };
    let reading = Reading {
        cwd: cwd.display().to_string(),
        project: project.id,
        fqns,
    };
    start_reading(&program, &hook.agent.id, &reading, log);
}

/// A session id to key the reading by, and the session's directory, as `hook_session_dir` made it
/// for the payload the bash hook parked there.
fn session_ready(places: &Places, event: &Event, log: &HookLog) -> bool {
    if event.session_id.is_empty() {
        log.step("no session id in the payload, nothing to key the reading by");
        return false;
    }
    if state::ensure_session_dir(&places.state_root, &event.session_id).is_err() {
        log.step("could not write the payload under the session directory");
        return false;
    }
    true
}

/// What the detached copy is told to read and where to send it.
struct Reading {
    cwd: String,
    project: String,
    fqns: Vec<String>,
}

fn start_reading(program: &Path, agent: &str, reading: &Reading, log: &HookLog) {
    log.step(&format!(
        "recording the tree at {} for: {}",
        reading.cwd,
        reading.fqns.join(" ")
    ));
    let mut args = vec![
        "--agent",
        agent,
        NAME,
        "--send",
        &reading.cwd,
        &reading.project,
    ];
    args.extend(reading.fqns.iter().map(String::as_str));
    if let Err(error) = detach::spawn(program, &args) {
        log.step(&format!("the reading could not be started: {error}"));
    }
}

/// The entries the event's tool produced, when the tool is one of Council's knowledge writes.
fn entries_of(event: &Event) -> Vec<String> {
    let written = event
        .tool
        .as_ref()
        .filter(|tool| is_knowledge_write(&tool.name));
    written.map_or_else(Vec::new, |tool| written_entries(&tool.result))
}

/// Council's knowledge writes, whatever the agent calls them: its MCP server's name (`ai-council`,
/// `ai_council`) in the tool's name, which ends with the write — `mcp__ai-council__store_knowledge`
/// (Claude Code, Qwen), `mcp__ai_council__…` (Codex), `mcp_ai-council_…` (Gemini), `ai-council__…`
/// (Grok), `ai-council_…` (opencode), all recorded live. A plugin that hands over every tool (opencode,
/// pi) relies on this: a shell whose output names an entry is not a write of it.
pub fn is_knowledge_write(name: &str) -> bool {
    const WRITES: [&str; 4] = [
        "store_knowledge",
        "update_knowledge",
        "batch_store_knowledge",
        "store_knowledge_files",
    ];
    crate::council_tools::bare(name).is_some_and(|tool| WRITES.contains(&tool))
}

/// The addresses of the texts a write produced, in the order its answer names them, each once, at most
/// `MAX_ENTRIES`: the tags `<knowledge_stored fqn=…>` and `<knowledge_updated fqn=…>` in the
/// answer's texts (`texts_of`), whatever envelope each agent wraps Council's answer in. A tag that
/// also names `revision=` was recorded as a revision of the writer's branch (ADR-233): the reading
/// belongs to that text, not to the entry's head, so its address is sent.
pub fn written_entries(answer: &str) -> Vec<String> {
    let mut found: Vec<String> = Vec::new();
    for text in texts_of(answer) {
        for fqn in tagged(&text) {
            if !found.contains(&fqn) {
                found.push(fqn);
            }
        }
    }
    found.truncate(MAX_ENTRIES);
    found
}

/// The first text an answer names in any tag — `<knowledge_stored|updated|merged fqn=…>` — read
/// through the same envelopes as `written_entries`: the tag's `revision=` when it names one (the write
/// was recorded as a revision of the writer's branch, ADR-233), else its `fqn=`.
pub fn first_text(answer: &str) -> Option<String> {
    texts_of(answer).iter().find_map(|text| {
        let at = text.find("fqn=")?;
        text_of_tag(&text[at + "fqn=".len()..])
    })
}

/// The texts an answer carries: the answer itself when it is not JSON, else every string in it.
/// Claude Code hands `{"result": …}`, Codex the MCP result object (`content`,
/// `structuredContent.result`), Qwen Code `llmContent` blocks whose text is the envelope again as JSON
/// text — a string whose quotes `quoted` reads past (all recorded, `tests/payloads/*/after-*.json`).
/// Read as one text instead, that envelope is quoted twice over and names nothing.
fn texts_of(answer: &str) -> Vec<String> {
    let mut texts = Vec::new();
    match serde_json::from_str::<Value>(answer) {
        Ok(doc) if doc.is_object() || doc.is_array() => strings_in(&doc, &mut texts),
        _ => texts.push(answer.to_owned()),
    }
    texts
}

fn strings_in(value: &Value, texts: &mut Vec<String>) {
    match value {
        Value::String(text) => texts.push(text.clone()),
        Value::Array(items) => items.iter().for_each(|item| strings_in(item, texts)),
        Value::Object(fields) => fields.values().for_each(|field| strings_in(field, texts)),
        _ => {}
    }
}

/// The text each written-entry tag in one text names, in order: its `revision=` when it has one, else
/// its `fqn=`. Only the tag's own attributes are read — up to its `>`, which an attribute value cannot
/// hold (Council escapes it).
fn tagged(text: &str) -> Vec<String> {
    let mut found = Vec::new();
    let mut rest = text;
    while let Some(at) = rest.find("<knowledge_") {
        rest = &rest[at + "<knowledge_".len()..];
        let Some(after) = rest
            .strip_prefix("stored fqn=")
            .or_else(|| rest.strip_prefix("updated fqn="))
        else {
            continue;
        };
        found.extend(text_of_tag(after));
    }
    found
}

/// The text a tag names, read from just after its `fqn=`: its `revision=` when the tag has one, else the
/// `fqn=` value. Only the tag's own attributes are read — up to its `>`, which an attribute value cannot
/// hold (Council escapes it).
fn text_of_tag(after_fqn: &str) -> Option<String> {
    const REVISION: &str = " revision=";
    let tag = &after_fqn[..after_fqn.find('>').unwrap_or(after_fqn.len())];
    tag.find(REVISION)
        .and_then(|at| quoted(&tag[at + REVISION.len()..]))
        .or_else(|| quoted(after_fqn))
}

/// The value after `fqn=`: an optional backslash, a quote, then everything up to a quote or a
/// backslash — at least one character.
fn quoted(after: &str) -> Option<String> {
    let after = after.strip_prefix('\\').unwrap_or(after);
    let value = after.strip_prefix('"')?;
    let end = value.find(['"', '\\'])?;
    (end > 0).then(|| value[..end].to_owned())
}

/// The detached copy: read the tree, POST the reading, write Council's answer to the side log.
fn send(env: &Env, args: &[String]) -> i32 {
    let [cwd, project, fqns @ ..] = args else {
        return 2;
    };
    let program = env::current_exe().unwrap_or_default();
    let config = Config::load(env, &config::file_beside(&program));
    let http = Http::new(&config).patient();
    let fqns: Vec<&str> = fqns.iter().take(MAX_ENTRIES).map(String::as_str).collect();
    let project_url = format!("{}/api/v1/projects/{project}", config.api_url);
    let body =
        json!({"fqns": fqns, "tree": tree_of(&http, Path::new(cwd), &project_url)}).to_string();
    let url = format!("{project_url}/knowledge-tree");
    let code = match http.post_json_within(&url, &body, &Budget::unbounded(), SEND_FOR) {
        Ok(answer) => answer.status.to_string(),
        Err(_) => "000".to_owned(),
    };
    crate::side_log::append(
        env,
        NAME,
        &format!("recorded {}: http={code}", fqns.join(" ")),
    );
    0
}

/// The tree at `cwd`, and — when it was read — whether HEAD was ahead of the project's default branch.
fn tree_of(http: &Http, cwd: &Path, project_url: &str) -> Value {
    let mut reading = tree::read(cwd);
    if reading["state"] == "read" {
        let root = reading["root"].as_str().unwrap_or("").to_owned();
        let default = tree::default_branch_of(&root, &repositories(http, project_url));
        let head = reading["head"].as_str().unwrap_or("").to_owned();
        reading["head_ahead"] = tree::head_ahead(cwd, &head, &default);
    }
    reading
}

/// The project's repositories as Council lists them; none when it cannot be asked.
fn repositories(http: &Http, project_url: &str) -> Vec<Value> {
    let Ok(answer) = http.get_within(project_url, &Budget::unbounded(), crate::git::TIMEOUT) else {
        return Vec::new();
    };
    let doc: Value = serde_json::from_str(&answer.body).unwrap_or(Value::Null);
    doc["repositories"]
        .as_array()
        .map(|rows| rows.iter().filter(|r| r.is_object()).cloned().collect())
        .unwrap_or_default()
}

//! The second half of `recall-trigger` (`super::recall_trigger`): ask the base about each candidate,
//! and say nothing unless it answers with an entry the session has not met.
//!
//! Per candidate one `GET /api/v1/projects/<id>/knowledge-similar` with the agent's own spelling as
//! `q` and as `must_mention` (the base's right to say nothing), `bar=relevance` by name (the gateway
//! reads it on the scale of the model that answers) and `limit` as how deep to look. The top result
//! is the line; an entry met inside the window is a repetition, and the term is filed as tried; so
//! is a term the base answered nothing about. A failed transport files nothing — an unreachable base
//! says nothing about the term.
//!
//! The question is asked from the line the session's tree is on (ADR-233, BR-4.5b): the tree's
//! `branch` and `base` — `merge-base(HEAD, <Council's default branch>)` — measured once per call as the
//! context hook measures a file's, so the base never offers an entry of a branch the session cannot
//! see. A session outside any tree states no line, and the gateway reads it as it always has.
//!
//! What it does not do: post the trace it leaves in Council. The body goes to the agent's
//! `hook-event-outbox`, and the fire-and-forget telemetry hook ships it (ADR-205): this hook is
//! awaited, a POST would sit on the agent's turn. The body names the entries, how often the agent
//! used the words and how many hints went out — never the term, which is the agent's own text.

use std::fs::{self, OpenOptions};
use std::io::{self, Write};
use std::path::Path;

use serde_json::{json, Value};

use super::recall_trigger::Call;
use crate::event::Reply;
use crate::project::{self, Project};
use crate::recall_state::{Candidate, Files, Reading};
use crate::{git_facts, placement, queue, reader_base};

/// What the hint files in Council when one goes out (`tests/unit/test_hook_event_contract`).
pub const EVENT_TYPE: &str = "knowledge_recalled";

/// The hints given on this call, and what their trace carries.
#[derive(Default)]
struct Hints {
    lines: String,
    recalled: Vec<String>,
    uses: u64,
}

/// What a question about one term came back with.
enum Found {
    Entry { title: String, fqn: String },
    Nothing,
    Unreached,
}

pub(super) fn offer(
    call: &Call,
    (project, files, state_dir, dir): (&Project, &Files, &Path, &Path),
    reading: &Reading,
) {
    let recent = reading.recent.join("\t");
    let line = line_of(call, project, dir);
    let mut hints = Hints::default();
    for candidate in &reading.candidates {
        match ask(call, (&project.id, &line), candidate) {
            Found::Unreached => {}
            Found::Nothing => tried(files, candidate, reading.turn),
            Found::Entry { fqn, .. } if !fqn.is_empty() && recent.contains(&fqn) => {
                call.log.step(&format!("skip: session already met {fqn}"));
                tried(files, candidate, reading.turn);
            }
            Found::Entry { title, fqn } => {
                hint(&mut hints, (files, &project.id), candidate, (&title, &fqn))
            }
        }
    }
    if hints.lines.is_empty() {
        return call.log.step("nothing recorded about the candidates");
    }
    emit(call, state_dir, &hints.lines);
    call.log.step(&format!(
        "delivered recall for: {}",
        candidates_line(reading)
    ));
    file_trace(call, (&project.id, state_dir), &hints);
}

/// Where the session's tree `dir` stands: its branch and its base, "" each when unmeasured.
struct Line {
    branch: String,
    base: String,
}

fn line_of(call: &Call, project: &Project, dir: &Path) -> Line {
    let facts = git_facts::of_dir(dir).unwrap_or_else(|refusal| {
        call.log.step(&format!("branch not measured: {refusal}"));
        git_facts::Facts::default()
    });
    let base = reader_base::measured(&facts.root, || {
        placement::project_default_branches(&placement::Asked {
            env: call.hook.env,
            config: &call.config,
            dir,
            project,
            allowance: reader_base::DEFAULTS_FOR,
        })
    });
    Line {
        branch: facts.branch,
        base,
    }
}

fn ask(call: &Call, (project_id, line): (&str, &Line), candidate: &Candidate) -> Found {
    let depth = call
        .hook
        .env
        .get("AI_COUNCIL_RECALL_DEPTH")
        .map_or_else(|| call.config.value("recall_depth", "5"), str::to_owned);
    let spelled = candidate.spelling.as_str();
    let query = project::query_string(&[
        ("q", spelled),
        ("limit", &depth),
        ("bar", "relevance"),
        ("must_mention", spelled),
        ("branch", &line.branch),
        ("base", &line.base),
    ]);
    let url = format!(
        "{}/api/v1/projects/{project_id}/knowledge-similar?{query}",
        call.config.api_url
    );
    match call.http.get_retrying(&url, &call.budget) {
        Ok(answer) if (200..300).contains(&answer.status) && !answer.body.is_empty() => {
            top_of(&answer.body)
        }
        _ => Found::Unreached,
    }
}

/// The top result's title and short address; `Nothing` for an answer with none.
fn top_of(body: &str) -> Found {
    let doc: Value = serde_json::from_str(body).unwrap_or(Value::Null);
    let Some(top) = doc
        .get("results")
        .and_then(Value::as_array)
        .and_then(|r| r.first())
    else {
        return Found::Nothing;
    };
    let text = |key: &str| top.get(key).map(python_str).unwrap_or_default();
    let title = text("title").trim().to_owned();
    let fqn = text("fqn");
    let fqn = fqn
        .split_once("::")
        .map_or(fqn.as_str(), |(_, rest)| rest)
        .to_owned();
    if title.is_empty() {
        return Found::Nothing;
    }
    Found::Entry { title, fqn }
}

/// `str(x or "")` for the shapes an answer carries.
fn python_str(value: &Value) -> String {
    match value {
        Value::String(s) => s.clone(),
        Value::Null | Value::Bool(false) => String::new(),
        Value::Number(n) if n.as_f64() == Some(0.0) => String::new(),
        other => other.to_string(),
    }
}

fn hint(
    hints: &mut Hints,
    (files, project_id): (&Files, &str),
    candidate: &Candidate,
    (title, fqn): (&str, &str),
) {
    hints.lines.push_str(&format!(
        "  [Recall] You have used \"{}\" {} times in your own reasoning. The knowledge base has: \"{title}\" — read it with get_knowledge(\"{fqn}\")\n",
        candidate.spelling, candidate.uses
    ));
    append(&files.shown, &format!("{}\n", candidate.key));
    hints.recalled.push(format!("{project_id}::{fqn}"));
    hints.uses += candidate.uses;
}

fn tried(files: &Files, candidate: &Candidate, turn: i64) {
    append(
        &files.tried,
        &format!("{}\t{turn}\t{}\n", candidate.key, candidate.uses),
    );
}

fn append(path: &Path, line: &str) {
    if let Ok(mut file) = OpenOptions::new().create(true).append(true).open(path) {
        let _ = file.write_all(line.as_bytes());
    }
}

fn candidates_line(reading: &Reading) -> String {
    let pairs: Vec<String> = reading
        .candidates
        .iter()
        .map(|c| format!("{}:{}:{}", c.key, c.uses, c.spelling))
        .collect();
    pairs.join("\t")
}

/// The hints beside the call — or, where the agent hands its model nothing said there and a drain
/// hands its queue over, queued for the refusal of the next call (`queue::instead_of_beside`).
fn emit(call: &Call, state_dir: &Path, lines: &str) {
    if let Some(queue) = queue::instead_of_beside(call.hook.channels(), state_dir) {
        let item = format!("recall-{}-{}", now_ms(), std::process::id());
        if queue::put(&queue, &item, lines) {
            return call.log.step(&format!(
                "recall queued for the drain -> {}",
                queue.join(&item).display()
            ));
        }
        call.log
            .step("recall could not be queued — said beside the call, which may reach nothing");
    }
    let reply = Reply::text(lines.to_owned());
    let Some(answer) = call.hook.render(&call.event.name, &reply) else {
        return;
    };
    call.log.output(&reply.context, reply.said.as_deref());
    let _ = io::stdout().write_all(answer.as_bytes());
}

fn now_ms() -> u128 {
    std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map_or(0, |d| d.as_millis())
}

/// The trace in Council, filed for the telemetry hook: written under a temporary name and renamed,
/// so a sender never reads half a body.
fn file_trace(call: &Call, (project_id, state_dir): (&str, &Path), hints: &Hints) {
    let now_ms = now_ms();
    let outbox = state_dir.join(crate::state::EVENT_OUTBOX);
    let body = json!({
        "session_id": call.event.session_id,
        "event_type": EVENT_TYPE,
        "occurred_at_ms": now_ms,
        "payload": {"project_id": project_id, "recalled": hints.recalled.join(","),
                    "uses": hints.uses.to_string(), "hints": hints.recalled.len().to_string()},
    });
    let file = outbox.join(format!("recall-{}-{now_ms}.json", std::process::id()));
    let part = file.with_extension("json.part");
    let filed = fs::create_dir_all(&outbox).is_ok()
        && fs::write(&part, body.to_string()).is_ok()
        && fs::rename(&part, &file).is_ok();
    if filed {
        call.log.step(&format!(
            "recall filed for telemetry: hints={} uses={}",
            hints.recalled.len(),
            hints.uses
        ));
    } else {
        let _ = fs::remove_file(&part);
        call.log
            .step("recall could not be filed for telemetry — the hint still went out");
    }
}

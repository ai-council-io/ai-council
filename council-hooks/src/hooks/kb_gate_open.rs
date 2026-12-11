//! Steps 5 to 7 of `super::kb_gate`: the person's waiver, a subagent that has no knowledge-base
//! tools, and what the context hook beside this one delivered about the place on THIS call (CD-4,
//! `knowledge/note/2595e21878294852b6f1874aeefa2995`) — an answer that reached the agent opens the
//! place as a knowledge call would.
//!
//! The two hooks run in PARALLEL, so the outcome is waited for (`hook_context_outcome_await`): its
//! `.running` mark within 300 ms, then the outcome for what the budget leaves; it is consumed.
//!
//! What it does not do: open on an outcome about another place; yield to the queue's drain before
//! it SEES the drain record what it hands over on this call (ADR-205).

use std::fs;
use std::path::{Path, PathBuf};
use std::time::Duration;

use super::kb_gate::{dirs, or, Call, KB_TOOLS};
use super::kb_gate_place::{marker, or_window, territory_of, Place};
use crate::agent_tools::Subagent;
use crate::event::{Reply, ToolKind};
use crate::outcome::outcome_dir;
use crate::project::Project;
use crate::refusal::Debtor;
use crate::window;

/// What the context hook did about this call's place: `kind␟item␟place␟detail`.
#[derive(Default)]
pub(super) struct Delivery {
    pub(super) kind: String,
    pub(super) item: String,
    pub(super) path: String,
    pub(super) detail: String,
}

/// Open, or still shut with what was delivered (an `inline` answer to a write is both: the place
/// opens, and the call is refused once with the answer beside the refusal).
pub(super) enum Gate {
    Open,
    Shut(Delivery),
}

pub(super) fn opens(call: &Call, project: &Project, place: &Place) -> Gate {
    if waived(call) {
        call.log.step(
            "KB-first gate waived by the user for this session (/council-without-kb) — allow",
        );
        return Gate::Open;
    }
    if without_tools(call, project, place) {
        return Gate::Open;
    }
    delivered(call, project, place)
}

fn waived(call: &Call) -> bool {
    let session = &call.event.reader.transcript;
    !session.is_empty()
        && Path::new(session).is_file()
        && (call.gate.waived)(Path::new(session), &KB_TOOLS)
}

fn without_tools(call: &Call, project: &Project, place: &Place) -> bool {
    let reader = &call.event.reader;
    if reader.agent_id.is_empty() {
        return false;
    }
    let (has, why) = tools_of(call, place);
    if has != "no" {
        return false;
    }
    let kind = if reader.agent_type.is_empty() {
        "?"
    } else {
        &reader.agent_type
    };
    call.log
        .step(&format!("agent {kind} has no KB tools ({why}) — allow"));
    note_once(call, project, place, &why);
    true
}

fn tools_of(call: &Call, place: &Place) -> (String, String) {
    let cwd = std::env::current_dir().unwrap_or_default();
    let agent = Subagent {
        env: call.hook.env,
        transcript: &place.transcript,
        agent_type: &call.event.reader.agent_type,
        project_dir: &call.project_dir,
        cwd: &cwd,
    };
    (call.gate.subagent)(&agent, &KB_TOOLS.join("|"))
}

/// The agent is told once per window why nothing stops it; with no window, every time.
fn note_once(call: &Call, project: &Project, place: &Place, why: &str) {
    let (_, window) = dirs(call, place);
    let noted = window.map(|w| w.join(format!("kb-no-tools-noted-{}", project.id)));
    if noted.as_ref().is_some_and(|n| n.exists()) {
        return;
    }
    if let Some(noted) = &noted {
        let _ = fs::write(noted, "");
    }
    emit(call, &no_tools_note(why));
}

fn no_tools_note(why: &str) -> String {
    let why = if why.is_empty() {
        "it was not given them"
    } else {
        why
    };
    format!(
        "AI Council: this project's rule is to consult its knowledge base before reading or \
         editing its code, and this agent has no knowledge-base tools — {why}. The KB-first \
         gate is therefore not refusing your calls. Work from what your caller gave you, and \
         say in your answer that you did not consult the knowledge base, so the caller can \
         check what it holds before acting on your findings."
    )
}

fn delivered(call: &Call, project: &Project, place: &Place) -> Gate {
    let mut delivery = match call.tool.kind {
        ToolKind::Other => Delivery::default(),
        _ => await_outcome(call)
            .map(|line| parse(&line))
            .unwrap_or_default(),
    };
    let elsewhere = !place.territory.is_empty() && territory_of(&delivery.path) != place.territory;
    if !delivery.kind.is_empty() && elsewhere {
        call.log.step(&format!(
            "context outcome '{}' is about {}, not {} — not used",
            delivery.kind,
            or(&delivery.path, "no file"),
            place.territory
        ));
        delivery.kind.clear();
    }
    let about = if delivery.path.is_empty() {
        String::new()
    } else {
        format!(" about {}", delivery.path)
    };
    call.log.step(&format!(
        "context outcome of this call: {}{about}",
        or(&delivery.kind, "none")
    ));
    act_on(call, project, place, delivery)
}

fn act_on(call: &Call, project: &Project, place: &Place, delivery: Delivery) -> Gate {
    let open = |why: &str| open_place(call, project, place, why);
    match delivery.kind.as_str() {
        "recent" => open("its context reached this reader within the last minute"),
        "inline" => {
            open("its context rides beside this call");
            match call.tool.kind {
                ToolKind::Reads { .. } | ToolKind::Shell { .. } => Gate::Open,
                _ => Gate::Shut(delivery),
            }
        }
        "empty" => {
            open("the knowledge base holds nothing new about it");
            emit(call, &nothing_new(&delivery.path));
            Gate::Open
        }
        "on_its_way" if drained(call, &delivery) => {
            open("the queue's drain hands its context over on this call")
        }
        "on_its_way" => {
            call.log
                .step("its context is still on its way and no drain carries it on this call");
            Gate::Shut(delivery)
        }
        _ => Gate::Shut(delivery),
    }
}

/// Said once: the place is open now, so the next call here never reaches this.
fn nothing_new(path: &str) -> String {
    format!(
        "AI Council asked the knowledge base about {path} for you before this call: nothing about this \
         file is recorded that you have not already been shown, so this call needs no question of yours."
    )
}

/// The drain recorded what it hands over under this call's id.
fn drained(call: &Call, delivery: &Delivery) -> bool {
    let (session, agent, id) = (
        &call.event.session_id,
        &call.event.reader.agent_id,
        &call.event.reader.call_id,
    );
    if !window::is_plain_name(id) || !window::is_plain_name(&delivery.item) {
        return false;
    }
    let debtor = Debtor {
        root: &call.root,
        session,
        agent,
        who: "delivery",
    };
    let Some(dir) = debtor.dir() else {
        return false;
    };
    let item = dir.join(id).join("items").join(&delivery.item);
    await_file(call, &item, left_ms(call).unwrap_or(3000))
}

/// Opened as `kb-marker` opens it after a knowledge call, and the run of refusals ends.
fn open_place(call: &Call, project: &Project, place: &Place, why: &str) -> Gate {
    let (agent_dir, window) = dirs(call, place);
    if let Some(window) = window {
        let file = marker(&window, &project.id, &place.territory);
        let _ = fs::OpenOptions::new().create(true).append(true).open(&file);
        let _ = filetime_now(&file);
    }
    if let Some(dir) = agent_dir {
        let _ = fs::remove_file(dir.join(format!("kb-denials-{}", project.id)));
    }
    call.log
        .step(&format!("{} opened: {why}", or_window(&place.territory)));
    Gate::Open
}

/// `touch`'s new modification time on a file that already existed.
fn filetime_now(file: &Path) -> std::io::Result<()> {
    fs::File::options()
        .write(true)
        .open(file)?
        .set_modified(std::time::SystemTime::now())
}

/// `hook_context_outcome_await SESSION AGENT CALL`: the outcome's one line, consumed.
fn await_outcome(call: &Call) -> Option<String> {
    let id = &call.event.reader.call_id;
    if !window::is_plain_name(id) {
        return None;
    }
    let dir = outcome_dir(
        &call.root,
        &call.event.session_id,
        &call.event.reader.agent_id,
    )?;
    let file = dir.join(id);
    if !file.exists() {
        let running = PathBuf::from(format!("{}.running", file.display()));
        if !await_file(call, &running, 300) && !file.exists() {
            return None;
        }
        if !await_file(call, &file, left_ms(call).unwrap_or(5000)) {
            return None;
        }
    }
    let line = fs::read_to_string(&file).ok();
    let _ = fs::remove_file(&file);
    line
}

fn parse(line: &str) -> Delivery {
    let line = line.trim_end_matches('\n');
    let mut parts = line.splitn(4, '\u{1f}').map(str::to_owned);
    Delivery {
        kind: parts.next().unwrap_or_default(),
        item: parts.next().unwrap_or_default(),
        path: parts.next().unwrap_or_default(),
        detail: parts.next().unwrap_or_default(),
    }
}

/// `hook_wait_left_ms`: what is left of this hook's budget; `None` when it has none.
fn left_ms(call: &Call) -> Option<u64> {
    call.budget.left().map(|d| d.as_millis() as u64)
}

/// `hook_await_file PATH LIMIT_MS`: polled every 50 ms, a count of polls, never past the budget.
fn await_file(call: &Call, path: &Path, limit_ms: u64) -> bool {
    if path.exists() {
        return true;
    }
    for _ in 0..limit_ms / 50 {
        if left_ms(call).is_some_and(|left| left < 50) {
            return false;
        }
        std::thread::sleep(Duration::from_millis(50));
        if path.exists() {
            return true;
        }
    }
    false
}

pub(super) fn emit(call: &Call, context: &str) {
    super::kb_gate::print(call, &Reply::text(context));
}

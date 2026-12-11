//! Steps 8 and 9 of `super::kb_gate`, then the refusal: the denial budget — the backstop against
//! a session wedged by a gate it cannot satisfy — counted only for refusals the agent's own
//! transcript shows the MODEL received (`crate::refusal`); the MCP registration; and the refusal,
//! owed until that transcript says it arrived.
//!
//! The budget counts CONSECUTIVE refusals: `kb-marker` clears it when the agent complies, and so
//! does an answer the context hook delivered. With no verdict after `AI_COUNCIL_OWED_UNKNOWN_MAX`
//! calls a refusal is counted anyway — the opposite of the delivery hook's choice, deliberately: a
//! gate that cannot read its own witness and so never gives up would refuse every call for ever.
//!
//! What it does not do: see a dead MCP server — a registration is all it can check, and the budget
//! is what runs out when the tools do not answer.

use std::fs;
use std::path::Path;

use super::kb_gate::{dirs, Call, PHRASE};
use super::kb_gate_open::Delivery;
use super::kb_gate_place::{marker, or_window, Place};
use super::kb_gate_text::{self, Said};
use crate::mcp_registration;
use crate::project::Project;
use crate::refusal::{self, Debtor, Verdict};

pub(super) fn refuse(call: &Call, project: &Project, place: &Place, delivery: &Delivery) {
    let (agent_dir, window) = dirs(call, place);
    let budget_file = agent_dir
        .as_ref()
        .map(|d| d.join(format!("kb-denials-{}", project.id)));
    let Some(mut denials) = unspent(call, place, budget_file.as_deref()) else {
        return;
    };
    let Some(endpoint) = registered(call) else {
        return;
    };
    owe(call, budget_file.as_deref(), &mut denials);
    let pending_left = leave_pending(call, project, place, agent_dir.as_deref());
    let session = !call.event.session_id.is_empty();
    let window_marked = session && window.is_some_and(|w| marker(&w, &project.id, "").is_file());
    let max = call.config.value("kb_gate_max_denials", "3");
    log_deny(call, place, denials, &max);
    let api = api(call);
    let said = Said {
        place,
        delivery,
        window_marked,
        pending_left,
        endpoint: &endpoint,
        api: &api,
        help: &call.gate.help,
    };
    print_refusal(call, &said);
}

/// Step 9: the sentence naming Council's MCP registration; `None` (let through) without one.
fn registered(call: &Call) -> Option<String> {
    let cwd = std::env::current_dir().unwrap_or_default();
    let said = (call.gate.registration)(call.hook.env, &call.project_dir, &cwd);
    if said.is_none() {
        call.log
            .step("ai-council MCP server not registered — fail-open");
    }
    said
}

/// The address the hooks reach Council at, as the refusal may print it.
fn api(call: &Call) -> String {
    mcp_registration::address(call.hook.env.get("AI_COUNCIL_URL").unwrap_or(""))
}

fn print_refusal(call: &Call, said: &Said) {
    let program = std::env::current_exe()
        .map(|p| p.display().to_string())
        .unwrap_or_default();
    let reason = kb_gate_text::reason(&call.tool.name, said, call.gate.prefix, &program);
    super::kb_gate::refuse_with(call, reason);
}

/// The denials so far, settled; `None` when they spent the budget and the gate gives up.
fn unspent(call: &Call, place: &Place, budget_file: Option<&Path>) -> Option<u64> {
    let max = call.config.value("kb_gate_max_denials", "3");
    let mut denials = budget_file.map_or(0, read_count);
    settle(call, place, budget_file, &mut denials, &max);
    if max.trim().parse::<u64>().is_ok_and(|max| denials >= max) {
        call.log.step(&format!(
            "GIVING UP after {denials} denials — KB tools look unreachable; failing open"
        ));
        return None;
    }
    Some(denials)
}

/// The settle loop: each owed refusal judged by the agent's own transcript.
fn settle(call: &Call, place: &Place, budget_file: Option<&Path>, denials: &mut u64, max: &str) {
    let unknown_max: Option<u32> = call
        .hook
        .env
        .get("AI_COUNCIL_OWED_UNKNOWN_MAX")
        .map_or(Some(2), |v| v.trim().parse().ok());
    for owed in debtor(call).owed() {
        let name = owed
            .file_name()
            .map(|n| n.to_string_lossy().into_owned())
            .unwrap_or_default();
        let (verdict, unknowns) = refusal::verdict(&owed, &place.transcript, Some(call.form));
        let line = match verdict {
            Verdict::Arrived => Some(count(budget_file, denials, &format!("refusal {name} reached the model — denial {}/{max}", *denials + 1))),
            Verdict::Lost => Some(format!("refusal {name} never reached the model — not counted (another hook's refusal won that call)")),
            Verdict::Unknown if unknown_max.is_some_and(|m| unknowns >= m) => Some(count(budget_file, denials, &format!(
                "refusal {name} unconfirmed after {unknowns} calls — counted, so a client that records nothing cannot wedge this session"
            ))),
            Verdict::Unknown => None,
        };
        if let Some(line) = line {
            call.log.step(&line);
            let _ = fs::remove_dir_all(&owed);
        }
    }
}

/// One more denial, written down; the line to log about it.
fn count(budget_file: Option<&Path>, denials: &mut u64, line: &str) -> String {
    *denials += 1;
    if let Some(file) = budget_file {
        let _ = fs::write(file, denials.to_string());
    }
    line.to_owned()
}

/// OWED, not counted: the budget moves once the transcript says the refusal arrived. A call with no
/// `tool_use_id` cannot be asked about afterwards, so it is counted now, as before.
fn owe(call: &Call, budget_file: Option<&Path>, denials: &mut u64) {
    if debtor(call)
        .owe(&call.event.reader.call_id, PHRASE)
        .is_none()
    {
        count(budget_file, denials, "");
        call.log
            .step("no tool_use_id — this refusal cannot be confirmed; counted now, as before");
    }
}

/// The territory left behind, so the knowledge call that answers this refusal opens it.
fn leave_pending(call: &Call, project: &Project, place: &Place, agent_dir: Option<&Path>) -> bool {
    if call.event.session_id.is_empty() || place.territory.is_empty() {
        return false;
    }
    let Some(dir) = agent_dir else {
        return false;
    };
    fs::write(
        dir.join(format!("kb-pending-{}", project.id)),
        &place.territory,
    )
    .is_ok()
}

fn log_deny(call: &Call, place: &Place, denials: u64, max: &str) {
    let id = &call.event.reader.call_id;
    let id = if id.is_empty() { "unnamed" } else { id };
    let read = u8::from(place.transcript_read);
    call.log.step(&format!(
        "DENY {} (denial {denials}+1/{max} once the model has it, call {id}) — KB not consulted about {} (asked {} in window, {} before it, transcript read={read})",
        call.tool.name,
        or_window(&place.territory),
        place.asked_in_window,
        place.asked_before
    ));
}

fn debtor<'a>(call: &'a Call) -> Debtor<'a> {
    Debtor {
        root: &call.root,
        session: &call.event.session_id,
        agent: &call.event.reader.agent_id,
        who: "kb-gate",
    }
}

/// A count as `case "$DENIALS" in ''|*[!0-9]*) DENIALS=0` reads it.
fn read_count(file: &Path) -> u64 {
    let text = fs::read_to_string(file).unwrap_or_default();
    if text.is_empty() || !text.bytes().all(|b| b.is_ascii_digit()) {
        return 0;
    }
    text.parse().unwrap_or(0)
}

//! The refusal `super::kb_gate` prints, word for word as `kb-gate.sh` built it (its embedded
//! Python, 16a1ad7c): the provenance header, then the sentence its witness finds — `BLOCKED by the
//! AI Council KB-first gate` — then WHY this call was refused, saying only what the gate saw (a
//! count needs the transcript, a place needs a territory), what to do, and the three cases in
//! which the tools are deferred, missing, or present and failing. An answer the context hook got
//! for the agent replaces all of it with what to do with that answer.
//!
//! What it does not do: name the token or the query of an address (`mcp_registration::address`
//! keeps scheme, host, port and path only).

use super::kb_gate::{KB_TOOLS, PHRASE};
use super::kb_gate_open::Delivery;
use super::kb_gate_place::Place;
use crate::gate_reader::Help;
use crate::refusal;

/// What the refusal may say, beyond the tool.
pub(super) struct Said<'a> {
    pub(super) place: &'a Place,
    pub(super) delivery: &'a Delivery,
    pub(super) window_marked: bool,
    pub(super) pending_left: bool,
    pub(super) endpoint: &'a str,
    pub(super) api: &'a str,
    /// The agent's own ways to reach the tools (`GateReader::help`).
    pub(super) help: &'a Help,
}

pub(super) fn reason(tool: &str, said: &Said, prefix: &str, hook_self: &str) -> String {
    let tool = if tool.is_empty() { "This tool" } else { tool };
    let header = refusal::notice("kb-gate", tool, hook_self).unwrap_or_default();
    let opening = format!("{header}\n\n{PHRASE}: {tool} was not executed.");
    if let Some(carried) = carried(said) {
        return format!("{opening} {carried}");
    }
    let place = place_of(said.place);
    format!(
        "{opening} {}\n\n\
         This project's MUST convention (\"Knowledge base first — never read code \
         before reading the KB\") requires the knowledge base to be consulted about a part \
         of this project's code before that code is read or edited.\n\n\
         {}{}{}",
        delivered_cause(said),
        todo(said),
        rearms(&place),
        cases(said, prefix)
    )
}

fn place_of(place: &Place) -> String {
    if place.territory.is_empty() {
        "this project".to_owned()
    } else {
        place.territory.clone()
    }
}

fn times(n: u64) -> String {
    if n == 1 {
        "once".to_owned()
    } else {
        format!("{n} times")
    }
}

fn asked_elsewhere(place: &Place) -> bool {
    place.transcript_read && place.asked_in_window > 0 && !place.territory.is_empty()
}

/// WHY this call was refused — the condition the gate checked.
fn cause(said: &Said) -> String {
    let p = said.place;
    let at = if p.gated_file.is_empty() {
        p.territory.clone()
    } else {
        format!(
            "{}, the part of the project {} is in",
            p.territory, p.gated_file
        )
    };
    if p.transcript_read {
        return counted(p, &at);
    }
    if said.window_marked && !p.territory.is_empty() {
        return format!(
            "A knowledge-base call was recorded in your current context window, but this gate found no \
             question about {at}."
        );
    }
    format!(
        "This gate found no question to the knowledge base about {} — no marker for it, and no \
         transcript of yours to read.",
        place_of(p)
    )
}

/// The cause when the gate read the agent's transcript and counted its knowledge calls.
fn counted(p: &Place, at: &str) -> String {
    if asked_elsewhere(p) {
        return format!(
            "You have asked the knowledge base {} in your current context window, but none of those \
             questions named {at} — and this gate opens per place, not once per conversation.",
            times(p.asked_in_window)
        );
    }
    if p.asked_before > 0 {
        return format!(
            "You asked the knowledge base {}, all of them before this conversation was last compacted, \
             and what the base answered did not survive the compaction.",
            times(p.asked_before)
        );
    }
    "You have not asked the knowledge base anything yet.".to_owned()
}

/// The cause, with what the context hook could not do in front of it.
fn delivered_cause(said: &Said) -> String {
    let (cause, d) = (cause(said), said.delivery);
    let about = about(said);
    match d.kind.as_str() {
        "failed" => {
            let detail = if d.detail.is_empty() { "no reason was given" } else { &d.detail };
            format!("AI Council tried to ask the knowledge base about {about} for you and could not: {detail}. {cause}")
        }
        "withheld" => format!(
            "AI Council did not ask the knowledge base about {about} for you: the context-delivery limit \
             set for this session is spent. {cause}"
        ),
        _ => cause,
    }
}

fn about(said: &Said) -> String {
    let d = said.delivery;
    if !d.path.is_empty() {
        return d.path.clone();
    }
    if !said.place.gated_file.is_empty() {
        return said.place.gated_file.clone();
    }
    place_of(said.place)
}

/// An answer that came with this refusal, or one that is queued: what to do with it, instead of all
/// the rest.
fn carried(said: &Said) -> Option<String> {
    let (d, about, place) = (said.delivery, about(said), place_of(said.place));
    match d.kind.as_str() {
        "inline" => Some(format!(
            "AI Council asked the knowledge base about {about} for you, and its answer came with this \
             refusal, beside this text. Read it before you write: what the base holds about a place has \
             to shape a change before the change is made.\n\n\
             Send the same call again once you have read it — the gate is open for {place} now. \
             No question to the knowledge base is needed for it."
        )),
        "queued" | "on_its_way" => {
            let size = if d.detail.is_empty() { String::new() } else { format!(" ({})", d.detail) };
            Some(format!(
                "AI Council asked the knowledge base about {about} for you, and its answer{size} is larger \
                 than the channel that rides beside a call, so it is queued whole.\n\n\
                 Send the same call again: the answer arrives as that call's refusal, and the call after it \
                 goes through. No question to the knowledge base is needed for it."
            ))
        }
        _ => None,
    }
}

fn todo(said: &Said) -> String {
    let p = said.place;
    let opens = if !p.territory.is_empty() && said.pending_left {
        format!(
            " The knowledge-base call you make next opens {} for the rest of this context window.",
            p.territory
        )
    } else {
        String::new()
    };
    if asked_elsewhere(p) {
        let target = if p.gated_file.is_empty() {
            &p.territory
        } else {
            &p.gated_file
        };
        return format!(
            "Do this now, then retry: ask about this place — brief_me_on(target={}), or list_knowledge / \
             get_knowledge about this part of the project.{opens}\n\n",
            json_ascii(target)
        );
    }
    "Do this now, then retry:\n  \
     1. list_knowledge — filtered by the topic (name_match / tags / type); run it unfiltered too if fewer than ~3 entries come back.\n  \
     2. get_knowledge — read IN FULL every entry that could relate to the task.\n  \
     3. brief_me_on — for each file, module or subsystem you intend to touch.\n\n"
        .to_owned()
}

fn rearms(place: &str) -> String {
    format!(
        "The gate opens for {place} once you have asked, and re-arms when you move to a subsystem you \
         have not asked about — a transition is when the facts you need change, and you naming the \
         place beats the system guessing it. It re-arms after this conversation is compacted too: a \
         question asked before the compaction does not count, because the summary does not carry what \
         the base answered. It is not a formality: the base holds decisions and gotchas the code does \
         not show, and skipping it is how duplicate and contradictory work gets built.\n\n"
    )
}

/// The three cases: the tools deferred, genuinely missing, or present and failing.
fn cases(said: &Said, prefix: &str) -> String {
    let endpoint = if said.endpoint.is_empty() {
        "the ai-council registration of this client"
    } else {
        said.endpoint
    };
    let api = if said.api.is_empty() {
        "the Council address in the hooks' config.json"
    } else {
        said.api
    };
    let tools: Vec<String> = KB_TOOLS.iter().map(|t| format!("{prefix}{t}")).collect();
    format!(
        "{}{}{}",
        deferred(prefix, &tools.join(","), said.help),
        missing(prefix, said.help),
        failing(endpoint, api, said.help)
    )
}

/// The tools kept out of the upfront list, and how this agent loads one; nothing where it lists them.
fn deferred(prefix: &str, select: &str, help: &Help) -> String {
    let Some(how) = &help.deferred else {
        return String::new();
    };
    let one = select.split(',').next().unwrap_or(select);
    let load = how.load.replace("{select}", select).replace("{one}", one);
    let search = how.search;
    format!(
        "These tools may be DEFERRED, not missing: when many tools are connected the client keeps \
         {prefix}* out of your upfront tool list and shows only their names in a system reminder, so a \
         direct call fails until the schema is loaded. If a tool above is not directly callable, FIRST \
         load it with {search} — {load}. An empty {search} \
         right after startup usually means the MCP server is still connecting; retry once before \
         concluding anything.\n\n"
    )
}

fn missing(prefix: &str, help: &Help) -> String {
    let unseen = match &help.deferred {
        Some(how) => format!(
            "{} finds nothing after the server has connected",
            how.search
        ),
        None => "they are not among your tools".to_owned(),
    };
    let waive = match help.waiver {
        Some(command) => format!(
            "THEY waive this gate with {command}. It waives the gate for this session only, until \
             a knowledge-base call succeeds again. You cannot do it — the gate reads the user's \
             own command."
        ),
        None => "this client has no command of theirs that waives the gate for one conversation; \
                 they can switch the gate off in the AI Council hooks' configuration \
                 (kb_gate_enabled). You cannot do it for them."
            .to_owned(),
    };
    format!(
        "If the {prefix}* knowledge tools are genuinely unavailable in this client ({unseen}), say so \
         to the user and stop — do NOT switch the gate off yourself. If the user decides to go on \
         without the knowledge base, {waive}\n\n"
    )
}

fn failing(endpoint: &str, api: &str, help: &Help) -> String {
    let retried = if help.bridge {
        ": after a server restart the old session is unknown to the server, and the stdio bridge \
         re-initialises it and retries the call once on its own (`council-hooks mcp-bridge`)"
    } else {
        ""
    };
    let instead = help.waiver.map_or_else(String::new, |command| {
        format!(" — or, if they prefer to go on without it, they waive it with {command}")
    });
    let outlived = if help.bridge {
        " A bridge process started before an update still runs the code it loaded, which is one more \
         way a failure outlives its fix. Do NOT switch transports to get around it — the fallback the \
         bridge offers records every call unattributed, which damages the very instrument this gate \
         exists to protect."
    } else {
        ""
    };
    format!(
        "THERE IS A THIRD CASE, and it is not the one above: the tools can be PRESENT and still fail. \
         This client reaches them through {endpoint}. One failed call is not evidence that the knowledge \
         base is down{retried}. CALL THE TOOL AGAIN before concluding anything.\n\
         If it keeps failing, the fix belongs to the user, so ASK for it instead of only naming it: \
         {} starts a fresh connection{instead}. Tell them the exact tool, the exact error and the \
         address above.{outlived}\n\
         And do not read a delivered context block as evidence the tools work: the hooks fetch it from \
         {api} themselves, a different road from the tools, so knowledge keeps arriving while every tool \
         call fails.",
        help.reconnect
    )
}

/// `json.dumps(text)`: a JSON string with every character past ASCII written as `\uXXXX`.
fn json_ascii(text: &str) -> String {
    let plain = serde_json::Value::from(text).to_string();
    let mut out = String::with_capacity(plain.len());
    for c in plain.chars() {
        if c.is_ascii() {
            out.push(c);
            continue;
        }
        let mut units = [0u16; 2];
        for unit in c.encode_utf16(&mut units) {
            out.push_str(&format!("\\u{unit:04x}"));
        }
    }
    out
}

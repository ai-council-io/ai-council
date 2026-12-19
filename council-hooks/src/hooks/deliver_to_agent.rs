//! `deliver-to-agent` (before Read, Write, Edit, MultiEdit and a shell command; the agent waits for
//! it): what Council holds for this reader and could not hand over beside a call — the project's
//! rulebook once per window, and whatever another hook queued — is handed over in ONE refusal of the
//! call, as `deliver-to-agent.sh` did. In order:
//!
//! 0. the debts of earlier refusals are settled by the reader's own transcript (`crate::owed`); one
//!    still waiting for its verdict means nothing new on this call;
//! 1. the rulebook, when the window lacks it (`super::deliver_to_agent_rulebook`);
//! 2. the queue, claimed and read (`crate::drain`);
//! 3. the hand-over recorded as owed BEFORE the print, then refused with its provenance header; a
//!    call without a `tool_use_id` cannot be asked about later and is booked at once.
//!
//! What it does not do: render a file's context (the context hook queues it); refuse for any reason
//! but delivery (the knowledge-base gate does); say anything when there is nothing to hand over,
//! beyond the correction of a delivery that turned out lost.

use std::io::{self, Write};
use std::path::{Path, PathBuf};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use super::deliver_to_agent_rulebook::{self, Rulebook};
use crate::budget::Budget;
use crate::config::{self, Config};
use crate::drain::{self, Claimed, Handover};
use crate::event::{Event, Inbound, Reply, ToolKind};
use crate::hook::{read_stdin, Hook};
use crate::log::HookLog;
use crate::owed::{self, Places};
use crate::places::Places as StatePlaces;
use crate::refusal::Debtor;
use crate::{state, window};

const NAME: &str = "deliver-to-agent";
/// `hook_budget 19`, inside the 20 s the registration gives it.
pub(crate) const BUDGET: Duration = Duration::from_secs(19);
const BOOKED_AT_THE_PRINT: &str =
    "booked at the print: no tool_use_id, so nothing can confirm the model got it";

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

/// One call, with the reader's places once its window is known.
pub(super) struct Call<'a> {
    pub(super) hook: &'a Hook<'a>,
    pub(super) log: &'a HookLog,
    pub(super) event: &'a Event,
    pub(super) config: Config,
    pub(super) root: PathBuf,
    pub(super) budget: Budget,
    pub(super) session_dir: PathBuf,
    pub(super) agent_dir: PathBuf,
    pub(super) queue: PathBuf,
    pub(super) window: PathBuf,
    pub(super) transcript: String,
}

fn answer(hook: &Hook, log: &HookLog, event: &Event) {
    if event.session_id.is_empty() {
        return log.step("no session_id — fail-open");
    }
    if is_plan_work(hook, event) {
        let tool = event.tool.as_ref().map_or("", |t| t.name.as_str());
        return log.step(&format!(
            "plan work ({tool}) — nothing handed over on this call"
        ));
    }
    let Some(call) = call_of(hook, log, event) else {
        return;
    };
    let places = owed_places(&call);
    let debtor = debtor(&call);
    let settled = owed::settle_all(&debtor, &places, unknown_max(hook), now());
    settled.log.iter().for_each(|line| log.step(line));
    if settled.pending {
        return;
    }
    let rulebook = deliver_to_agent_rulebook::fetch(&call);
    hand_over(&call, rulebook, settled.lost_notice);
}

fn is_plan_work(hook: &Hook, event: &Event) -> bool {
    let tool = event.tool.as_ref();
    let writes = tool.is_some_and(|t| matches!(t.kind, ToolKind::Writes { .. }));
    let file = match tool.map(|t| &t.kind) {
        Some(ToolKind::Reads { path }) => path.clone(),
        Some(ToolKind::Writes { paths }) => paths.first().cloned().unwrap_or_default(),
        _ => String::new(),
    };
    crate::plan_work::is_plan_work(writes, &file, &event.permission_mode, hook.env)
}

fn call_of<'a>(hook: &'a Hook<'a>, log: &'a HookLog, event: &'a Event) -> Option<Call<'a>> {
    let program = std::env::current_exe().unwrap_or_else(|_| PathBuf::from("council-hooks"));
    let root = StatePlaces::resolve(hook.env).state_root;
    let (session, agent) = (&event.session_id, &event.reader.agent_id);
    let session_dir = state::ensure_session_dir(&root, session).ok()?;
    let agent_dir = window::agent_dir(&root, session, agent)?;
    let transcript = window::agent_transcript(&event.reader.transcript, agent);
    let own = window::Transcript {
        path: &transcript,
        mark: hook.compaction(),
    };
    let window = window::window_dir(&root, session, agent, own)?;
    Some(Call {
        hook,
        log,
        event,
        config: Config::load(hook.env, &config::file_beside(&program)),
        root,
        budget: Budget::from_start(Instant::now(), BUDGET, hook.env),
        session_dir,
        queue: agent_dir.join("pending-delivery"),
        agent_dir,
        window,
        transcript,
    })
}

fn owed_places<'a>(call: &'a Call) -> Places<'a> {
    Places {
        session_dir: &call.session_dir,
        queue: &call.queue,
        window: &call.window,
        transcript: &call.transcript,
        form: call.hook.transcript(),
    }
}

fn debtor<'a>(call: &'a Call) -> Debtor<'a> {
    Debtor {
        root: &call.root,
        session: &call.event.session_id,
        agent: &call.event.reader.agent_id,
        who: "delivery",
    }
}

/// `AI_COUNCIL_OWED_UNKNOWN_MAX`, else `owed::UNKNOWN_MAX`.
fn unknown_max(hook: &Hook) -> u32 {
    hook.env
        .get("AI_COUNCIL_OWED_UNKNOWN_MAX")
        .and_then(|v| v.parse().ok())
        .unwrap_or(owed::UNKNOWN_MAX)
}

fn now() -> i64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map_or(0, |d| d.as_secs() as i64)
}

/// Steps 2 and 3: a page of the rulebook beside the call, the queue owed and refused.
fn hand_over(call: &Call, rulebook: Option<Rulebook>, lost: Option<&'static str>) {
    let claimed = drain::drain(&call.queue);
    if let Some(claimed) = &claimed {
        claimed.log.iter().for_each(|line| call.log.step(line));
    }
    let page = rulebook
        .as_ref()
        .filter(|book| book.paged)
        .and_then(|book| handed_beside(call, book));
    let whole = rulebook.as_ref().filter(|book| !book.paged);
    let (payload, parts) = gathered(whole, claimed.as_ref());
    if payload.is_empty() {
        return only_beside(call, page, lost);
    }
    let receipts = claimed
        .as_ref()
        .map_or(String::new(), |c| c.receipts.clone());
    let sent = Sent {
        payload: &payload,
        parts: &parts,
        rulebook: whole,
        receipts: &receipts,
        page: page.as_deref(),
    };
    refuse(call, claimed, &sent, lost);
}

/// Nothing is refused: a page beside the call is the whole answer (or the correction of a lost
/// delivery, when there is no page).
fn only_beside(call: &Call, page: Option<String>, lost: Option<&'static str>) {
    if let Some(text) = page {
        let said = delivered_line(&text, lost);
        emit(
            call,
            &Reply {
                context: text,
                said: Some(said),
                refusal: None,
                hold: None,
            },
        );
    } else if let Some(lost) = lost {
        emit(call, &Reply::said(String::new(), lost));
    }
}

/// A page handed over BESIDE the call (`Reply::context` → the client's `additionalContext`), its
/// books written now: the page advances, or the last page writes the marker and the journal. No debt
/// is opened — the text is never a refusal, so nothing in the agent's record could confirm it. The
/// channel itself is measured (`knowledge/note/2e07764e…`: Codex delivers `additionalContext` to the
/// model even where a refusal inside an `exec` cell is lost).
fn handed_beside(call: &Call, book: &Rulebook) -> Option<String> {
    let Some(owed) = owed_now(&call.agent_dir) else {
        call.log
            .step("rulebook: no place to book the page — not delivered this call");
        return None;
    };
    let marker = drain::RulebookDebt {
        marker: &book.marker,
        versions: book.versions.as_deref(),
        next_page: book.next_page.clone(),
    };
    drain::open_debt(&owed, &call.window, None, Some(marker));
    let how = "delivered beside the call (additionalContext)";
    let lines = owed::commit(&owed, &owed_places(call), how, now(), false);
    lines.iter().for_each(|line| call.log.step(line));
    let text = format!(
        "Project rulebook: {}. The rest arrives with later calls.\n\n{}",
        book.parts,
        book.payload()
    );
    call.log.step(&format!(
        "HANDING OVER: session={} page={}bytes beside the call",
        call.event.session_id,
        text.len()
    ));
    Some(text)
}

/// The line the person sees for a page that blocked nothing.
fn delivered_line(text: &str, lost: Option<&str>) -> String {
    let said = format!(
        "AI Council: sent the project rulebook beside the call ({} chars, off-screen) — no call was blocked.",
        text.chars().count()
    );
    [lost.unwrap_or(""), said.as_str()]
        .into_iter()
        .filter(|line| !line.is_empty())
        .collect::<Vec<_>>()
        .join("\n")
}

/// The payload — the rulebook, then each item — and its parts in words (`PARTS`).
fn gathered(rulebook: Option<&Rulebook>, claimed: Option<&Claimed>) -> (String, String) {
    let mut payload = rulebook.map_or(String::new(), Rulebook::payload);
    let mut parts = rulebook.map_or(String::new(), |r| r.parts.clone());
    let Some(claimed) = claimed.filter(|c| !c.names.is_empty()) else {
        return (payload, parts);
    };
    payload.push_str(&claimed.payload);
    let queued = format!("{} deferred item(s)", claimed.names.len());
    parts = if parts.is_empty() {
        queued
    } else {
        format!("{parts}, {queued}")
    };
    (payload, parts)
}

/// What one refusal carries.
struct Sent<'a> {
    payload: &'a str,
    parts: &'a str,
    rulebook: Option<&'a Rulebook>,
    receipts: &'a str,
    /// A page that rides BESIDE this refusal, in `additionalContext`.
    page: Option<&'a str>,
}

fn refuse(call: &Call, claimed: Option<Claimed>, sent: &Sent, lost: Option<&str>) {
    log_handing_over(call, sent);
    let program = std::env::current_exe()
        .map(|p| p.display().to_string())
        .unwrap_or_default();
    let handover = Handover {
        tool: call.event.tool.as_ref().map_or("", |t| t.name.as_str()),
        parts: sent.parts,
        payload: sent.payload,
        rulebook_project: sent.rulebook.map_or("", |r| r.project.as_str()),
        hook_self: &program,
    };
    let (owed, booked_now) = open_debt(call, claimed, &handover, sent.rulebook);
    let Some(reason) = drain::reason(&handover) else {
        return;
    };
    let said = drain::operator_line(&handover, lost, !booked_now, sent.receipts);
    emit(
        call,
        &Reply {
            context: sent.page.unwrap_or("").to_owned(),
            said: Some(said),
            refusal: Some(reason),
            hold: None,
        },
    );
    if let (Some(owed), true) = (owed, booked_now) {
        let lines = owed::commit(&owed, &owed_places(call), BOOKED_AT_THE_PRINT, now(), false);
        lines.iter().for_each(|line| call.log.step(line));
    }
}

/// What was HANDED OVER — not yet what the model received, which only the next call can know.
fn log_handing_over(call: &Call, sent: &Sent) {
    let call_id = call.event.reader.call_id.as_str();
    let named = if call_id.is_empty() {
        "unnamed"
    } else {
        call_id
    };
    let (session, parts, bytes) = (&call.event.session_id, sent.parts, sent.payload.len());
    call.log.step(&format!(
        "HANDING OVER: session={session} parts={parts} bytes={bytes} call={named}"
    ));
}

/// The debt, opened before the print; `true` when it is booked at once (no `tool_use_id`).
fn open_debt(
    call: &Call,
    claimed: Option<Claimed>,
    handover: &Handover,
    rulebook: Option<&Rulebook>,
) -> (Option<PathBuf>, bool) {
    let call_id = &call.event.reader.call_id;
    let (owed, booked_now) = match debtor(call).owe(call_id, drain::PHRASE) {
        Some(owed) => (Some(owed), false),
        None => {
            call.log.step("no tool_use_id — this hand-over cannot be confirmed; booking it at the print, as before");
            (owed_now(&call.agent_dir), true)
        }
    };
    if let Some(owed) = &owed {
        let marker = rulebook.map(|r| drain::RulebookDebt {
            marker: r.marker.as_path(),
            versions: r.versions.as_deref(),
            next_page: r.next_page.clone(),
        });
        drain::open_debt(owed, &call.window, claimed, marker);
        remember_words(call, owed, handover);
    }
    (owed, booked_now)
}

/// The debt's evidence for the witness that reads the reader's own words instead of a call id the
/// client never writes (Codex 0.177.1 names a refusal's result by ANOTHER call, `wait`): the
/// refusal's first line, and the record's size before it was printed. Read by
/// `refusal::words_witness`, which looks only at what the record gained after this point.
fn remember_words(call: &Call, owed: &Path, handover: &Handover) {
    let _ = std::fs::write(
        owed.join(crate::refusal::SENTENCE),
        drain::sentence(handover),
    );
    let at = std::fs::metadata(&call.transcript).map_or(0, |m| m.len());
    let _ = std::fs::write(owed.join(crate::refusal::TRANSCRIPT_AT), at.to_string());
}

/// `mktemp -d "$AGENT_DIR/owed-now.XXXXXX"`.
fn owed_now(agent_dir: &Path) -> Option<PathBuf> {
    let nanos = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map_or(0, |d| d.subsec_nanos());
    let dir = agent_dir.join(format!("owed-now.{}{nanos}", std::process::id()));
    std::fs::create_dir(&dir).ok().map(|()| dir)
}

pub(super) fn emit(call: &Call, reply: &Reply) {
    let Some(answer) = call.hook.render(&call.event.name, reply) else {
        return;
    };
    call.log.output(&reply.context, reply.said.as_deref());
    let _ = io::stdout().write_all(answer.as_bytes());
}

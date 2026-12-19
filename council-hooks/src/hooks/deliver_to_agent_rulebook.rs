//! Step 1 of `deliver-to-agent` (`super::deliver_to_agent`): the project's rulebook, once per
//! reader's window, as `deliver-to-agent.sh` fetched it — the marker, the claim, the render within the
//! person's limit on the rulebook channel, and the reader's transcript asked only when there was
//! something to send.
//!
//! An agent whose only channel beside a call cannot carry the whole rulebook is handed it in PAGES
//! (`super::rulebook_pages`): the marker is the last page's business, and the pages' own state lives
//! beside it — including how many times the page has been handed over without a receipt.
//!
//! What it does not do: write the marker or the versions — they describe a window, and are booked
//! when the transcript confirms the refusal arrived (`crate::owed`); fetch while a neighbour's claim
//! is live; send a rulebook the window already holds; hand one page over past
//! `rulebook_pages::MAX_HAND_OVERS` attempts that nobody confirmed.

use std::fs;
use std::path::{Path, PathBuf};
use std::time::Duration;

use serde_json::Value;

use super::deliver_to_agent::Call;
use super::rulebook_pages::{self, Pages};
use crate::channel::Channel;
use crate::http::Http;
use crate::project::{self, Project};
use crate::rulebook::{self, Claim, Taken};
use crate::rules_render::{self, Ask};
use crate::{delivery, render, window};

/// The rulebook channel's budget: measured at 200 000, not the prompt channel's 8 000.
const BUDGET_CHARS: u64 = 180_000;
const CLAIM_GRACE: Duration = Duration::from_secs(60);

/// A rulebook this call hands over — whole, or one page of it.
pub(super) struct Rulebook {
    pub(super) project: String,
    pub(super) marker: PathBuf,
    /// The versions the render sent, recorded beside the marker once the text arrived — `None` for a
    /// page that is not the last, where the marker is still to come.
    pub(super) versions: Option<PathBuf>,
    pub(super) parts: String,
    /// The pages state the next call must find once this page arrived; `None` when it is the last.
    pub(super) next_page: Option<String>,
    /// True for a page: the narrow channel carries it as `additionalContext` beside the call, not as
    /// a refusal (`deliver_to_agent::hand_over`).
    pub(super) paged: bool,
    text: String,
    _claim: Claim,
}

impl Rulebook {
    /// The text as the payload holds it: followed by a blank line.
    pub(super) fn payload(&self) -> String {
        format!("{}\n\n", self.text)
    }
}

impl Drop for Rulebook {
    fn drop(&mut self) {
        if let Some(versions) = &self.versions {
            let _ = fs::remove_file(versions);
        }
    }
}

/// The rulebook, when this call is the one to hand it over.
pub(super) fn fetch(call: &Call) -> Option<Rulebook> {
    let project = find_project(call)?;
    let marker = missing_marker(call, &project)?;
    let claim = claim(call, &marker)?;
    match rulebook_pages::page_channel(call.hook.channels()) {
        Some(channel) => paged(call, &project, &marker, claim, channel),
        None => whole(call, &project, &marker, claim),
    }
}

/// The rulebook in one refusal, as every agent with a wide channel is handed it.
fn whole(call: &Call, project: &Project, marker: &Path, claim: Claim) -> Option<Rulebook> {
    let versions = call
        .agent_dir
        .join(format!(".rulebook-versions.{}", std::process::id()));
    let Render {
        text,
        parts,
        counts,
    } = rendered(call, project, marker, &versions)?;
    if already_in_window(call, project) {
        let _ = fs::remove_file(&versions);
        call.log.step(&in_window_line(marker.is_file()));
        return None;
    }
    // Only the rulebook is charged here, and only once it goes: a queued item was charged by the
    // hook that queued it, and a rulebook the window holds is not sent.
    delivery::charge(&call.session_dir, text.chars().count() as u64, counts);
    Some(Rulebook {
        project: project.id.clone(),
        marker: marker.to_owned(),
        versions: Some(versions),
        parts: parts.to_owned(),
        next_page: None,
        paged: false,
        text,
        _claim: claim,
    })
}

/// One page of the rulebook, for an agent whose channel beside a call carries no more than this.
fn paged(
    call: &Call,
    project: &Project,
    marker: &Path,
    claim: Claim,
    channel: Channel,
) -> Option<Rulebook> {
    let state = rulebook_pages::State::of(marker);
    let pages = match state.read() {
        Some(pages) => pages,
        None => cut(call, project, marker, &state, channel)?,
    };
    if already_in_window(call, project) {
        state.remove();
        call.log.step(&in_window_line(marker.is_file()));
        return None;
    }
    let (page, next, last) = hand_out(&pages, channel, call)?;
    delivery::charge(&call.session_dir, page.chars().count() as u64, pages.counts);
    let parts = format!(
        "part {} of {} of the project rulebook",
        pages.page + 1,
        next.total
    );
    Some(Rulebook {
        project: project.id.clone(),
        marker: marker.to_owned(),
        versions: last.then(|| state.versions.clone()),
        parts,
        next_page: (!last).then(|| next.written()),
        paged: true,
        text: page,
        _claim: claim,
    })
}

/// The page this call hands over, the state the next call must find, and whether this page is the
/// last; `None` when nothing is left to send.
fn hand_out(pages: &Pages, channel: Channel, call: &Call) -> Option<(String, Pages, bool)> {
    let (page, after, _) = rulebook_pages::next_page(&pages.rest, channel);
    let last = after.is_empty();
    let page = if last && !pages.skipped.is_empty() {
        format!("{page}{}", rulebook_pages::too_long_line(&pages.skipped))
    } else {
        page
    };
    if page.is_empty() {
        call.log
            .step("rulebook: no page could be cut — nothing sent, the marker is still missing");
        return None;
    }
    let next = Pages {
        page: pages.page + 1,
        rest: after.to_owned(),
        ..pages.clone()
    };
    Some((page, next, last))
}

/// The render, cut the first time this window asks for it: the journal the pages will commit, and
/// the state the next call reads. The state says page 0 is next, so a page nobody sees comes again.
fn cut(
    call: &Call,
    project: &Project,
    marker: &Path,
    state: &rulebook_pages::State,
    channel: Channel,
) -> Option<Pages> {
    let Render { text, counts, .. } = rendered(call, project, marker, &state.versions)?;
    let (total, skipped) = rulebook_pages::total_pages(&text, channel);
    rulebook_pages::drop_from(&state.versions, &skipped);
    let pages = Pages {
        page: 0,
        total,
        counts,
        skipped,
        rest: text,
    };
    if !state.write(&pages) {
        call.log
            .step("rulebook: the pages state could not be written — not delivered this call");
        return None;
    }
    call.log.step(&format!(
        "rulebook: {} bytes cut into {total} page(s) of the {} channel",
        pages.rest.len(),
        channel.unit_name()
    ));
    Some(pages)
}

/// The reader's marker for this project, when it is not there.
fn missing_marker(call: &Call, project: &Project) -> Option<PathBuf> {
    let event = call.event;
    let (session, agent) = (&event.session_id, &event.reader.agent_id);
    let marker = rulebook::marker(&call.root, session, agent, own(call), &project.id)?;
    let exists = if marker.is_file() { "yes" } else { "no" };
    let path = marker.display();
    call.log
        .step(&format!("rulebook marker: exists={exists} path={path}"));
    (!marker.is_file()).then_some(marker)
}

/// The window's own record: asked only once there is something to send.
fn already_in_window(call: &Call, project: &Project) -> bool {
    let event = call.event;
    let (session, agent) = (&event.session_id, &event.reader.agent_id);
    rulebook::in_window(&call.root, session, agent, own(call), &project.id)
}

fn own<'a>(call: &'a Call) -> window::Transcript<'a> {
    window::Transcript {
        path: &call.transcript,
        mark: call.hook.compaction(),
    }
}

fn in_window_line(restored: bool) -> String {
    if restored {
        "rulebook already in this window (transcript) — marker restored, not sent".to_owned()
    } else {
        "rulebook already in this window (transcript) — not sent; the marker could not be written, so the transcript answers again on the next call".to_owned()
    }
}

fn find_project(call: &Call) -> Option<Project> {
    let http = Http::new(&call.config);
    let ask = project::Ask {
        env: call.hook.env,
        config: &call.config,
        state_root: &call.root,
        http: &http,
        budget: &call.budget,
        log: call.log,
    };
    project::resolve(&ask, &project::hook_dir(call.hook.env, &call.event.cwd))
}

/// The claim on the fetch; `None` while a neighbour's is live.
fn claim(call: &Call, marker: &Path) -> Option<Claim> {
    let grace = call
        .hook
        .env
        .get("AI_COUNCIL_RULEBOOK_CLAIM_GRACE_S")
        .and_then(|v| v.parse().ok())
        .map_or(CLAIM_GRACE, Duration::from_secs);
    match Claim::take(marker, grace) {
        Taken::Fresh(claim) => Some(claim),
        Taken::TakenOver(claim, age) => {
            call.log
                .step(&format!("took over a stale rulebook claim ({age}s old)"));
            Some(claim)
        }
        Taken::Held(age) => {
            call.log.step(&format!(
                "rulebook claimed by another run ({age}s old) — not fetching"
            ));
            None
        }
    }
}

/// The render within the person's limit, and the words for what was sent; `None` for nothing to
/// send.
fn rendered(call: &Call, project: &Project, marker: &Path, versions: &Path) -> Option<Render> {
    let Some((answer, json)) = asked(call, project, marker, versions) else {
        call.log
            .step("rulebook fetch failed — not delivered this session");
        return None;
    };
    let facts = render::delivery_facts(&json);
    if answer.text.is_empty() {
        if facts.spent || facts.limit == Some(0) {
            let limit = facts.limit.map(|l| l.to_string()).unwrap_or_default();
            let spent = u8::from(facts.spent);
            call.log.step(&format!(
                "rulebook not sent: context-delivery limit (rulebook={limit} spent={spent})"
            ));
        }
        return None;
    }
    let parts = if facts.limit.is_some() {
        "the project rulebook within your context-delivery limit"
    } else {
        "the project rulebook in full"
    };
    Some(Render {
        text: answer.text.clone(),
        parts,
        counts: facts.counts,
    })
}

/// What the render gave: the text, its words, and whether the person's limits count it.
struct Render {
    text: String,
    parts: &'static str,
    counts: bool,
}

/// `hook_render_project_rules` on the rulebook channel.
fn asked(
    call: &Call,
    project: &Project,
    marker: &Path,
    versions: &Path,
) -> Option<(rules_render::Rendered, Value)> {
    let body = rules_body(call, project, marker).to_string();
    let url = format!(
        "{}/hooks/project-rules",
        project::mcp_endpoint(call.hook.env, &call.config)
    );
    let sent = Http::new(&call.config)
        .post_json_retrying(&url, &body, &call.budget)
        .ok()?;
    if !(200..300).contains(&sent.status) {
        return None;
    }
    let json: Value = serde_json::from_str(&sent.body).unwrap_or(Value::Null);
    let Some(answer) = rules_render::read_answer(&json, true) else {
        call.log
            .step("project rules: the answer was not a render — not delivered");
        return None;
    };
    if let Some(rows) = &answer.versions {
        let _ = fs::write(versions, rows);
    }
    Some((answer, json))
}

/// No cursor, no window record; what the prompts of this window already brought as `held`.
fn rules_body(call: &Call, project: &Project, marker: &Path) -> Value {
    let held = PathBuf::from(format!("{}.by-prompt", marker.display()));
    let env = call.hook.env;
    let max_age = env
        .get("AI_COUNCIL_DELIVERY_LIMITS_TTL_S")
        .and_then(|v| v.parse().ok());
    rules_render::body(&Ask {
        project: &project.id,
        budget: BUDGET_CHARS,
        channel: "rulebook_at_start",
        spent: render::spent_so_far(&call.session_dir),
        limits_max_age: max_age,
        cursor: None,
        window: None,
        held: Some(&held),
    })
}

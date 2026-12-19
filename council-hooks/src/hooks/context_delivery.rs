//! The second half of `context` (`super::context`): the render asked of mcp-server, a failed read
//! told as the bash hook told it, and the text handed over — beside the call, or parked whole.
//!
//! What it does not do: decide whether a file is the project's or already with the reader — the
//! first half did.

use std::io::{self, Write};

use serde_json::Value;

use super::context::{emit, project_name, Call, Place, Reader};
use crate::channel::{Channel, Channels, Unit};
use crate::event::Reply;
use crate::http::Http;
use crate::outcome::Outcome;
use crate::project;
use crate::render::{self, Rendered};
use crate::{delivery, git_facts, ledger, placement, reader_base, seen};

/// Claude Code's channels, for a hand-run with an agent whose channels nobody measured.
const UNMEASURED: Channels = Channels {
    beside: Channel::chars(8_000),
    wide: Some(Channel::chars(180_000)),
    hold: None,
};

/// The agent's channels; the person's `AI_COUNCIL_CONTEXT_*_CHARS` replace a channel counted in
/// characters.
fn channels(call: &Call) -> Channels {
    let measured = call.hook.channels().unwrap_or(UNMEASURED);
    let env = call.hook.env;
    let chars = |name: &str, channel: Channel| {
        let set = env
            .get(name)
            .filter(|v| v.bytes().all(|b| b.is_ascii_digit()));
        match (channel.unit, set.and_then(|v| v.parse().ok())) {
            (Unit::Chars, Some(limit)) => Channel::chars(limit),
            _ => channel,
        }
    };
    Channels {
        beside: chars("AI_COUNCIL_CONTEXT_BUDGET_CHARS", measured.beside),
        wide: measured
            .wide
            .map(|wide| chars("AI_COUNCIL_CONTEXT_WIDE_BUDGET_CHARS", wide)),
        hold: measured.hold,
    }
}

/// The render the agent's channels carry: asked wide where a drain takes what is too large to go
/// beside the call; else asked for the channel beside the call and, measured past it in the
/// agent's unit, asked once more for the share that fits.
pub(super) fn rendered_for_channel(
    call: &Call,
    place: &Place,
    reader: &Reader,
    outcome: &mut Outcome,
) -> Option<(Value, Rendered)> {
    let channels = channels(call);
    if let Some(wide) = channels.wide {
        return rendered(call, (place, reader), wide.chars_to_ask(), outcome);
    }
    let beside = channels.beside;
    let asked = beside.chars_to_ask();
    let first = rendered(call, (place, reader), asked, outcome)?;
    let size = beside.size(first.1.message());
    if size <= beside.limit {
        return Some(first);
    }
    let again = beside.shrunk(asked, size);
    call.log.step(&format!(
        "render of {size} {unit} is past the {} {unit} this agent carries — asked again for {again} characters",
        beside.limit,
        unit = beside.unit_name()
    ));
    rendered(call, (place, reader), again, outcome)
}

/// The answer as JSON and as laid out, or `None` after the failure was told and recorded.
fn rendered(
    call: &Call,
    (place, reader): (&Place, &Reader),
    budget: u64,
    outcome: &mut Outcome,
) -> Option<(Value, Rendered)> {
    let env = call.hook.env;
    let endpoint = project::mcp_endpoint(env, &call.config);
    let url = format!(
        "{endpoint}/hooks/file-context?{}",
        query(call, place, reader)
    );
    let body = render::body(&body_ask(call, place, reader, budget));
    let sent = Http::new(&call.config).post_json_retrying(&url, &body.to_string(), &call.budget);
    let status = match &sent {
        Ok(answer) if (200..300).contains(&answer.status) => {
            let json: Value = serde_json::from_str(&answer.body).unwrap_or(Value::Null);
            if let Some(laid_out) = render::read_answer(&json) {
                return Some((json, laid_out));
            }
            "200-not-a-render".to_owned()
        }
        Ok(answer) => answer.status.to_string(),
        Err(_) => "000".to_owned(),
    };
    read_failed(call, place, &status, &endpoint);
    let detail = match status.as_str() {
        "000" => format!("the Council MCP server at {endpoint} did not answer"),
        "200-not-a-render" => {
            "the Council MCP server answered something that is not a render".to_owned()
        }
        code => format!("the Council MCP server answered HTTP {code}"),
    };
    outcome.set("failed", "", &detail);
    None
}

fn query(call: &Call, place: &Place, reader: &Reader) -> String {
    let event = call.event;
    let facts = git_facts::of_file(&place.file).unwrap_or_else(|refusal| {
        call.log.step(&format!("branch not measured: {refusal}"));
        git_facts::Facts::default()
    });
    let session_tree = git_facts::session_tree_id(&reader.session_dir, &event.cwd, &facts);
    let spawner = plain(
        call.hook
            .env
            .get("AI_COUNCIL_SPAWNER_SESSION_ID")
            .unwrap_or(""),
        b".",
    );
    let agent = plain(&event.reader.agent_id, b"");
    let base = reader_base::measured(&facts.root, || default_branches(call, place));
    let held = render::held(&reader.window, now());
    let mut pairs = vec![
        ("path", place.path.as_str()),
        ("branch", facts.branch.as_str()),
        ("session_id", event.session_id.as_str()),
        ("agent_id", agent.as_str()),
        ("tree", facts.tree_id.as_str()),
        ("session_tree", session_tree.as_str()),
        ("spawner_session", spawner.as_str()),
        ("base", base.as_str()),
    ];
    if !held.is_empty() {
        pairs.push(("held", held.as_str()));
    }
    project::query_string(&pairs)
}

/// Council's default branch of each of the project's repositories, from the cache the placement of a
/// file outside the session keeps — one question to Council in ten minutes, not one per call.
fn default_branches(call: &Call, place: &Place) -> Option<Vec<(String, String)>> {
    placement::project_default_branches(&placement::Asked {
        env: call.hook.env,
        config: &call.config,
        dir: &place.dir,
        project: &place.project,
        allowance: reader_base::DEFAULTS_FOR,
    })
}

/// An identity that rides the query only as a plain name: letters, digits, `_`, `-` and `also`.
fn plain(text: &str, also: &[u8]) -> String {
    let ok = text
        .bytes()
        .all(|b| b.is_ascii_alphanumeric() || b"_-".contains(&b) || also.contains(&b));
    if ok {
        text.to_owned()
    } else {
        String::new()
    }
}

fn body_ask<'a>(
    call: &'a Call,
    place: &'a Place,
    reader: &'a Reader,
    budget: u64,
) -> render::Ask<'a> {
    let env = call.hook.env;
    let digits = |name: &str| {
        env.get(name)
            .filter(|v| v.bytes().all(|b| b.is_ascii_digit()))
            .and_then(|v| v.parse().ok())
    };
    render::Ask {
        project: &place.project.id,
        place: &place.checkout,
        budget,
        inline: Some(channels(call).beside.chars_to_ask()),
        spent: render::spent_so_far(&reader.session_dir),
        limits_max_age: digits("AI_COUNCIL_DELIVERY_LIMITS_TTL_S"),
        window: Some(&reader.window),
        now: now(),
    }
}

fn now() -> i64 {
    let since = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH);
    since.map_or(0, |d| i64::try_from(d.as_secs()).unwrap_or(0))
}

/// `hook_handle_read_failure`: a 404 drops the project's cached resolution and says nothing; the rest
/// print their notice as the bash hook printed it — plain output, beside the call.
fn read_failed(call: &Call, place: &Place, status: &str, endpoint: &str) {
    if status == "404" {
        let name = project_name(call, &place.dir);
        let _ = std::fs::remove_file(project::resolution_file(
            &call.places.state_root,
            &place.dir,
            &name,
        ));
        call.log.step(&format!(
            "404 → invalidated project cache for {name}; staying silent"
        ));
        return;
    }
    let timeout = call
        .hook
        .env
        .get("AI_COUNCIL_TIMEOUT")
        .unwrap_or("5")
        .to_owned();
    let log_file = call.places.log_file.display().to_string();
    let calling = delivery::Calling {
        retries: call.config.retries,
        timeout: &timeout,
        log_file: &log_file,
        away: delivery::remembered_away(&call.config, endpoint),
    };
    let scope = format!("Read context for {}", place.path);
    if let Some(notice) = delivery::read_failure_notice(&scope, status, &calling) {
        let _ = io::stdout().write_all(notice.as_bytes());
    }
}

/// The text beside the call when it fits the channel, else parked whole for the drain.
pub(super) fn hand_over(
    call: &Call,
    reader: &Reader,
    rendered: &Rendered,
    counts: bool,
    outcome: &mut Outcome,
) {
    let message = rendered.message();
    let size = message.chars().count() as u64;
    call.log
        .step(&format!("render received ({size} characters)"));
    if message.is_empty() {
        call.log.step("the render had nothing to say");
        return outcome.set("empty", "", "");
    }
    let channels = channels(call);
    let fits = channels.beside.holds(message);
    if !fits && channels.wide.is_none() {
        return too_large(call, reader, channels.beside, outcome);
    }
    seen::mark(&reader.window, &reader.key);
    delivery::charge(&reader.session_dir, size, counts);
    if !fits && park(call, reader, rendered, size, outcome) {
        return;
    }
    print_beside(call, reader, rendered, fits, outcome);
}

/// The render beside the call; committed to the reader's window only when it went out whole.
fn print_beside(
    call: &Call,
    reader: &Reader,
    rendered: &Rendered,
    whole: bool,
    outcome: &mut Outcome,
) {
    emit(
        call,
        &Reply::said(rendered.message().to_owned(), rendered.receipt.clone()),
    );
    outcome.set("inline", "", "");
    if whole {
        ledger::commit_conventions(&rendered.conventions, &reader.window, now());
        ledger::commit_knowledge(&rendered.knowledge, &reader.window, now());
    }
    ledger::file_render_report(
        &rendered.report,
        &reader.session_dir.join("render-outbox"),
        &reader.item,
    );
}

/// A render the agent's channel does not carry whole, for an agent with no drain to queue it for:
/// none of it is printed, nothing is marked as seen — the agent is told the file has context and
/// how to read it.
fn too_large(call: &Call, reader: &Reader, beside: Channel, outcome: &mut Outcome) {
    let carried = format!("{} {}", beside.limit, beside.unit_name());
    emit(
        call,
        &Reply::text(format!(
            "AI Council: the context for {path} is larger than this agent's channel carries ({carried}), \
             even when asked for that size, so none of it is shown here — nothing was cut or summarised. \
             Read it with brief_me_on(\"{path}\").",
            path = reader.path
        )),
    );
    call.log.step(&format!(
        "context larger than the channel's {carried} — not printed"
    ));
    outcome.set(
        "failed",
        "",
        &format!("the context is larger than this agent's channel carries ({carried})"),
    );
}

fn park(
    call: &Call,
    reader: &Reader,
    rendered: &Rendered,
    size: u64,
    outcome: &mut Outcome,
) -> bool {
    let queue = reader.agent_dir.join("pending-delivery");
    if !ledger::park(
        &queue,
        &reader.item,
        rendered.message(),
        rendered,
        reader.gate_marker.as_deref(),
    ) {
        call.log
            .step("could not queue context — printing inline, the client may evict the tail");
        return false;
    }
    emit(call, &Reply::text(stand_in(&reader.path, size)));
    call.log.step(&format!(
        "context queued whole ({size} characters) -> {}",
        queue.join(&reader.item).display()
    ));
    outcome.set("queued", &reader.item, &format!("{size} characters"));
    ledger::file_render_report(
        &rendered.report,
        &reader.session_dir.join("render-parked"),
        &reader.item,
    );
    true
}

/// What the agent is told in place of a parked text: what it is and which calls carry the queue —
/// nothing that could be mistaken for the material itself.
fn stand_in(path: &str, size: u64) -> String {
    format!(
        "AI Council: the context for {path} is {size} characters — more than this channel carries, so it is \
         queued WHOLE and arrives with your next Read, Bash, Edit, MultiEdit or Write call, and with no \
         other tool. Nothing was shortened or left out; there is no summary here to act on."
    )
}

//! `council-hooks mcp-bridge`: the local stdio ↔ streamable-HTTP bridge to Council's mcp-server
//! (AF-347, ADR-090, HK-3.4). A service subcommand, not a hook: the
//! client starts it as a stdio MCP server and talks to it for the whole session.
//!
//! Why it exists: registered over HTTP, the client cannot tell the server which session is calling
//! (header templates are resolved before the client mints its session id). A stdio server is a CHILD
//! of the client, so the session reaches it through process descent — the marker the SessionStart hook
//! keeps under the client's pid (`session.rs`). The pid is this process's parent, never `CLAUDE_PID`,
//! which in a nested launch names an OUTER client.
//!
//! The bridge is a transport: every message goes up as it came, except the client's answers to the one
//! question the bridge asks it itself — `roots/list`, which folders it works in (`workplace.rs`). What
//! it adds is only what this side can know, beside the call: the session, source, tree, branch and run-kind
//! headers, what git says about an absolute path a tool call names (`paths.rs`), and the files a
//! `store_knowledge_files` call names,
//! read here so their text never passes through the model (`local_files.rs`, ADR-225). The headers are
//! attribution, not authentication.
//!
//! The branch is measured on every tool call and not once at start-up (`session::branch_of`): the
//! server can place a write on the caller's line only if somebody measured it, and the hooks measure
//! it only when a file is opened — a session's first write otherwise landed as knowledge of the
//! project with "the branch was not measured" (defect 09173aad).
//!
//! Registered with `--self-update` — for an agent Council puts no hooks into — it first detaches the
//! install's check against Council, the one `self-update` hands over (HK-D21): nothing else would
//! keep that machine current. Without the flag it leaves that to the agent's session-start hook.
//!
//! It never holds the agent (HK-7.44): anything but a tool call waits at most the short limit, and
//! while Council cannot answer, the bridge answers for it (`stand_in.rs`, `alone.rs`).

mod alone;
mod discover;
pub mod local_files;
mod paths;
mod session;
mod stand_in;
mod upstream;
mod workplace;

use std::io::{BufRead, Write};
use std::path::PathBuf;
use std::sync::atomic::AtomicBool;
use std::sync::{Arc, Mutex};
use std::thread::{self, JoinHandle};
use std::time::{Duration, Instant};

use serde_json::{json, Value};

use crate::env::Env;
use crate::process;
use session::SessionNamer;
use upstream::{Limits, SendError, Upstream};
use workplace::Workplace;

pub use paths::{absolute_paths_in, PATH_FACTS_META};
pub use stand_in::STAND_IN_META;
pub use upstream::{
    read_sse, BRANCH_HEADER, RUN_KIND, RUN_KIND_HEADER, SESSION_ID_HEADER, SESSION_SOURCE_HEADER,
    TREE_HEADER,
};

/// Socket-level inactivity limit for a tool call: it bounds silence, not duration.
const DEFAULT_TIMEOUT: Duration = Duration::from_secs(600);
/// The most anything but a tool call may take, connecting included; also how often the bridge asks
/// again while Council is away. mcp-server answers `tools/list` in 0.02–0.7 s (2026-12-08).
const DEFAULT_SHORT: Duration = Duration::from_secs(5);

/// Printed with every failure to reach the server, so the way back comes in the same breath.
const ROLLBACK_HINT: &str = "to go back to the direct HTTP registration (which works, but records \
    every call unattributed), re-run the installer with AI_COUNCIL_MCP_TRANSPORT=http";

const UPSTREAM_ERROR: i64 = -32001;

/// Say something a person will find: a stdio server's stderr is what `/mcp` shows.
fn log(message: &str) {
    let mut stderr = std::io::stderr().lock();
    let _ = writeln!(stderr, "ai-council bridge: {message}");
    let _ = stderr.flush();
}

/// The flag a registration gives the bridge of an agent Council puts no hooks into: nothing else
/// would ever check that install against Council (HK-D21).
pub const SELF_UPDATE: &str = "--self-update";

pub fn run(env: &Env, args: &[String]) -> i32 {
    if args.iter().any(|arg| arg == SELF_UPDATE) {
        // Before the bridge's own setup, which may refuse: the install is kept current regardless.
        let said = crate::hooks::self_update::detach_check();
        if said.starts_with("check not started") {
            log(&format!(
                "the install was not checked for a newer Council: {said}"
            ));
        }
    }
    let Some(bridge) = build(env) else {
        return 1;
    };
    bridge.recall_away();
    bridge.pump();
    0
}

struct Bridge {
    upstream: Upstream,
    /// Where the client works: the folder it started this process in, or the roots it named.
    workplace: Arc<Workplace>,
    /// `~` of the paths a call names, from the environment the client gave.
    home: PathBuf,
    out: Mutex<()>,
    /// Whether the stand-in answers for Council (`alone.rs`), and with what cause.
    alone: AtomicBool,
    cause: Mutex<String>,
    short: Duration,
    /// The machine's memory that Council is away, shared by every bridge and hook asking it.
    away: crate::away::Away,
}

fn build(env: &Env) -> Option<Arc<Bridge>> {
    let url = url_of(env);
    if url.is_empty() {
        log(&format!(
            "AI_COUNCIL_MCP_URL is not set, so there is nowhere to forward to. {ROLLBACK_HINT}."
        ));
        return None;
    }
    let token = bearer(env);
    if token.is_empty() {
        log("no AI_COUNCIL_API_TOKEN in the environment — upstream calls will be rejected");
    }
    let workplace = Arc::new(Workplace::started_in(
        std::env::current_dir().unwrap_or_default(),
    ));
    let limits = Limits {
        short: seconds(env, "AI_COUNCIL_MCP_BRIDGE_HANDSHAKE_S", DEFAULT_SHORT),
        silence: seconds(env, "AI_COUNCIL_MCP_BRIDGE_TIMEOUT_S", DEFAULT_TIMEOUT),
    };
    let upstream = Upstream::new(url, token, namer(env), limits, Arc::clone(&workplace));
    Some(Arc::new(Bridge {
        upstream,
        workplace,
        home: PathBuf::from(env.home().unwrap_or("")),
        out: Mutex::new(()),
        alone: AtomicBool::new(false),
        cause: Mutex::new(String::new()),
        short: limits.short,
        away: alone::memory(env, &url_of(env)),
    }))
}

fn url_of(env: &Env) -> String {
    env.get("AI_COUNCIL_MCP_URL")
        .unwrap_or("")
        .trim()
        .to_owned()
}

fn seconds(env: &Env, name: &str, default: Duration) -> Duration {
    env.get(name)
        .and_then(|text| text.trim().parse::<f64>().ok())
        .filter(|seconds| seconds.is_finite() && *seconds > 0.0)
        .map_or(default, Duration::from_secs_f64)
}

/// The namer of the client this process is a child of: its parent, or the nearest of the parent's
/// ancestors running the same program (`process::kin`) — never `CLAUDE_PID`. Read once: this
/// process's ancestors cannot change.
fn namer(env: &Env) -> SessionNamer {
    let line = process::own_parent().map(process::kin).unwrap_or_default();
    let candidates = line
        .into_iter()
        .map(|pid| session::Candidate {
            marker: session::marker_path(env, pid),
            signature: process::start_signature(pid).unwrap_or_default(),
        })
        .collect();
    SessionNamer::new(candidates)
}

fn bearer(env: &Env) -> String {
    let token = env
        .get("AI_COUNCIL_MCP_TOKEN")
        .or_else(|| env.get("AI_COUNCIL_API_TOKEN"))
        .unwrap_or("")
        .trim();
    if token.is_empty() || token.to_lowercase().starts_with("bearer ") {
        token.to_owned()
    } else {
        format!("Bearer {token}")
    }
}

impl Bridge {
    /// Read until the client goes away, a thread per message: the client pipelines calls, and a
    /// serial pump would put one slow tool in front of every quick one.
    fn pump(self: &Arc<Self>) {
        let mut threads: Vec<JoinHandle<()>> = Vec::new();
        let mut stdin = std::io::stdin().lock();
        let mut line = Vec::new();
        while stdin.read_until(b'\n', &mut line).unwrap_or(0) > 0 {
            let message = line.trim_ascii().to_vec();
            line.clear();
            if message.is_empty() || self.screened(&message) {
                continue;
            }
            let bridge = Arc::clone(self);
            threads.push(thread::spawn(move || bridge.handle(message)));
            threads.retain(|thread| !thread.is_finished());
        }
        let deadline = Instant::now() + Duration::from_secs(5);
        while threads.iter().any(|thread| !thread.is_finished()) && Instant::now() < deadline {
            thread::sleep(Duration::from_millis(10));
        }
    }

    /// Read here, in the order the client wrote: whether `message` asks the client about its roots
    /// (asked before the message goes on, so no request can slip past the wait), and whether it IS the
    /// client's answer — taken, never forwarded.
    fn screened(self: &Arc<Self>, message: &[u8]) -> bool {
        let Ok(parsed) = serde_json::from_slice::<Value>(message) else {
            return false;
        };
        if Workplace::is_answer(&parsed) {
            let workplace = Arc::clone(&self.workplace);
            thread::spawn(move || workplace.take_answer(&parsed));
            return true;
        }
        if let Some(question) = self.workplace.question_for(&parsed) {
            self.write(&question);
        }
        false
    }

    fn write(&self, message: &str) {
        let payload = message.trim();
        if payload.is_empty() {
            return;
        }
        let _held = self
            .out
            .lock()
            .unwrap_or_else(|poisoned| poisoned.into_inner());
        let mut stdout = std::io::stdout().lock();
        let _ = writeln!(stdout, "{payload}");
        let _ = stdout.flush();
    }

    /// Forward one client message. A REQUEST is answered even when the server's reply ends without
    /// answering it, or the client would wait out its own idle timeout (measured: 1 800 s).
    fn handle(self: &Arc<Self>, raw: Vec<u8>) {
        let mut parsed: Option<Value> = serde_json::from_slice(&raw).ok();
        let (id, is_request) = request_id(parsed.as_ref());
        if let Some(message) = &parsed {
            self.note_initialize(message, &raw);
        }
        if self.answered_here(parsed.as_ref(), id.as_ref()) {
            return;
        }
        if is_request && !is_initialize(parsed.as_ref()) {
            self.workplace.settled();
        }
        let long = is_tool_call(parsed.as_ref());
        let raw = match parsed.as_mut() {
            Some(message) => self.prepared(message, raw),
            None => raw,
        };
        // A tool call may write knowledge, so it carries the LINE its checkout is on — read here,
        // when the call is made, because the server has no other source until this session's first
        // file operation reports one (`session::branch_of`, defect 09173aad). The handshake and the
        // listing write nothing and pay no git run.
        let branch = if long {
            session::branch_of(&self.workplace.place().dir)
        } else {
            String::new()
        };
        let codex_thread = parsed.as_ref().and_then(session::codex_thread_id);
        let messages = match self.upstream.send(&raw, long, &branch, codex_thread) {
            Ok(messages) => messages,
            Err(why) => return self.fail(parsed.as_ref(), id.as_ref(), &why, long),
        };
        self.council_answered();
        self.deliver(&messages, is_request, id.as_ref());
    }

    /// What Council said goes to the client, and a request it did not answer is answered here.
    fn deliver(&self, messages: &[String], is_request: bool, id: Option<&Value>) {
        for message in messages {
            self.write(message);
        }
        if let (true, Some(id)) = (is_request, id) {
            if !answers(messages, id) {
                self.unanswered(id);
            }
        }
    }

    /// The client's `initialize`, kept for a session repair, and the revision it negotiated.
    fn note_initialize(&self, message: &Value, raw: &[u8]) {
        if !is_initialize(Some(message)) {
            return;
        }
        self.workplace.note_initialize(message);
        let version = message
            .pointer("/params/protocolVersion")
            .map(text_of)
            .unwrap_or_default();
        let codex = message
            .pointer("/params/clientInfo/name")
            .and_then(Value::as_str)
            == Some(session::CODEX_CLIENT);
        self.upstream.note_client_initialize(&version, raw, codex);
    }

    /// What goes up: `raw`, or the message re-encoded with the files and the path facts it was given.
    ///
    /// A message larger than mcp-server accepts goes out with its files refused by size — sent whole it
    /// would be cut off by a 413 mid-upload. The size measured is that of what is sent.
    fn prepared(&self, message: &mut Value, raw: Vec<u8>) -> Vec<u8> {
        let files = self.with_local_files(message);
        if !paths::with_path_facts(message, &self.workplace.place().dir) && !files {
            return raw;
        }
        let Some(encoded) = encoded(message) else {
            return raw;
        };
        if !files || encoded.len() <= local_files::MAX_MESSAGE_BYTES {
            return encoded;
        }
        log(&format!(
            "a {} call is {} bytes encoded; its files are not sent",
            local_files::KNOWLEDGE_FILES_TOOL,
            encoded.len()
        ));
        if let Some(Value::Object(sent)) = files_meta(message) {
            local_files::refused_for_size(sent, encoded.len());
        }
        self::encoded(message).unwrap_or(raw)
    }

    /// Put beside a `store_knowledge_files` call the files it names; whether it was one.
    ///
    /// What it does not do: decide anything about the entry. It reads, refuses here what may not leave
    /// the machine, and the server assembles the body and refuses in words; a refused file still goes
    /// up, so the agent reads why instead of an entry with a file missing.
    fn with_local_files(&self, message: &mut Value) -> bool {
        let Some(params) = paths::tool_call_params(message) else {
            return false;
        };
        if params.get("name").and_then(Value::as_str) != Some(local_files::KNOWLEDGE_FILES_TOOL) {
            return false;
        }
        let dir = self.workplace.place().dir;
        let reader = local_files::Reader {
            session_dir: &dir,
            home: &self.home,
        };
        let sent = reader.read_for_call(params.get("arguments").unwrap_or(&Value::Null));
        for entry in sent.values() {
            if let Some(rule) = entry.pointer("/refused/rule").and_then(Value::as_str) {
                log(&format!("{}: not sent ({rule})", text_of(&entry["shown"])));
            }
        }
        let mut meta = match params.remove("_meta") {
            Some(Value::Object(meta)) => meta,
            _ => serde_json::Map::new(),
        };
        meta.insert(
            local_files::KNOWLEDGE_FILES_META.to_owned(),
            Value::Object(sent),
        );
        params.insert("_meta".to_owned(), Value::Object(meta));
        true
    }

    /// Not `fail`: the server was reached and stopped mid-reply, so "could not reach" would be false.
    fn unanswered(&self, id: &Value) {
        log(&format!(
            "upstream closed the reply to request {id} without answering it"
        ));
        let message = format!(
            "ai-council bridge: {} closed its reply to this call without answering it — most likely \
             mcp-server restarted mid-call. Whether the call ran is unknown: repeat a read, check before \
             repeating a write.",
            self.upstream.url()
        );
        self.write(&error_reply(id, &message));
    }

    fn fail(
        self: &Arc<Self>,
        message: Option<&Value>,
        id: Option<&Value>,
        why: &SendError,
        long: bool,
    ) {
        log(&format!(
            "upstream request failed ({}): {why}",
            self.upstream.url()
        ));
        // A notification has no reply to fail; stderr is all there is.
        let Some(id) = id else {
            return;
        };
        if let Some(reply) = discover::unknown_to_the_server(message, id, why) {
            return self.write(&reply);
        }
        let os = std::env::consts::OS;
        if let Some(cause) = stand_in::unreachable(why, long, self.upstream.url(), os) {
            self.go_alone(cause);
            return self.write(&self.stand_in_reply(message, id));
        }
        let message = format!(
            "ai-council bridge could not reach {}: {why}. {ROLLBACK_HINT}.",
            self.upstream.url()
        );
        self.write(&error_reply(id, &message));
    }
}

/// The message's id, and whether it waits for an answer: a response the client sends to a server
/// request carries an id too; only a message with a method waits.
fn request_id(message: Option<&Value>) -> (Option<Value>, bool) {
    let id = message
        .and_then(|message| message.get("id"))
        .cloned()
        .filter(|id| !id.is_null());
    let waits = id.is_some() && message.is_some_and(|message| message.get("method").is_some());
    (id, waits)
}

fn is_initialize(message: Option<&Value>) -> bool {
    message
        .and_then(|message| message.get("method"))
        .and_then(Value::as_str)
        == Some("initialize")
}

fn is_tool_call(message: Option<&Value>) -> bool {
    message
        .and_then(|message| message.get("method"))
        .and_then(Value::as_str)
        == Some("tools/call")
}

fn calls_the_stand_in(message: &Value) -> bool {
    message.get("method").and_then(Value::as_str) == Some("tools/call")
        && message.pointer("/params/name").and_then(Value::as_str) == Some(stand_in::TOOL)
}

/// The message as it goes up; a failure is said, and the caller sends what it was given instead.
fn encoded(message: &Value) -> Option<Vec<u8>> {
    serde_json::to_vec(message)
        .map_err(|error| {
            log(&format!(
                "could not encode a tool call ({error}); sent as it came"
            ))
        })
        .ok()
}

/// The files the bridge put beside a call, to refuse them after the message is measured.
fn files_meta(message: &mut Value) -> Option<&mut Value> {
    message.pointer_mut(&format!(
        "/params/_meta/{}",
        local_files::KNOWLEDGE_FILES_META
            .replace('~', "~0")
            .replace('/', "~1")
    ))
}

fn error_reply(id: &Value, message: &str) -> String {
    json!({"jsonrpc": "2.0", "id": id, "error": {"code": UPSTREAM_ERROR, "message": message}})
        .to_string()
}

fn text_of(value: &Value) -> String {
    match value {
        Value::String(text) => text.clone(),
        Value::Null => String::new(),
        other => other.to_string(),
    }
}

/// Whether one of `messages` is the JSON-RPC response to request `id`, alone or in a batch.
fn answers(messages: &[String], id: &Value) -> bool {
    messages
        .iter()
        .filter_map(|message| serde_json::from_str::<Value>(message).ok())
        .any(|parsed| {
            let items = match parsed {
                Value::Array(items) => items,
                single => vec![single],
            };
            items.iter().any(|item| {
                item.get("id") == Some(id)
                    && (item.get("result").is_some() || item.get("error").is_some())
            })
        })
}

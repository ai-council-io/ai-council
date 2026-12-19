//! One streamable-HTTP endpoint, plus what the transport wants echoed back to it: the protocol
//! revision the client negotiated and the session id the server issued.
//!
//! A streamable-http session belongs to the SERVER PROCESS, so every deploy of mcp-server answers the
//! id held here with 404. That one failure is repaired, once, and only when there was an id to drop:
//! the client's own `initialize` is replayed verbatim, then `notifications/initialized`, then the call
//! (a transport that never shook hands refuses everything with 400). A repair that cannot complete
//! reports the ORIGINAL 404, the error a person can act on. A 404 is a refusal at the door, so the
//! replay cannot double a side effect. Decision: `knowledge/decision/493c309e1e624740893aaa43a9153b8e`.
//!
//! A repair means a new server process, which may list other tools: it is remembered until the
//! bridge has told the client (`take_repaired`).
//!
//! Two limits: a request may take `Limits::short` in all, except a tool call, which may run as long
//! as the socket is not silent for `Limits::silence`; connecting never takes longer than the short one.
//!
//! What it cannot do: tell a stream cut mid-reply from one that ended — the reader returns what
//! arrived, and the bridge answers a request the messages do not answer.

use std::fmt;
use std::io::{BufRead, BufReader, ErrorKind, Read};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::time::Duration;

use ureq::tls::{RootCerts, TlsConfig};
use ureq::Agent;

use super::log;
use super::session::SessionNamer;
use super::workplace::Workplace;

pub const SESSION_ID_HEADER: &str = "X-AI-Council-Session-ID";
pub const SESSION_SOURCE_HEADER: &str = "X-AI-Council-Session-Source";
pub const TREE_HEADER: &str = "X-AI-Council-Tree";
pub const BRANCH_HEADER: &str = "X-AI-Council-Branch";
pub const RUN_KIND_HEADER: &str = "X-AI-Council-Run-Kind";
/// The bridge is what the installer registers for a person's interactive client.
pub const RUN_KIND: &str = "interactive";

const INITIALIZED_NOTIFICATION: &[u8] =
    br#"{"jsonrpc":"2.0","method":"notifications/initialized"}"#;

/// Why a request produced no messages.
#[derive(Debug)]
pub enum SendError {
    /// The server answered with this status, 400 or above.
    Status(u16),
    /// No connection was made — the name did not resolve, the connection was refused, the host or
    /// network unreachable, or the connect timed out — so the request never left.
    Unreached(String),
    /// The connection was made and no answer came: the transport's own words.
    Transport(String),
}

/// How long the server may take: see the module.
#[derive(Clone, Copy)]
pub struct Limits {
    pub short: Duration,
    pub silence: Duration,
}

impl fmt::Display for SendError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            SendError::Status(code) => {
                let reason = ureq::http::StatusCode::from_u16(*code)
                    .ok()
                    .and_then(|status| status.canonical_reason())
                    .unwrap_or("");
                write!(f, "HTTPError: HTTP Error {code}: {reason}")
            }
            SendError::Unreached(words) | SendError::Transport(words) => {
                write!(f, "URLError: {words}")
            }
        }
    }
}

#[derive(Default)]
struct Held {
    protocol_version: String,
    session_id: String,
    client_initialize: Vec<u8>,
    codex: bool,
    /// The bridge answered the client's `initialize` itself (`stand_in.rs`), so the server has not
    /// shaken hands with this client: the first request that reaches it goes after a handshake.
    handshake_owed: bool,
}

pub struct Upstream {
    url: String,
    token: String,
    workplace: Arc<Workplace>,
    namer: SessionNamer,
    agent: Agent,
    held: Mutex<Held>,
    /// One owed handshake at a time: calls go out from a thread each.
    paying: Mutex<()>,
    short: Duration,
    /// A session was repaired since the bridge last asked: the server process is a new one.
    repaired: AtomicBool,
}

impl Upstream {
    pub fn new(
        url: String,
        token: String,
        namer: SessionNamer,
        limits: Limits,
        workplace: Arc<Workplace>,
    ) -> Self {
        let tls = TlsConfig::builder()
            .root_certs(RootCerts::from(crate::tls::trust_anchors()))
            .build();
        // No pool: every request on a connection of its own. A kept connection may be closing as the
        // next request goes out (the server's keep-alive timeout, a restart), and that call would fail
        // as "could not reach" with nothing wrong (knowledge/note/dd6c7ea0ee094578a1d84fd9d2c82094).
        let agent = Agent::config_builder()
            .tls_config(tls)
            .http_status_as_error(false)
            .timeout_per_read(Some(limits.silence))
            .timeout_connect(Some(limits.short))
            .max_idle_connections(0)
            .max_idle_connections_per_host(0)
            .build()
            .into();
        Self {
            url,
            token,
            workplace,
            namer,
            agent,
            held: Mutex::new(Held::default()),
            paying: Mutex::new(()),
            short: limits.short,
            repaired: AtomicBool::new(false),
        }
    }

    /// Whether a session was repaired since the last time this was asked.
    pub fn take_repaired(&self) -> bool {
        self.repaired.swap(false, Ordering::SeqCst)
    }

    pub fn url(&self) -> &str {
        &self.url
    }

    fn held(&self) -> std::sync::MutexGuard<'_, Held> {
        self.held
            .lock()
            .unwrap_or_else(|poisoned| poisoned.into_inner())
    }

    /// Remember the protocol revision the CLIENT negotiated, and its `initialize` frame verbatim.
    pub fn note_client_initialize(&self, version: &str, raw: &[u8], codex: bool) {
        let mut held = self.held();
        if !version.is_empty() {
            held.protocol_version = version.to_owned();
        }
        held.client_initialize = raw.to_vec();
        held.codex = codex;
    }

    fn headers(&self, branch: &str, codex_thread: Option<&str>) -> Vec<(&'static str, String)> {
        let (session, source) =
            codex_thread.map_or_else(|| self.namer.current(), |id| (id.to_owned(), "spawner"));
        let mut headers = vec![
            ("Content-Type", "application/json".to_owned()),
            ("Accept", "application/json, text/event-stream".to_owned()),
            ("Authorization", self.token.clone()),
            // Always sent, "none" included: "a bridge cannot name the session" and "no bridge" differ.
            (SESSION_SOURCE_HEADER, source.to_owned()),
            (RUN_KIND_HEADER, RUN_KIND.to_owned()),
        ];
        // Never sent empty: an empty value would read as "the session ''".
        if !session.is_empty() {
            headers.push((SESSION_ID_HEADER, session));
        }
        let tree = self.workplace.place().tree;
        if !tree.is_empty() {
            headers.push((TREE_HEADER, tree));
            // Beside the tree it was measured in, and only there: a branch with no tree names a line
            // the server cannot say where belongs. Measured for THIS call by `mod.rs` (defect 09173aad).
            if !branch.is_empty() {
                headers.push((BRANCH_HEADER, branch.to_owned()));
            }
        }
        let held = self.held();
        if !held.protocol_version.is_empty() {
            headers.push(("mcp-protocol-version", held.protocol_version.clone()));
        }
        if !held.session_id.is_empty() {
            headers.push(("mcp-session-id", held.session_id.clone()));
        }
        headers
    }

    /// The server has not seen the client's `initialize`: the bridge answered it.
    pub fn owe_handshake(&self) {
        self.held().handshake_owed = true;
    }

    /// POST one JSON-RPC message — `long` for a tool call — and return the messages that came back.
    /// `branch` is the line the caller's checkout was on when the call was made, or "" — it rides
    /// beside the tree header and only for a request that can write (`mod.rs`). See the module for
    /// the one retry.
    pub fn send(
        &self,
        raw: &[u8],
        long: bool,
        branch: &str,
        codex_thread: Option<&str>,
    ) -> Result<Vec<String>, SendError> {
        let codex_thread = codex_thread.filter(|_| long && self.held().codex);
        self.pay_owed_handshake()?;
        match self.send_once(raw, long, branch, codex_thread) {
            Err(SendError::Status(404)) => {
                let stale = std::mem::take(&mut self.held().session_id);
                if stale.is_empty() || !self.reinitialise() {
                    return Err(SendError::Status(404));
                }
                self.repaired.store(true, Ordering::SeqCst);
                self.send_once(raw, long, branch, codex_thread)
            }
            answer => answer,
        }
    }

    /// A fresh handshake so the replay is not refused at the door; `false` sends the caller back to
    /// the 404 that started the repair. The handshake's answer is read and DISCARDED.
    fn reinitialise(&self) -> bool {
        if self.held().client_initialize.is_empty() {
            log("session repair skipped: the client never sent an initialize to replay");
            return false;
        }
        if let Err(why) = self.handshake() {
            log(&format!("session repair could not re-handshake: {why}"));
            return false;
        }
        true
    }

    /// The handshake the stand-in owes the server, before anything else goes up; its failure is
    /// the request's, so a refusal by macOS is met again as the same refusal.
    fn pay_owed_handshake(&self) -> Result<(), SendError> {
        let _one = self
            .paying
            .lock()
            .unwrap_or_else(|poisoned| poisoned.into_inner());
        if !self.held().handshake_owed {
            return Ok(());
        }
        self.handshake()?;
        self.held().handshake_owed = false;
        Ok(())
    }

    /// The client's own `initialize`, replayed verbatim, then `notifications/initialized`.
    fn handshake(&self) -> Result<(), SendError> {
        let initialize = self.held().client_initialize.clone();
        self.send_once(&initialize, false, "", None)?;
        self.send_once(INITIALIZED_NOTIFICATION, false, "", None)?;
        Ok(())
    }

    fn send_once(
        &self,
        raw: &[u8],
        long: bool,
        branch: &str,
        codex_thread: Option<&str>,
    ) -> Result<Vec<String>, SendError> {
        let mut request = self.agent.post(&self.url);
        for (name, value) in self.headers(branch, codex_thread) {
            request = request.header(name, value);
        }
        if !long {
            request = request.config().timeout_global(Some(self.short)).build();
        }
        let response = request.send(raw).map_err(failure)?;
        let status = response.status().as_u16();
        if status >= 400 {
            return Err(SendError::Status(status));
        }
        if let Some(issued) = header(&response, "mcp-session-id").filter(|id| !id.is_empty()) {
            self.held().session_id = issued;
        }
        let event_stream = header(&response, "content-type")
            .is_some_and(|kind| kind.to_lowercase().contains("text/event-stream"));
        let reader = response.into_body().into_reader();
        if event_stream {
            return read_sse(BufReader::new(reader));
        }
        read_whole(reader)
    }
}

/// `Unreached` for a failure to connect, as `http::failure` tells them apart.
fn failure(error: ureq::Error) -> SendError {
    use std::io::ErrorKind;
    use ureq::Timeout;
    let unreached = match &error {
        ureq::Error::HostNotFound | ureq::Error::ConnectionFailed => true,
        ureq::Error::Timeout(Timeout::Resolve | Timeout::Connect) => true,
        ureq::Error::Io(io) => matches!(
            io.kind(),
            ErrorKind::ConnectionRefused
                | ErrorKind::AddrNotAvailable
                | ErrorKind::NetworkUnreachable
                | ErrorKind::HostUnreachable
        ),
        _ => false,
    };
    if unreached {
        SendError::Unreached(error.to_string())
    } else {
        SendError::Transport(error.to_string())
    }
}

fn header(response: &ureq::http::Response<ureq::Body>, name: &str) -> Option<String> {
    let value = response.headers().get(name)?;
    value.to_str().ok().map(str::to_owned)
}

fn read_whole(mut reader: impl Read) -> Result<Vec<String>, SendError> {
    let mut body = Vec::new();
    reader
        .read_to_end(&mut body)
        .map_err(|error| SendError::Transport(error.to_string()))?;
    let text = String::from_utf8_lossy(&body);
    let text = text.trim();
    // 202 for a notification: accepted, nothing to say.
    Ok(if text.is_empty() {
        Vec::new()
    } else {
        vec![text.to_owned()]
    })
}

/// The JSON-RPC messages of an SSE stream: `data:` lines, joined with newlines within an event; a
/// blank line ends an event; `event:`, `id:` and comments are furniture. A stream that breaks off
/// reads as ended — what arrived is returned — except when the socket fell silent past the limit.
pub fn read_sse(mut reader: impl BufRead) -> Result<Vec<String>, SendError> {
    let mut messages = Vec::new();
    let mut data: Vec<String> = Vec::new();
    let mut line = Vec::new();
    loop {
        line.clear();
        match reader.read_until(b'\n', &mut line) {
            Ok(0) => break,
            Ok(_) => sse_line(&line, &mut data, &mut messages),
            Err(error) if error.kind() == ErrorKind::TimedOut => {
                return Err(SendError::Transport(error.to_string()));
            }
            Err(_) => break,
        }
    }
    if !data.is_empty() {
        messages.push(data.join("\n"));
    }
    Ok(messages)
}

fn sse_line(raw: &[u8], data: &mut Vec<String>, messages: &mut Vec<String>) {
    let text = String::from_utf8_lossy(raw);
    let line = text.trim_end_matches(['\r', '\n']);
    if line.is_empty() {
        if !data.is_empty() {
            messages.push(std::mem::take(data).join("\n"));
        }
        return;
    }
    if line.starts_with(':') {
        return;
    }
    let (field, value) = line.split_once(':').unwrap_or((line, ""));
    if field == "data" {
        data.push(value.strip_prefix(' ').unwrap_or(value).to_owned());
    }
}

#[cfg(test)]
mod tests {
    use std::io::{BufRead, BufReader, Read, Write};
    use std::net::TcpListener;
    use std::sync::{Arc, Mutex};
    use std::time::Duration;

    use super::{Limits, SessionNamer, Upstream, Workplace};

    /// A server that answers every POST with a JSON result and records the bodies, in order.
    fn recording_server() -> (String, Arc<Mutex<Vec<String>>>) {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let url = format!("http://{}/mcp", listener.local_addr().unwrap());
        let bodies = Arc::new(Mutex::new(Vec::new()));
        let seen = Arc::clone(&bodies);
        std::thread::spawn(move || {
            for stream in listener.incoming().flatten() {
                let mut reader = BufReader::new(stream);
                let body = request_body(&mut reader);
                seen.lock()
                    .unwrap()
                    .push(String::from_utf8_lossy(&body).into_owned());
                let answer = r#"{"jsonrpc":"2.0","id":1,"result":{}}"#;
                let _ = write!(
                    reader.get_mut(),
                    "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nmcp-session-id: s1\r\n\
                     Content-Length: {}\r\nConnection: close\r\n\r\n{answer}",
                    answer.len()
                );
            }
        });
        (url, bodies)
    }

    fn request_body(reader: &mut BufReader<std::net::TcpStream>) -> Vec<u8> {
        let mut length = 0;
        let mut line = String::new();
        while reader.read_line(&mut line).unwrap_or(0) > 2 {
            let lower = line.to_lowercase();
            if let Some(value) = lower.strip_prefix("content-length:") {
                length = value.trim().parse().unwrap_or(0);
            }
            line.clear();
        }
        let mut body = vec![0; length];
        let _ = reader.read_exact(&mut body);
        body
    }

    fn upstream(url: String) -> Upstream {
        let namer = SessionNamer::new(Vec::new());
        Upstream::new(
            url,
            String::new(),
            namer,
            Limits {
                short: Duration::from_secs(5),
                silence: Duration::from_secs(5),
            },
            Arc::new(Workplace::started_in(std::path::PathBuf::new())),
        )
    }

    const INITIALIZE: &str = r#"{"jsonrpc":"2.0","id":0,"method":"initialize","params":{}}"#;
    const LIST: &str = r#"{"jsonrpc":"2.0","id":1,"method":"tools/list"}"#;

    #[test]
    fn a_handshake_the_bridge_answered_is_made_before_the_first_request_that_reaches_council() {
        let (url, bodies) = recording_server();
        let upstream = upstream(url);
        upstream.note_client_initialize("2025-06-18", INITIALIZE.as_bytes(), false);
        upstream.owe_handshake();
        upstream.send(LIST.as_bytes(), false, "", None).unwrap();
        upstream.send(LIST.as_bytes(), false, "", None).unwrap();
        let methods: Vec<String> = bodies
            .lock()
            .unwrap()
            .iter()
            .map(|body| {
                serde_json::from_str::<serde_json::Value>(body).unwrap()["method"].to_string()
            })
            .collect();
        assert_eq!(
            methods,
            [
                "\"initialize\"",
                "\"notifications/initialized\"",
                "\"tools/list\"",
                "\"tools/list\""
            ]
        );
    }

    #[test]
    fn nothing_is_owed_when_the_server_answered_the_handshake_itself() {
        let (url, bodies) = recording_server();
        let upstream = upstream(url);
        upstream.note_client_initialize("2025-06-18", INITIALIZE.as_bytes(), false);
        upstream.send(LIST.as_bytes(), false, "", None).unwrap();
        assert_eq!(bodies.lock().unwrap().len(), 1);
    }
}

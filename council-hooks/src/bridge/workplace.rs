//! Where the client works: the folder and the working tree the bridge names on every request.
//!
//! First the folder the client started this process in. A client that declares the MCP `roots`
//! capability is then asked `roots/list` — after `notifications/initialized` and again on
//! `notifications/roots/list_changed` — and a non-empty answer replaces it: VS Code starts a server
//! from the user's `mcp.json` in `HOME`, not in the project, and names the project only there
//! (knowledge/note/6049fb388a5248c789425ca6eb3911ca, measured 2026-12-04).
//!
//! What it does not do: pick one of several trees. Roots in two different trees name no tree — which
//! line a write belongs to is the agent's choice (HK-D25), not this process's guess. An empty answer is
//! "unknown" (Crush declares `roots` and answers `[]`), so the started-in folder stays. A root that is
//! not a local `file://` folder (VS Code Remote, UNC) is not measured.

use std::collections::BTreeSet;
use std::path::{Path, PathBuf};
use std::sync::{Condvar, Mutex, MutexGuard};
use std::time::{Duration, Instant};

use serde_json::{json, Value};

use super::session;

/// How long a request waits for the client's answer about its roots. VS Code and Claude Code answer
/// within milliseconds; a client that never answers holds requests this long once, then never again.
pub const ROOTS_WAIT: Duration = Duration::from_secs(2);

/// The ids of the bridge's own questions: strings, so a server request — numbered — cannot collide.
const QUESTION: &str = "ai-council-bridge/roots/";

#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct Place {
    pub dir: PathBuf,
    /// `hook_tree_id` of the place's tree, or "" when none is named.
    pub tree: String,
}

#[derive(Default)]
struct State {
    place: Place,
    declared: bool,
    asked: u64,
    /// When the latest question was asked, while its answer is awaited.
    waiting: Option<Instant>,
}

pub struct Workplace {
    started: Place,
    state: Mutex<State>,
    answered: Condvar,
}

impl Workplace {
    /// The folder the client started this process in, and its tree.
    pub fn started_in(dir: PathBuf) -> Self {
        let tree = if dir.as_os_str().is_empty() {
            String::new()
        } else {
            session::tree_id(&dir)
        };
        let started = Place { dir, tree };
        let state = State {
            place: started.clone(),
            ..State::default()
        };
        Self {
            started,
            state: Mutex::new(state),
            answered: Condvar::new(),
        }
    }

    fn state(&self) -> MutexGuard<'_, State> {
        self.state
            .lock()
            .unwrap_or_else(|poisoned| poisoned.into_inner())
    }

    pub fn place(&self) -> Place {
        self.state().place.clone()
    }

    /// Remember whether the client's `initialize` declared `roots`: only then may it be asked.
    pub fn note_initialize(&self, initialize: &Value) {
        let declared = initialize.pointer("/params/capabilities/roots").is_some();
        self.state().declared = declared;
    }

    /// The question to write to the client for this message of its, if it calls for one.
    pub fn question_for(&self, message: &Value) -> Option<String> {
        let method = message.get("method").and_then(Value::as_str)?;
        let mut state = self.state();
        let asks = match method {
            "notifications/initialized" => state.declared,
            "notifications/roots/list_changed" => true,
            _ => false,
        };
        if !asks {
            return None;
        }
        state.asked += 1;
        state.waiting = Some(Instant::now());
        let id = format!("{QUESTION}{}", state.asked);
        Some(json!({"jsonrpc": "2.0", "id": id, "method": "roots/list"}).to_string())
    }

    /// Whether `message` is the client's answer to one of the bridge's questions — never forwarded.
    pub fn is_answer(message: &Value) -> bool {
        message.get("method").is_none()
            && message
                .get("id")
                .and_then(Value::as_str)
                .is_some_and(|id| id.starts_with(QUESTION))
    }

    /// Take the client's answer: the place moves to its roots when it is the latest question's.
    pub fn take_answer(&self, message: &Value) {
        let folders: Vec<PathBuf> = message
            .pointer("/result/roots")
            .and_then(Value::as_array)
            .map(|roots| {
                roots
                    .iter()
                    .filter_map(|root| root.get("uri").and_then(Value::as_str))
                    .filter_map(local_folder)
                    .collect()
            })
            .unwrap_or_default();
        let place = place_of(&folders, &self.started);
        let latest = format!("{QUESTION}{}", self.state().asked);
        let mut state = self.state();
        if message.get("id").and_then(Value::as_str) != Some(latest.as_str()) {
            return;
        }
        state.place = place;
        state.waiting = None;
        self.answered.notify_all();
    }

    /// Wait for the awaited answer, at most what is left of `ROOTS_WAIT` since the question.
    pub fn settled(&self) {
        let mut state = self.state();
        while let Some(since) = state.waiting {
            let Some(left) = ROOTS_WAIT.checked_sub(since.elapsed()) else {
                state.waiting = None;
                super::log("the client did not answer roots/list; the folder it started the bridge in stays");
                return;
            };
            state = self
                .answered
                .wait_timeout(state, left)
                .unwrap_or_else(|poisoned| poisoned.into_inner())
                .0;
        }
    }
}

/// The place `folders` name: one folder — it and its tree; several — the one tree they share, or none.
fn place_of(folders: &[PathBuf], started: &Place) -> Place {
    if folders.is_empty() {
        return started.clone();
    }
    let trees: BTreeSet<String> = folders
        .iter()
        .map(|folder| session::tree_id(folder))
        .filter(|tree| !tree.is_empty())
        .collect();
    if trees.len() > 1 {
        super::log(&format!(
            "the client works in {} trees; none is named until a call says which",
            trees.len()
        ));
    }
    let tree = match trees.len() {
        1 => trees.into_iter().next().unwrap_or_default(),
        _ => String::new(),
    };
    let dir = match folders {
        [only] => only.clone(),
        _ => started.dir.clone(),
    };
    Place { dir, tree }
}

/// The local folder a `file://` URI names, or `None` for any other URI.
pub fn local_folder(uri: &str) -> Option<PathBuf> {
    let rest = uri.strip_prefix("file://")?;
    let slash = rest.find('/')?;
    let host = &rest[..slash];
    if !host.is_empty() && !host.eq_ignore_ascii_case("localhost") {
        return None;
    }
    let decoded = percent_decoded(&rest[slash..])?;
    let bytes = decoded.as_bytes();
    let drive = bytes.len() >= 3 && bytes[1].is_ascii_alphabetic() && bytes[2] == b':';
    let path = if drive { &decoded[1..] } else { &decoded[..] };
    Some(Path::new(path).to_path_buf())
}

fn percent_decoded(text: &str) -> Option<String> {
    let bytes = text.as_bytes();
    let mut out = Vec::with_capacity(bytes.len());
    let mut at = 0;
    while at < bytes.len() {
        if bytes[at] == b'%' {
            let hex = text.get(at + 1..at + 3)?;
            out.push(u8::from_str_radix(hex, 16).ok()?);
            at += 3;
        } else {
            out.push(bytes[at]);
            at += 1;
        }
    }
    String::from_utf8(out).ok()
}

#[cfg(test)]
mod tests {
    use std::path::PathBuf;

    use super::local_folder;

    #[test]
    fn a_file_uri_names_its_folder_as_the_client_spelled_it() {
        let cases = [
            ("file:///home/a/work", Some("/home/a/work")),
            ("file:///home/a/my%20work", Some("/home/a/my work")),
            ("file://localhost/srv/x", Some("/srv/x")),
            ("file:///c%3A/Users/a/work", Some("c:/Users/a/work")),
            ("file:///C:/Users/a", Some("C:/Users/a")),
            ("file:///%D0%BF%D1%80", Some("/пр")),
            ("file://server/share/x", None),
            ("vscode-remote://ssh-remote+h/home/a", None),
            ("file:///bad%zz", None),
            ("file://", None),
        ];
        for (uri, folder) in cases {
            assert_eq!(local_folder(uri), folder.map(PathBuf::from), "{uri}");
        }
    }
}

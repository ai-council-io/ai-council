//! The bridge while Council cannot answer (HK-7.44): it answers the client itself, at once, with
//! the cause (`stand_in.rs`); one thread knocks every short limit; the first answer from Council —
//! or a session repaired onto a new server process (defect ae7d7d85) — tells the client its tools
//! changed, so it lists Council's real ones without reconnecting.
//!
//! The machine remembers that Council is away (`crate::away`, shared with the hooks): an agent that
//! starts several bridges — DeepSeek Harness asks `server/discover` through one and `initialize`
//! through the next (2026-12-08) — would otherwise wait the short limit in each. A bridge that
//! recalls it answers at once and knocks like the one that wrote it; the first that finds Council
//! back forgets it.
//!
//! What it does not do: forward what the client sends while Council is away. A notification has no
//! one to reach, and a server that comes back gets the client's handshake replayed (`Upstream`'s
//! owed handshake) before anything else.

use std::sync::atomic::Ordering;
use std::sync::Arc;
use std::thread;

use serde_json::{json, Value};

use super::{log, stand_in, Bridge};
use crate::away::Away;
use crate::env::Env;
use crate::places::{self, STATE_ROOT};

/// The id of the bridge's own knock: a response to it never reaches the client.
const KNOCK_ID: &str = "ai-council-bridge/knock";

/// What the machine remembers of the Council at `url`.
pub(super) fn memory(env: &Env, url: &str) -> Away {
    Away::of(&places::resolved(env, STATE_ROOT), url)
}

impl Bridge {
    /// Council did not answer with `cause`: the stand-in answers from now on, and one thread knocks.
    pub(super) fn go_alone(self: &Arc<Self>, cause: String) {
        *self
            .cause
            .lock()
            .unwrap_or_else(|poisoned| poisoned.into_inner()) = cause.clone();
        self.remember_away(&cause);
        if self.alone.swap(true, Ordering::SeqCst) {
            return;
        }
        log(&format!(
            "{cause} The bridge answers for it and asks again every {:.0} s.",
            self.short.as_secs_f64()
        ));
        let bridge = Arc::clone(self);
        thread::spawn(move || bridge.knock());
    }

    /// A bridge started while the machine remembers Council away goes away at once.
    pub(super) fn recall_away(self: &Arc<Self>) {
        if let Some(cause) = self.away.recalled() {
            self.go_alone(cause);
        }
    }

    /// Best effort, written whole: a bridge that cannot write it waits once more, as before.
    fn remember_away(&self, cause: &str) {
        self.away.remember(cause);
    }

    /// The stand-in's answer to `message`; an `initialize` it answers is a handshake the server owes.
    pub(super) fn stand_in_reply(&self, message: Option<&Value>, id: &Value) -> String {
        let method = message.and_then(|message| message.get("method"));
        if method.and_then(Value::as_str) == Some("initialize") {
            self.upstream.owe_handshake();
        }
        let cause = self
            .cause
            .lock()
            .unwrap_or_else(|poisoned| poisoned.into_inner())
            .clone();
        stand_in::reply(message, id, &cause).to_string()
    }

    /// Whether the bridge answered `message` itself: a call of the stand-in's tool asks Council
    /// again, and anything else waits for nobody while Council is away.
    pub(super) fn answered_here(
        self: &Arc<Self>,
        message: Option<&Value>,
        id: Option<&Value>,
    ) -> bool {
        if let (Some(message), Some(id)) = (message, id) {
            if super::calls_the_stand_in(message) {
                self.ask_again(message, id);
                return true;
            }
        }
        self.answered_while_away(message, id)
    }

    /// While Council is away, a request is answered by the stand-in at once and anything else is
    /// dropped; whether that happened.
    fn answered_while_away(&self, message: Option<&Value>, id: Option<&Value>) -> bool {
        if !self.alone.load(Ordering::SeqCst) {
            return false;
        }
        let waits = message.is_some_and(|message| message.get("method").is_some());
        if let (true, Some(id)) = (waits, id) {
            self.write(&self.stand_in_reply(message, id));
        }
        true
    }

    /// Council answered: after the stand-in, or on a server process the session was repaired onto,
    /// the client lists its tools again.
    pub(super) fn council_answered(&self) {
        let was_away = self.alone.swap(false, Ordering::SeqCst);
        let repaired = self.upstream.take_repaired();
        if was_away {
            self.away.forget();
            log("Council answers again; the client is told its tools changed");
        } else if repaired {
            log("a new mcp-server process answers; the client is told its tools may have changed");
        }
        if was_away || repaired {
            self.write(stand_in::TOOLS_CHANGED);
        }
    }

    /// A call of the stand-in's tool asks the server again, with a request the server knows.
    fn ask_again(self: &Arc<Self>, message: &Value, id: &Value) {
        match self.upstream.send(&listing(id), false, "", None) {
            Ok(_) => {
                self.council_answered();
                self.write(&stand_in::reachable_again(id).to_string());
            }
            Err(why) => self.fail(Some(message), Some(id), &why, false),
        }
    }

    /// Ask every short limit until Council answers anything of its own — a refusal too: a server
    /// that refuses is there, and its words reach the client on the client's next request.
    fn knock(&self) {
        let os = std::env::consts::OS;
        while self.alone.load(Ordering::SeqCst) {
            thread::sleep(self.short);
            let knocked = self
                .upstream
                .send(&listing(&json!(KNOCK_ID)), false, "", None);
            match knocked
                .err()
                .map(|why| stand_in::unreachable(&why, false, self.upstream.url(), os))
            {
                // Still away: the machine's memory is kept fresh while a bridge knocks.
                Some(Some(cause)) => self.remember_away(&cause),
                _ => return self.council_answered(),
            }
        }
    }
}

fn listing(id: &Value) -> Vec<u8> {
    json!({"jsonrpc": "2.0", "id": id, "method": "tools/list"})
        .to_string()
        .into_bytes()
}

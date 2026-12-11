//! The adapters: one per hook dialect, chosen by the agent a registration names. The dialect is
//! read from the agent's record in the registry the program carries (`agents.json`,
//! `levels.hooks.dialect`, written for the hook path by `build.rs` as `agents::AGENT_HOOKS`), so
//! which agent speaks which dialect is written once.
//!
//! What it does not do: guess the agent from the environment. `CLAUDECODE=1` is inherited by every
//! child of a Claude Code session, Codex's hooks included (knowledge/note/857f48710f5c41f7b63d10bf9c94cfe5).

pub mod amp;
pub mod antigravity;
pub mod claude;
mod claude_clients;
mod claude_codebuddy;
mod claude_copilot;
mod claude_desktop;
mod claude_devin;
mod claude_factory;
mod claude_foreign;
mod claude_gates;
mod claude_junie;
mod claude_kimi;
mod claude_kiro;
mod claude_lacks;
mod claude_profiles;
mod claude_trae;
pub mod claude_transcripts;
pub mod cline;
pub mod codebuddy_record;
pub mod copilot_record;
pub mod crush;
pub mod cursor;
pub mod dsh;
pub mod factory_record;
pub mod gemini;
pub mod goose;
pub mod grok;
pub mod hermes;
pub mod junie_record;
pub mod kilo;
pub mod kimi_record;
pub mod openclaw;
pub mod opencode;
pub mod pi;

use std::path::Path;

use serde_json::Value;

use crate::agents::{AgentHooks, AGENT_HOOKS};
use crate::functions::Lack;

use crate::hook::{Agent, Dialect};

/// The agent `id` and its dialect, or why this program cannot speak to it — in words, for the
/// person who reads the hook's error.
pub fn for_agent(id: &str) -> Result<(Agent, Box<dyn Dialect>), String> {
    let record = AGENT_HOOKS
        .iter()
        .find(|record| record.id == id)
        .ok_or_else(|| {
            format!("no agent {id:?} in the registry this program carries (council-hooks agents lists them)")
        })?;
    let agent = Agent {
        id: id.to_owned(),
        name: record.name.to_owned(),
    };
    if let Some(why) = no_hooks(record) {
        return Err(why);
    }
    let dialect = adapter(&agent, record.dialect)?;
    Ok((agent, dialect))
}

/// Why the agent's hooks level gives a hook nothing to run in, or None when it is supported.
fn no_hooks(record: &AgentHooks) -> Option<String> {
    let (name, id) = (record.name, record.id);
    match record.status {
        "supported" => None,
        "absent" => Some(format!("{name} ({id}) has no hooks: {}", record.why)),
        _ => Some(format!(
            "{name} ({id}): its hooks are not known yet (where to find out: {})",
            record.look_in
        )),
    }
}

fn adapter(agent: &Agent, dialect: &str) -> Result<Box<dyn Dialect>, String> {
    match dialect {
        "claude" => claude::Claude::for_agent(agent).map(|it| Box::new(it) as Box<dyn Dialect>),
        "grok" => Ok(Box::new(grok::Grok)),
        "cursor" => Ok(Box::new(cursor::Cursor)),
        "crush" => Ok(Box::new(crush::Crush)),
        "dsh" => Ok(Box::new(dsh::Dsh)),
        "hermes" => Ok(Box::new(hermes::Hermes)),
        "pi" => Ok(Box::new(pi::Pi::for_agent(&agent.id))),
        "antigravity" => Ok(Box::new(antigravity::Antigravity)),
        "gemini" => Ok(Box::new(gemini::Gemini)),
        "goose" => Ok(Box::new(goose::Goose)),
        "opencode" => Ok(Box::new(opencode::Opencode)),
        "kilo" => Ok(Box::new(kilo::Kilo)),
        "openclaw" => Ok(Box::new(openclaw::Openclaw)),
        "amp" => Ok(Box::new(amp::Amp)),
        "cline" => Ok(Box::new(cline::Cline)),
        other => Err(format!(
            "{} ({}) speaks the {other:?} hook dialect, which this program has no adapter for yet",
            agent.name, agent.id
        )),
    }
}

/// The hooks of the program the agent's adapter cannot serve, each with the kind of gap and why —
/// declared beside each adapter (HK invariant 11) and said by `council-hooks agents --found`. A key `<hook>` is a hook the
/// agent cannot run, and it is not registered; a key `<hook>:<part>` is a part of a hook that runs
/// there, missing (Codex's telemetry has no session end). Empty for an agent the program has no
/// adapter for: there no hook of the program runs at all, and the hooks level says so.
pub fn lacks(id: &str) -> &'static [Lack] {
    let Some(record) = AGENT_HOOKS.iter().find(|record| record.id == id) else {
        return &[];
    };
    match record.dialect {
        "antigravity" => antigravity::LACKS,
        "gemini" => gemini::LACKS,
        "goose" => goose::LACKS,
        "hermes" => hermes::LACKS,
        "opencode" => opencode::LACKS,
        "kilo" => kilo::LACKS,
        "openclaw" => openclaw::LACKS,
        "amp" => amp::LACKS,
        "cline" => cline::LACKS,
        "pi" => pi::lacks(id),
        "claude" => claude::lacks(id),
        "grok" => grok::LACKS,
        "cursor" => cursor::LACKS,
        "crush" => crush::LACKS,
        "dsh" => dsh::LACKS,
        _ => &[],
    }
}

/// What is said of the agent's whole hooks level beside what it lacks: why its hooks are not checked
/// live, for an adapter or a profile built without a recording of the agent (HK-D14, HK-D22, HK-D24); None
/// for the others.
pub fn unverified(id: &str) -> Option<&'static str> {
    let record = AGENT_HOOKS.iter().find(|record| record.id == id)?;
    match record.dialect {
        "cursor" => Some(cursor::UNVERIFIED),
        "amp" => Some(amp::UNVERIFIED),
        "claude" => claude::unverified(id),
        _ => None,
    }
}

/// The string at `path` in the payload, when it is a string.
fn text_at(payload: &Value, path: &[&str]) -> Option<String> {
    path.iter()
        .try_fold(payload, |at, key| at.get(key))
        .and_then(Value::as_str)
        .map(str::to_owned)
}

/// A tool's path as the agent gave it, made absolute from the session's directory when relative.
fn absolute(cwd: &str, path: &str) -> String {
    if path.is_empty() || Path::new(path).is_absolute() || cwd.is_empty() {
        return crate::path_text::forward(path);
    }
    crate::path_text::forward(&Path::new(cwd).join(path).to_string_lossy())
}

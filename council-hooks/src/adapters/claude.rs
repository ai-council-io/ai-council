//! The Claude dialect: Claude Code's payload, event names and answer format, which Codex, Qwen Code,
//! GitHub Copilot CLI, Factory Droid, CodeBuddy, Devin, Kiro, Kimi Code, Trae and Junie speak too. What
//! differs between them is data — a profile per agent (`claude_profiles`, HK invariant 11): what each
//! agent calls its tools and their fields, which field names the session's directory and a turn,
//! whether the prompt event repeats inside a turn, and the form of an answer that reaches the model
//! (`claude_copilot` for Copilot's, `claude_devin` for Devin's, `claude_kiro` for Kiro's, `claude_kimi`
//! for Kimi's, `claude_trae` for Trae's). The prompt is read as a string or, as Kimi hands it, as a
//! list of content parts.
//!
//! Every profile is taken from payloads the agent itself handed a recording hook
//! (`tests/payloads/<agent>/`, HK-7.7), except Devin's, Kiro's and Trae's: written from their documentation
//! and code, and said to be unchecked (HK-D22; Trae's, HK-D23). An agent the registry puts in this dialect
//! but whose payload has been neither recorded nor read off its documentation is refused rather than
//! read by analogy.
//!
//! Another agent that runs Claude Code's hooks (Cursor, Grok Build, Devin, Trae) is recognised by
//! `claude_foreign`, and the hook steps aside; an agent's own Council hooks are read by its adapter.
//!
//! What it does not do: render an answer the recording did not show reaching the model. Plain
//! stdout on UserPromptSubmit was seen reaching the model in Claude Code, Codex, Qwen Code and
//! Factory Droid; the envelope on the tool events in Claude Code and, after a call only, in Droid.

use serde_json::{json, Value};

use super::absolute;
use super::claude_copilot;
use super::claude_devin;
use super::claude_foreign::{foreign_caller, imported};
use super::claude_kimi;
use super::claude_kiro;
use super::claude_lacks;
use super::claude_profiles::{Answer, Profile, Use, PROFILES};
use super::claude_trae;
use crate::channel::Channels;
use crate::event::{Event, Inbound, Moment, Reader, Reply, ToolCall, ToolKind};
use crate::functions::Lack;
use crate::gate_reader::GateReader;
use crate::hook::{Agent, Dialect};
use crate::json::{answer_text, field};
use crate::process::ClientProcess;
use crate::transcript::Form;

/// What the program cannot do for an agent read through this dialect (HK invariant 11).
pub fn lacks(agent: &str) -> &'static [Lack] {
    claude_lacks::of(agent)
}

/// Why the agent's profile is not checked live, when it was built from the agent's documentation.
pub fn unverified(agent: &str) -> Option<&'static str> {
    PROFILES
        .iter()
        .find(|profile| profile.agent == agent)
        .and_then(|profile| profile.unverified)
}

pub struct Claude {
    profile: &'static Profile,
}

impl Claude {
    pub fn for_agent(agent: &Agent) -> Result<Self, String> {
        PROFILES
            .iter()
            .find(|profile| profile.agent == agent.id)
            .map(|profile| Self { profile })
            .ok_or_else(|| {
                format!(
                    "{} ({}) speaks Claude Code's hook dialect, but no payload of it has been \
                     recorded, so this program does not read it yet",
                    agent.name, agent.id
                )
            })
    }

    fn event(&self, payload: Value) -> Event {
        let name = field(&payload, "hook_event_name");
        let prompt = prompt_of(&payload["prompt"]);
        Event {
            moment: self.moment_of(&name, prompt.as_deref().unwrap_or_default()),
            session_id: field(&payload, "session_id"),
            turn_id: field(&payload, self.profile.turn_field),
            permission_mode: field(&payload, "permission_mode"),
            held_before: payload["stop_hook_active"].as_bool() == Some(true),
            tool: self.tool_of(&payload),
            cwd: field(&payload, self.profile.dir_field),
            prompt,
            reader: Reader {
                call_id: field(&payload, self.profile.call_field),
                agent_id: field(&payload, "agent_id"),
                transcript: field(&payload, "transcript_path"),
                agent_type: field(&payload, "agent_type"),
            },
            name,
            payload,
        }
    }

    fn moment_of(&self, name: &str, prompt: &str) -> Moment {
        match name {
            "UserPromptSubmit" if self.continues_a_turn(prompt) => Moment::Continuation,
            "SessionStart" => Moment::SessionStart,
            "UserPromptSubmit" => Moment::Prompt,
            "PreToolUse" => Moment::BeforeTool,
            "PostToolUse" => Moment::AfterTool,
            "Stop" => Moment::TurnEnd,
            "SessionEnd" => Moment::SessionEnd,
            _ => Moment::Other,
        }
    }

    /// A prompt event the agent raised itself: an empty one before a request that continues a turn,
    /// or one carrying a held turn's reason back.
    fn continues_a_turn(&self, prompt: &str) -> bool {
        (self.profile.prompt_repeats && prompt.is_empty())
            || self
                .profile
                .held_prompt
                .is_some_and(|head| prompt.starts_with(head))
    }

    fn tool_of(&self, payload: &Value) -> Option<ToolCall> {
        let name = field(payload, "tool_name");
        if name.is_empty() {
            return None;
        }
        let used = self.profile.tools.iter().find(|(tool, _)| *tool == name);
        let kind = used.map_or(ToolKind::Other, |(_, how)| {
            kind_of(*how, payload, self.profile)
        });
        let result = self
            .profile
            .result_at
            .iter()
            .fold(payload, |at, key| &at[*key]);
        Some(ToolCall {
            name,
            kind,
            result: answer_text(result),
            input: payload["tool_input"].clone(),
        })
    }
}

impl Dialect for Claude {
    fn read(&self, text: &str) -> Inbound {
        if text.is_empty() {
            return Inbound::Empty;
        }
        // A payload that is not JSON reads as an empty document, as common.sh's JSON reader reads
        // it: it carries no field, so it is nobody's payload in particular.
        let payload = serde_json::from_str::<Value>(text).unwrap_or(Value::Null);
        let profile = self.profile;
        let foreign = profile
            .imported_by_payload
            .then(|| foreign_caller(text, &payload))
            .flatten()
            .or_else(|| imported(profile.client, profile.imported_by, &payload));
        match foreign {
            Some(caller) => Inbound::StepAside(caller),
            None => Inbound::Event(self.event(payload)),
        }
    }

    /// Every event carries text in this dialect: plain stdout on the prompt was seen reaching the
    /// model in all three agents, the envelope on the tool events in Claude Code.
    fn channels(&self) -> Option<Channels> {
        self.profile.channels
    }

    fn gate(&self) -> Option<&'static GateReader> {
        self.profile.gate
    }

    fn client(&self) -> Option<ClientProcess> {
        self.profile.client
    }

    fn transcript(&self) -> Option<&'static Form> {
        self.profile.transcript
    }

    fn failure_refuses(&self) -> bool {
        self.profile.failure_refuses
    }

    fn render(&self, event_name: &str, reply: &Reply) -> Option<String> {
        Some(match self.profile.answer {
            Answer::Claude => render(event_name, reply),
            Answer::TopLevel => claude_copilot::render(event_name, reply),
            Answer::Labelled => claude_devin::render(event_name, reply),
            Answer::Plain => claude_kiro::render(event_name, reply),
            Answer::Permission => claude_kimi::render(event_name, reply),
            Answer::ModelOnly => claude_trae::render(event_name, reply),
        })
    }
}

/// The prompt's text: a string as it stands, or the text of a list's `text` parts, one per line.
fn prompt_of(prompt: &Value) -> Option<String> {
    match prompt {
        Value::String(text) => Some(text.clone()),
        Value::Array(parts) => Some(
            parts
                .iter()
                .filter(|part| part["type"] == "text")
                .filter_map(|part| part["text"].as_str())
                .collect::<Vec<_>>()
                .join("\n"),
        ),
        _ => None,
    }
}

fn kind_of(how: Use, payload: &Value, profile: &Profile) -> ToolKind {
    let input = &payload["tool_input"];
    let path_field = profile.path_field;
    let cwd = field(payload, profile.dir_field);
    match how {
        Use::Shell => ToolKind::Shell {
            command: field(input, "command"),
        },
        Use::Write => ToolKind::Writes {
            paths: vec![absolute(&cwd, &field(input, path_field))],
        },
        Use::Read => ToolKind::Reads {
            path: absolute(&cwd, &field(input, path_field)),
        },
        Use::Patch => ToolKind::Writes {
            paths: patch_paths(&field(input, "command"))
                .map(|path| absolute(&cwd, path))
                .collect(),
        },
    }
}

/// The files a Codex patch adds, updates, deletes or moves to.
fn patch_paths(patch: &str) -> impl Iterator<Item = &str> {
    const HEADS: [&str; 4] = [
        "*** Add File: ",
        "*** Update File: ",
        "*** Delete File: ",
        "*** Move to: ",
    ];
    patch.lines().filter_map(|line| {
        HEADS
            .iter()
            .find_map(|head| line.strip_prefix(head))
            .map(str::trim)
    })
}

/// What the hook prints, as `hook_log_output` prints it. On the tool events the text rides in the
/// labelled JSON envelope, because plain stdout there is not acted on (hook_log.sh); elsewhere it
/// is the plain text the prompt receives, and the line for the person has no field to ride in.
pub fn render(event_name: &str, reply: &Reply) -> String {
    if let Some(out) = turn_end(event_name, reply) {
        return out;
    }
    let refusal = reply
        .refusal
        .as_deref()
        .filter(|why| !why.is_empty() && event_name == "PreToolUse");
    if reply.context.is_empty() && refusal.is_none() {
        return said_alone(event_name, reply);
    }
    match event_name {
        "PreToolUse" | "PostToolUse" => format!("{}\n", envelope(event_name, reply, refusal)),
        _ => format!("{}\n", reply.context),
    }
}

/// A held end of a turn — `decision: block` with the reason the model goes on from — or, where
/// nothing is held, the person's line in `systemMessage`; None for any other answer or event.
fn turn_end(event_name: &str, reply: &Reply) -> Option<String> {
    if event_name != "Stop" {
        return None;
    }
    if let Some(reason) = reply.hold.as_deref() {
        return Some(format!(
            "{}\n",
            json!({"decision": "block", "reason": reason})
        ));
    }
    let said = reply.said.as_deref().filter(|said| !said.is_empty())?;
    Some(format!("{}\n", json!({"systemMessage": said})))
}

/// A line for the person and nothing for the model, in `systemMessage`: on a tool event (the
/// delivery hook's correction of a lost hand-over) and at session start (`install-status`; Claude
/// Code shows it to the person and not to the model, measured on 2.1.327 —
/// `knowledge/note/58c685029c8a42b0911ac5bd0978259e`). Elsewhere nothing: plain stdout would reach
/// the model.
fn said_alone(event_name: &str, reply: &Reply) -> String {
    match (
        event_name,
        reply.said.as_deref().filter(|said| !said.is_empty()),
    ) {
        ("PreToolUse" | "PostToolUse" | "SessionStart", Some(said)) => {
            format!("{}\n", json!({"systemMessage": said}))
        }
        _ => String::new(),
    }
}

/// The labelled JSON a tool event's answer rides in: the text beside the call, the refusal of the
/// call when there is one, and the line the person sees.
fn envelope(event_name: &str, reply: &Reply, refusal: Option<&str>) -> Value {
    let mut specific = json!({"hookEventName": event_name});
    if !reply.context.is_empty() {
        specific["additionalContext"] = Value::from(reply.context.as_str());
    }
    if let Some(why) = refusal {
        specific["permissionDecision"] = Value::from("deny");
        specific["permissionDecisionReason"] = Value::from(why);
    }
    let mut out = json!({"hookSpecificOutput": specific});
    if let Some(said) = reply.said.as_deref().filter(|said| !said.is_empty()) {
        out["systemMessage"] = Value::from(said);
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    fn claude_code() -> Claude {
        Claude {
            profile: &PROFILES[0],
        }
    }

    #[test]
    fn a_prompt_that_mentions_a_foreign_key_is_still_claude_code() {
        let text = r#"{"session_id":"s-1","hook_event_name":"UserPromptSubmit","prompt":"see \"sessionId\""}"#;
        assert!(
            matches!(claude_code().read(text), Inbound::Event(event) if event.moment == Moment::Prompt)
        );
    }

    /// Claude Code does not repeat its prompt event, so an empty prompt is still a prompt there.
    #[test]
    fn only_an_agent_that_repeats_its_prompt_event_has_continuations() {
        let text = r#"{"session_id":"s-1","hook_event_name":"UserPromptSubmit","prompt":""}"#;
        assert!(
            matches!(claude_code().read(text), Inbound::Event(event) if event.moment == Moment::Prompt)
        );
    }

    #[test]
    fn a_patch_names_every_file_it_touches() {
        let patch =
            "*** Begin Patch\n*** Update File: a.rs\n@@\n-x\n+y\n*** Delete File: /abs/b.rs\n\
                     *** Update File: c.rs\n*** Move to: d.rs\n*** End Patch\n";
        let paths: Vec<&str> = patch_paths(patch).collect();
        assert_eq!(paths, ["a.rs", "/abs/b.rs", "c.rs", "d.rs"]);
        assert_eq!(absolute("/w", "a.rs"), "/w/a.rs");
        assert_eq!(absolute("/w", "/abs/b.rs"), "/abs/b.rs");
    }

    #[test]
    fn nothing_to_say_prints_nothing() {
        assert_eq!(render("PreToolUse", &Reply::default()), "");
    }
}

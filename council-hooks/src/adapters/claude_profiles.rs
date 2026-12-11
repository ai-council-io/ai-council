//! The agents read through the Claude dialect, one profile each (HK invariant 11): what each calls
//! its tools and their fields, which field names a turn, whether the prompt event repeats inside a
//! turn, the form of an answer that reaches the model, and what each channel carries. Every profile
//! is taken from payloads the agent itself handed a recording hook (`tests/payloads/<agent>/`), except
//! Devin's, Kiro's and Trae's, written from their documentation and code and said to be unchecked
//! (`unverified`, HK-D22, HK-D23).

use super::claude_clients::{
    CLAUDE_CODE_CLIENT, CODEBUDDY_CLIENT, CODEX_CLIENT, COPILOT_CLI_CLIENT, DEVIN_CLIENT,
    FACTORY_CLIENT, JUNIE_CLIENT, KIMI_CLIENT, KIRO_CLIENT, QWEN_CLIENT,
};
use super::claude_foreign::CLAUDE_CODE_IMPORTERS;
use super::claude_gates::{
    CLAUDE_CODE_GATE, CODEBUDDY_GATE, CODEX_GATE, COPILOT_GATE, FACTORY_GATE, JUNIE_GATE,
    KIMI_GATE, QWEN_GATE,
};
use super::claude_transcripts::{CLAUDE_CODE, CODEX, QWEN_CODE};
use super::codebuddy_record::CODEBUDDY;
use super::copilot_record::COPILOT_CLI;
use super::factory_record::FACTORY_DROID;
use super::junie_record::JUNIE_STATE;
use super::kimi_record::KIMI_CODE;
use crate::channel::{Channel, Channels};
use crate::gate_reader::GateReader;
use crate::process::{ClientProcess, Importer};
use crate::transcript::Form;

/// How a tool's input names what the call does.
#[derive(Debug, Clone, Copy)]
pub(super) enum Use {
    /// `tool_input.command` is a shell command.
    Shell,
    /// `tool_input.file_path` is written.
    Write,
    /// `tool_input.file_path` is read.
    Read,
    /// `tool_input.command` is a patch (`*** Add File: …`), its paths relative to the session.
    Patch,
}

/// The form of what a hook prints that reaches the model.
#[derive(Debug, Clone, Copy)]
pub(super) enum Answer {
    /// Plain stdout on the prompt and the session's start, the labelled envelope on tool events.
    Claude,
    /// A top-level `additionalContext` on every event (Copilot CLI).
    TopLevel,
    /// The labelled envelope on the prompt, the session's start and after a call, a refusal and a
    /// held turn as a top-level `decision: block`, nothing else (Devin, from its documentation).
    Labelled,
    /// Plain stdout on the prompt and the session's start, a refusal in `hookSpecificOutput`, a held
    /// turn as a top-level `decision: block`, nothing else (Kiro, from its own code).
    Plain,
    /// Plain stdout on the prompt only; a refusal and a held turn both as `hookSpecificOutput`'s
    /// permission decision `deny`, nothing else (Kimi Code).
    Permission,
    /// Claude Code's forms for the model and none for the person: no `systemMessage`, which the
    /// documentation does not name (Trae, from its documentation).
    ModelOnly,
}

pub(super) struct Profile {
    pub(super) agent: &'static str,
    pub(super) tools: &'static [(&'static str, Use)],
    /// The field of a file tool's input that names its file.
    pub(super) path_field: &'static str,
    /// The payload's field naming the session's directory, which a relative path is read from.
    pub(super) dir_field: &'static str,
    /// Where a finished call's answer to the model is in the payload.
    pub(super) result_at: &'static [&'static str],
    pub(super) answer: Answer,
    pub(super) turn_field: &'static str,
    /// The field naming a tool call as the agent's own record names it.
    pub(super) call_field: &'static str,
    /// The prompt event runs again, with an empty prompt, before each request that continues a turn.
    pub(super) prompt_repeats: bool,
    /// How the text of the prompt event starts that the agent raises with a held turn's reason: such
    /// an event continues the turn (None: a held turn raises no prompt event).
    pub(super) held_prompt: Option<&'static str>,
    /// What a tool call's hook text carries whole, measured on the agent (`None`: not measured).
    pub(super) channels: Option<Channels>,
    /// What the knowledge-base gate reads in the agent's files (`None`: not measured).
    pub(super) gate: Option<&'static GateReader>,
    /// How the agent writes its own session record (`None`: not recorded).
    pub(super) transcript: Option<&'static Form>,
    /// How the agent's client process is known to the hooks it starts (`None`: no hook needs it).
    pub(super) client: Option<ClientProcess>,
    /// Other agents that run this agent's registrations as their own, known by their process.
    pub(super) imported_by: &'static [Importer],
    /// Cursor and Grok Build run this agent's registrations (Claude Code's settings) and are known by
    /// their payload's own keys; no other agent's registrations are run by them, and a key of theirs
    /// can be an agent's own (CodeBuddy's `generation_id`).
    pub(super) imported_by_payload: bool,
    /// Why the profile is not checked live, when it was built from the agent's documentation rather
    /// than from payloads the agent handed a recording hook (HK-D22); None for a recorded one.
    pub(super) unverified: Option<&'static str>,
    /// A hook that fails refuses the agent's call (`hook::Dialect::failure_refuses`), as measured.
    pub(super) failure_refuses: bool,
}

/// The channels of an agent whose model reads nothing a hook puts beside a call before it runs, but a
/// refusal of the call whole (Factory Droid, CodeBuddy, Kimi Code): every render is queued whole and
/// handed over as a refusal, asked for the size Claude Code's refusal carries.
const REFUSAL_ONLY: Channels = Channels {
    beside: Channel::nothing(),
    wide: Some(Channel::chars(180_000)),
    hold: None,
};

pub(super) const PROFILES: &[Profile] = &[
    Profile {
        agent: "claude-code",
        tools: &[
            ("Bash", Use::Shell),
            ("Write", Use::Write),
            ("Edit", Use::Write),
            // Not in a recorded payload of 2.1.3xx; registered by the installer's matchers since the
            // bash hooks, whose tests drove it with `tool_input.file_path` as Edit has it.
            ("MultiEdit", Use::Write),
            ("Read", Use::Read),
        ],
        path_field: "file_path",
        dir_field: "cwd",
        result_at: &["tool_response"],
        answer: Answer::Claude,
        turn_field: "prompt_id",
        call_field: "tool_use_id",
        prompt_repeats: false,
        held_prompt: None,
        // Characters: 312 kept deliveries, the smallest dropped at 10 011; the refusal carried 208 732
        // whole (knowledge/note/f722c0bae1304452bf1002dc2aa2b858).
        channels: Some(Channels {
            beside: Channel::chars(8_000),
            wide: Some(Channel::chars(180_000)),
            hold: None,
        }),
        gate: Some(&CLAUDE_CODE_GATE),
        transcript: Some(&CLAUDE_CODE),
        client: Some(CLAUDE_CODE_CLIENT),
        imported_by: CLAUDE_CODE_IMPORTERS,
        imported_by_payload: true,
        unverified: None,
        failure_refuses: false,
    },
    super::claude_desktop::desktop(),
    Profile {
        agent: "codex",
        tools: &[("Bash", Use::Shell), ("apply_patch", Use::Patch)],
        path_field: "file_path",
        dir_field: "cwd",
        result_at: &["tool_response"],
        answer: Answer::Claude,
        turn_field: "turn_id",
        call_field: "tool_use_id",
        prompt_repeats: false,
        held_prompt: None,
        // Bytes, on 0.169.0: the text beside a call whole up to 9 999 and cut from 10 003, whatever
        // the model; the refusal's whole tool output 12 000 on a model outside Codex's catalog (48 000
        // on gpt-5.5) less its wrapper and the model's command — no wider than the text beside the
        // call, so nothing is worth queueing (knowledge/note/554010f0332e4c46839d6833220adc27). A
        // Stop hook's hold reason is cut at the same 10 000 bytes, whatever the model (measured
        // 2026-11-27, knowledge/note/25772a560c844e75988872e0fd76bf60, part 4).
        channels: Some(Channels {
            beside: Channel::bytes(9_900),
            wide: None,
            hold: Some(Channel::bytes(9_900)),
        }),
        gate: Some(&CODEX_GATE),
        transcript: Some(&CODEX),
        client: Some(CODEX_CLIENT),
        imported_by: &[],
        imported_by_payload: false,
        unverified: None,
        failure_refuses: false,
    },
    Profile {
        agent: "qwen-code",
        tools: &[
            ("run_shell_command", Use::Shell),
            ("write_file", Use::Write),
            ("edit", Use::Write),
            ("read_file", Use::Read),
        ],
        path_field: "file_path",
        dir_field: "cwd",
        result_at: &["tool_response"],
        answer: Answer::Claude,
        turn_field: "prompt_id",
        // Qwen records the model's id of the call (`call_N`); its `tool_use_id` is nowhere in the record.
        call_field: "tool_call_id",
        prompt_repeats: true,
        held_prompt: None,
        // On 0.25.0 a PreToolUse hook's text is appended to the tool's answer, `<` and `>` turned
        // into entities, and cut past 25 000 UTF-16 units (the default truncateToolOutputThreshold);
        // the margin is for another hook's text Qwen joins to it. A refusal is carried whole to
        // 190 000, but shares the 200 000 of the whole batch of calls, so nothing is queued for one
        // (knowledge/note/62db648273e746109d31d80eaeae8d23, 2026-11-27).
        channels: Some(Channels {
            beside: Channel::escaped_utf16(24_500),
            wide: None,
            hold: None,
        }),
        gate: Some(&QWEN_GATE),
        transcript: Some(&QWEN_CODE),
        client: Some(QWEN_CLIENT),
        imported_by: &[],
        imported_by_payload: false,
        unverified: None,
        failure_refuses: false,
    },
    Profile {
        agent: "copilot-cli",
        // Under Claude Code's event names Copilot 1.0.118 renames its tools to Claude Code's (bash,
        // view, create, edit) but keeps its own input, `path`, as the model gave it.
        tools: &[
            ("Bash", Use::Shell),
            ("Write", Use::Write),
            ("Edit", Use::Write),
            ("Read", Use::Read),
        ],
        path_field: "path",
        dir_field: "cwd",
        result_at: &["tool_result", "text_result_for_llm"],
        answer: Answer::TopLevel,
        // No field names the turn; this one is absent from every recorded payload.
        turn_field: "prompt_id",
        call_field: "tool_use_id",
        prompt_repeats: false,
        held_prompt: None,
        // The prompt's, PreToolUse's and a Stop hold's text reached the model whole to 400 000
        // characters (PostToolUse's is cut at 10 240, and no hook there talks to the model) —
        // knowledge/note/5ab4100d3b004539a002b3dd9cbcbe58, 2026-12-02. So a file's context goes
        // beside the call at the size Claude Code is handed one whole (its wide channel), nothing
        // is queued, and a held turn's checklist goes whole.
        channels: Some(Channels {
            beside: Channel::chars(180_000),
            wide: None,
            hold: None,
        }),
        // Copilot's record and MCP registration, measured on 1.0.118 (HK-7.37, 2026-12-03).
        gate: Some(&COPILOT_GATE),
        transcript: Some(&COPILOT_CLI),
        client: Some(COPILOT_CLI_CLIENT),
        imported_by: &[],
        imported_by_payload: false,
        unverified: None,
        // A PreToolUse hook that exited 1 or 101 refused the call; one that timed out did not.
        failure_refuses: true,
    },
    Profile {
        agent: "factory-droid",
        // Droid 1.25.0 names its tools its own way; a file tool's input is Claude Code's `file_path`,
        // which Droid requires absolute.
        tools: &[
            ("Execute", Use::Shell),
            ("Create", Use::Write),
            ("Edit", Use::Write),
            ("Read", Use::Read),
        ],
        path_field: "file_path",
        dir_field: "cwd",
        // A string: the answer the model got, as Droid gave it.
        result_at: &["tool_response"],
        // Plain stdout on the prompt and the session's start, the envelope after a call, a refusal and
        // a held turn's reason reached the model as in Claude Code; the envelope's text before a call
        // reached nothing (knowledge/note/4ea96b20bd0e48f6a15030c666a7eaba, part 4, 2026-12-02).
        answer: Answer::Claude,
        // No field names the turn or the call; these two are absent from every recorded payload (the
        // call's id is in the record — `FACTORY_DROID.called`).
        turn_field: "prompt_id",
        call_field: "tool_use_id",
        prompt_repeats: false,
        held_prompt: None,
        // The prompt's, a call's answer's, a refusal's and a held turn's text reached the model whole to
        // 400 000 characters each; the text beside a call before it runs, nothing (HK-7.38, part 2).
        channels: Some(REFUSAL_ONLY),
        // Droid's record and MCP registration, measured on 1.25.0 (HK-7.38, 2026-12-09); the payload
        // names no call, so its id is read from the record.
        gate: Some(&FACTORY_GATE),
        transcript: Some(&FACTORY_DROID),
        client: Some(FACTORY_CLIENT),
        imported_by: &[],
        imported_by_payload: false,
        unverified: None,
        failure_refuses: false,
    },
    Profile {
        agent: "codebuddy",
        // CodeBuddy 2.188.1 hands Claude Code's tool names and `file_path` as the model gave it.
        tools: &[
            ("Bash", Use::Shell),
            ("Write", Use::Write),
            ("Edit", Use::Write),
            ("Read", Use::Read),
        ],
        path_field: "file_path",
        dir_field: "cwd",
        // A string (Read, Write, Edit), an object (Bash) or the MCP result's content blocks.
        result_at: &["tool_response"],
        // Plain stdout on the prompt and the session's start, the envelope after a call, a refusal and
        // a held turn's reason reached the model as in Claude Code; the envelope's text before a call
        // reached nothing (knowledge/note/4ea96b20bd0e48f6a15030c666a7eaba, part 5, 2026-12-02).
        answer: Answer::Claude,
        // The request id CodeBuddy gives a turn: one value through the turn and its held continuation.
        turn_field: "generation_id",
        call_field: "tool_use_id",
        prompt_repeats: false,
        held_prompt: Some("Stop hook feedback:"),
        // The prompt's, a call's answer's, a refusal's and a held turn's text reached the model whole to
        // 400 000 characters each; the text beside a call before it runs, nothing (HK-7.35, part 5).
        channels: Some(REFUSAL_ONLY),
        // CodeBuddy's record and MCP registration, measured on 2.188.1 (HK-7.39, 2026-12-09); the payload
        // names the call as the record does (`tool_use_id` = `callId`).
        gate: Some(&CODEBUDDY_GATE),
        transcript: Some(&CODEBUDDY),
        client: Some(CODEBUDDY_CLIENT),
        imported_by: &[],
        imported_by_payload: false,
        unverified: None,
        failure_refuses: false,
    },
    Profile {
        agent: "devin",
        // From Devin CLI 3000.16.11's documentation and binary (HK-D22): its own tool names, a file
        // tool's input `file_path` as `edit`'s is. `apply_patch` is left out: its input is not
        // documented, so a file it writes is reanalysed only at the end of the turn.
        tools: &[
            ("exec", Use::Shell),
            ("write", Use::Write),
            ("edit", Use::Write),
            ("read", Use::Read),
        ],
        path_field: "file_path",
        dir_field: "cwd",
        // `{success, output, error}`: `output` is the text the call gave.
        result_at: &["tool_response", "output"],
        answer: Answer::Labelled,
        // Documented: rotated on every prompt, absent before the first one.
        turn_field: "prompt_id",
        call_field: "tool_use_id",
        prompt_repeats: false,
        held_prompt: None,
        channels: None,
        gate: None,
        transcript: None,
        client: Some(DEVIN_CLIENT),
        imported_by: &[],
        imported_by_payload: false,
        unverified: Some(super::claude_devin::UNVERIFIED),
        failure_refuses: false,
    },
    Profile {
        agent: "kiro",
        // From the agent engine Kiro CLI 3.8.1 carries in its binary (HK-D22): its own tool names, a
        // file tool's input `path`. `delete_file` (`targetFile`) is left out: a deleted file is
        // reanalysed at the end of the turn, as every file is.
        tools: &[
            ("execute_bash", Use::Shell),
            ("execute_pwsh", Use::Shell),
            ("fs_write", Use::Write),
            ("fs_append", Use::Write),
            ("str_replace", Use::Write),
            ("read_file", Use::Read),
        ],
        path_field: "path",
        dir_field: "cwd",
        // A string: the text the tool answered.
        result_at: &["tool_response"],
        answer: Answer::Plain,
        // No field names the turn or the call; these two are absent from every payload Kiro builds.
        turn_field: "prompt_id",
        call_field: "tool_use_id",
        prompt_repeats: false,
        held_prompt: None,
        // From 30 000 UTF-16 units Kiro puts a hook's text in a file and hands the model its head, its
        // tail and the path (`CHAR_THRESHOLD`); no text rides beside a call, so `beside` is the size of
        // any text a hook hands over, and there is no queue to drain.
        channels: Some(Channels {
            beside: Channel::utf16(29_000),
            wide: None,
            hold: Some(Channel::utf16(29_000)),
        }),
        gate: None,
        transcript: None,
        client: Some(KIRO_CLIENT),
        imported_by: &[],
        imported_by_payload: false,
        unverified: Some(super::claude_kiro::UNVERIFIED),
        failure_refuses: false,
    },
    Profile {
        agent: "kimi-code",
        // Kimi Code 2.8.1 hands Claude Code's tool names; a file tool's input `path` as the model gave
        // it, often relative to the session's directory.
        tools: &[
            ("Bash", Use::Shell),
            ("Write", Use::Write),
            ("Edit", Use::Write),
            ("Read", Use::Read),
        ],
        path_field: "path",
        dir_field: "cwd",
        // The text of the call's answer, its first 2 000 characters.
        result_at: &["tool_output"],
        // The prompt's plain stdout reached the model (and the person), a permission decision refused a
        // call and held a turn; nothing else reached anyone (HK-7.35, part 8, 2026-12-02).
        answer: Answer::Permission,
        // A number counting the session's turns, on the turn's end only.
        turn_field: "turn_id",
        call_field: "tool_call_id",
        prompt_repeats: false,
        // A held turn's reason comes back as a queued message, raising no prompt event.
        held_prompt: None,
        // The prompt's, a refusal's and a held turn's text reached the model whole to 400 000
        // characters; Kimi's record and MCP registration, measured on 2.8.1 (HK-7.40, 2026-12-09).
        channels: Some(REFUSAL_ONLY),
        gate: Some(&KIMI_GATE),
        transcript: Some(&KIMI_CODE),
        client: Some(KIMI_CLIENT),
        imported_by: &[],
        imported_by_payload: false,
        unverified: None,
        failure_refuses: false,
    },
    Profile {
        agent: "junie",
        // Junie CLI 26.11.4 hands Claude Code's tool names for the model's `bash`, `create`,
        // `search_replace` and `open`; `multi_edit` keeps its own name; every path is absolute.
        // `apply_patch` is left out: its input was not recorded, so its file is reanalysed at the turn's end.
        tools: &[
            ("Bash", Use::Shell),
            ("Write", Use::Write),
            ("Edit", Use::Write),
            ("multi_edit", Use::Write),
            ("Read", Use::Read),
        ],
        path_field: "file_path",
        // Junie's `cwd` is its own home (`JUNIE_HOME`); the session's project is `project_path`.
        dir_field: "project_path",
        // `{output, …}`: `output` is the text the model got.
        result_at: &["tool_response", "output"],
        // Plain stdout on the prompt, the envelope before and after a call, a refusal in it and a held
        // turn's `decision: block` reached the model; a `systemMessage` reached the person (part 9's note).
        answer: Answer::Claude,
        // No field names the turn; this one is absent from every recorded payload.
        turn_field: "prompt_id",
        call_field: "tool_use_id",
        prompt_repeats: false,
        // A held turn's reason comes back as a user message, raising no prompt event.
        held_prompt: None,
        // Bytes: Junie reads at most 65 536 bytes of a hook's stdout on any event, the JSON around
        // the text and its escapes included; 60 000 leaves that room. A refusal rides in the same
        // stdout, so nothing is wider.
        channels: Some(Channels {
            beside: Channel::bytes(60_000),
            wide: None,
            hold: Some(Channel::bytes(60_000)),
        }),
        gate: Some(&JUNIE_GATE),
        transcript: Some(&JUNIE_STATE),
        client: Some(JUNIE_CLIENT),
        imported_by: &[],
        imported_by_payload: false,
        unverified: None,
        failure_refuses: false,
    },
    super::claude_trae::profile("trae"),
    super::claude_trae::profile("trae-cn"),
];

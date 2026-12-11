//! What the KB-first gate reads in the files of the agents the Claude dialect speaks for
//! (`crate::gate_reader`): Claude Code's since the bash gate (HK-3.2); Codex 0.169.0 and Qwen Code
//! 0.25.0 as recorded on a fake model, 2026-11-27 (`knowledge/note/25772a560c844e75988872e0fd76bf60`);
//! GitHub Copilot CLI 1.0.118, 2026-12-03 (`knowledge/note/b82d44ddbfe7440f8119f1a95c489033`); Factory
//! Droid 1.25.0, 2026-12-09 (`knowledge/note/87a94b00d17b41c5b383622f0e2de3b1`); CodeBuddy Code
//! 2.188.1, 2026-12-09 (`knowledge/note/da8ffc87ec17422eb800e453eb949645`); Kimi Code 2.8.1, 2026-12-09
//! (`knowledge/note/d8ded773737143b7bde7ea5680fdbf90`).
//!
//! What it does not do: read a Codex, Qwen, Copilot, Droid, CodeBuddy or Kimi subagent (none was
//! recorded) or a command of the person's that waives the gate there (they have none Council installs).

use serde_json::Value;

use crate::event::{ToolCall, ToolKind};
use crate::gate_reader::{self, Deferred, GateReader, Help};
use crate::{agent_tools, kb_waiver, mcp_registration};

/// Claude Code's own files: its transcript, `.claude.json` and `.mcp.json`, `.claude/agents`.
pub(super) static CLAUDE_CODE_GATE: GateReader = GateReader {
    prefix: "mcp__ai-council__",
    gated_path,
    registration: mcp_registration::claude_code,
    waived: kb_waiver::waived,
    subagent: agent_tools::verdict,
    help: Help {
        deferred: Some(Deferred {
            search: "ToolSearch",
            load: "ToolSearch(\"select:{select}\") — then call it",
        }),
        waiver: Some(kb_waiver::COMMAND),
        bridge: true,
        reconnect: "reconnecting ai-council from the client's /mcp menu, or restarting the client,",
    },
};

/// What the person sends Codex to waive the gate: its window takes no custom slash command, so the
/// words go without the slash (`codex exec` takes either — `kb_waiver::codex`).
const CODEX_WAIVER: &str =
    "the message council-without-kb (Codex's window accepts no custom slash \
                            command, so send it as ordinary words; `codex exec` takes \
                            /council-without-kb too)";

/// Codex's files: its rollout (`transcript_path`), `config.toml`. Its MCP tools reach the model in
/// the upfront list (measured on 0.169.0, `knowledge/note/25772a560c844e75988872e0fd76bf60`), over
/// HTTP, not the bridge; the person waives the gate by sending `council-without-kb`, which the
/// rollout records as their own (`kb_waiver::codex`, measured on 0.175.0); no subagent is named.
pub(super) static CODEX_GATE: GateReader = GateReader {
    prefix: "mcp__ai_council__",
    gated_path: patched_path,
    registration: mcp_registration::codex,
    waived: kb_waiver::codex,
    subagent: gate_reader::subagents_not_recorded,
    help: Help {
        deferred: None,
        waiver: Some(CODEX_WAIVER),
        bridge: false,
        reconnect: "restarting Codex",
    },
};

/// Qwen Code's files: its chat record, `settings.json`. It keeps MCP tools out of the upfront list and
/// hands them over through `tool_search` and `tool_call` (measured on 0.25.0,
/// `knowledge/note/0fb75980aa3b41e4a9e9ca6ea8a8dd7d`), over HTTP; no command of the person's waives
/// the gate; its subagents are not recorded.
pub(super) static QWEN_GATE: GateReader = GateReader {
    prefix: "mcp__ai-council__",
    gated_path,
    registration: mcp_registration::qwen_code,
    waived: gate_reader::never_waived,
    subagent: gate_reader::subagents_not_recorded,
    help: Help {
        deferred: Some(Deferred {
            search: "tool_search",
            load: "tool_search(query=\"select:{one}\") — then call it through \
                   tool_call(name=\"{one}\", arguments={…})",
        }),
        waiver: None,
        bridge: false,
        reconnect: "restarting Qwen Code",
    },
};

/// Copilot's files: its `events.jsonl`, `mcp-config.json`. Its MCP tools reach the model in the
/// upfront list (`deferred: false`), through Council's stdio bridge; no command of the person's
/// waives the gate; its subagents are not recorded.
pub(super) static COPILOT_GATE: GateReader = GateReader {
    prefix: "ai-council-",
    gated_path,
    registration: mcp_registration::copilot_cli,
    waived: gate_reader::never_waived,
    subagent: gate_reader::subagents_not_recorded,
    help: Help {
        deferred: None,
        waiver: None,
        bridge: true,
        reconnect: "restarting Copilot CLI",
    },
};

/// Droid's files: its session record (`transcript_path`), `~/.factory/mcp.json`. Its MCP tools wait
/// behind `ToolSearch` (`query: "select:<name>"`) and reach Council through the stdio bridge; no command
/// of the person's waives the gate; its subagents are not recorded.
pub(super) static FACTORY_GATE: GateReader = GateReader {
    prefix: "ai-council___",
    gated_path,
    registration: mcp_registration::factory_droid,
    waived: gate_reader::never_waived,
    subagent: gate_reader::subagents_not_recorded,
    help: Help {
        deferred: Some(Deferred {
            search: "ToolSearch",
            load: "ToolSearch(query=\"select:{select}\") — then call it",
        }),
        waiver: None,
        bridge: true,
        reconnect: "restarting Droid",
    },
};

/// CodeBuddy's files: its session record (`transcript_path`), its one user MCP file. Its MCP tools wait
/// behind `ToolSearch` (`queries`) and are called through `DeferExecuteTool`, reaching Council through
/// the stdio bridge; no command of the person's waives the gate; its subagents are not recorded.
pub(super) static CODEBUDDY_GATE: GateReader = GateReader {
    prefix: "mcp__ai-council__",
    gated_path,
    registration: mcp_registration::codebuddy,
    waived: gate_reader::never_waived,
    subagent: gate_reader::subagents_not_recorded,
    help: Help {
        deferred: Some(Deferred {
            search: "ToolSearch",
            load: "ToolSearch(queries=[\"{one}\"]) — then call it through \
                   DeferExecuteTool(toolName=\"{one}\", params={…})",
        }),
        waiver: None,
        bridge: true,
        reconnect: "restarting CodeBuddy",
    },
};

/// Kimi Code's files: its session record (found by the session's id), its `mcp.json` — the project's over
/// the person's. Its MCP tools reach the model in the upfront list, through Council's stdio bridge; no
/// command of the person's waives the gate; its subagents are not recorded.
pub(super) static KIMI_GATE: GateReader = GateReader {
    prefix: "mcp__ai-council__",
    gated_path,
    registration: mcp_registration::kimi_code,
    waived: gate_reader::never_waived,
    subagent: gate_reader::subagents_not_recorded,
    help: Help {
        deferred: None,
        waiver: None,
        bridge: true,
        reconnect: "restarting Kimi Code",
    },
};

/// Junie's files: its state (found by the session's id), `${JUNIE_HOME:-~/.junie}/mcp/mcp.json`. Its
/// MCP tools wait behind `enable_mcp` (measured on 26.11.4, `knowledge/note/57d3d0917c4e43fb9e2b3e8419832ef5`)
/// and reach Council through the stdio bridge; no command of the person's waives the gate; its
/// subagents are not recorded.
pub(super) static JUNIE_GATE: GateReader = GateReader {
    prefix: "mcp_ai-council_",
    gated_path,
    registration: mcp_registration::junie,
    waived: gate_reader::never_waived,
    subagent: gate_reader::subagents_not_recorded,
    help: Help {
        deferred: Some(Deferred {
            search: "enable_mcp",
            load: "enable_mcp(chosenMCP=\"ai-council\") — then call it",
        }),
        waiver: None,
        bridge: true,
        reconnect: "restarting Junie",
    },
};

/// The first file a Codex patch touches (the payload names none in `file_path`), else as Claude Code.
fn patched_path(tool: &ToolCall) -> String {
    match &tool.kind {
        ToolKind::Writes { paths } if !paths.is_empty() => crate::path_text::forward(&paths[0]),
        _ => gated_path(tool),
    }
}

/// `tool_input.file_path`, else `tool_input.path` — the first that is not empty.
fn gated_path(tool: &ToolCall) -> String {
    ["file_path", "path"]
        .iter()
        .filter_map(|key| tool.input.get(*key).and_then(Value::as_str))
        .find(|path| !path.is_empty())
        .map(crate::path_text::forward)
        .unwrap_or_default()
}

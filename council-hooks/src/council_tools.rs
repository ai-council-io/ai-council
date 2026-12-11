//! Council's MCP tools as each agent names them: the server, `ai-council`, keeps its hyphen or turns
//! it into an underscore, and sits behind the agent's own prefix — `mcp__ai-council__<tool>` (Claude
//! Code, Qwen), `mcp__ai_council__<tool>` (Codex, pi), `mcp_ai-council_<tool>` (Gemini),
//! `ai-council__<tool>` (Grok), `ai-council_<tool>` (opencode); all recorded live (HK-3.1).
//! GitHub Copilot CLI joins them with a hyphen, `ai-council-<tool>` (recorded on 1.0.118, HK-7.37).
//!
//! What it does not do: know another server's tools, or the tools an agent runs as shell commands
//! (oh-my-pi) — a name without Council's server in it is no Council tool.

const SERVER_NAMES: [&str; 2] = ["ai-council", "ai_council"];

/// The tool's own name — `get_knowledge` — when `name` is one of Council's tools, else None.
pub fn bare(name: &str) -> Option<&str> {
    SERVER_NAMES.iter().find_map(|server| {
        let at = name.find(server)?;
        let (head, rest) = (&name[..at], &name[at + server.len()..]);
        let tool = rest
            .strip_prefix('_')
            .or_else(|| rest.strip_prefix('-'))?
            .trim_start_matches('_');
        (head.is_empty() || head.ends_with('_'))
            .then_some(tool)
            .filter(|tool| !tool.is_empty())
    })
}

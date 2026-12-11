//! What the program cannot do for Codex and Qwen Code, read through the Claude dialect — each gap
//! with its kind and why, said by `council-hooks agents --found` and on the computer's report (HK
//! invariant 11). GitHub Copilot CLI's are beside its answer form, in `claude_copilot`; Factory Droid's in
//! `claude_factory`; CodeBuddy's in `claude_codebuddy`; Devin's in `claude_devin`; Kiro's in `claude_kiro`; Kimi Code's in `claude_kimi`; Trae's in `claude_trae`; Junie's in `claude_junie`.

use super::claude_codebuddy::CODEBUDDY_LACKS;
use super::claude_copilot::COPILOT_LACKS;
use super::claude_devin::DEVIN_LACKS;
use super::claude_factory::FACTORY_LACKS;
use super::claude_junie::JUNIE_LACKS;
use super::claude_kimi::KIMI_LACKS;
use super::claude_kiro::KIRO_LACKS;
use super::claude_trae::TRAE_LACKS;
use crate::functions::{Gap, Lack};

type Lacks = &'static [Lack];

/// Qwen Code has no command of Council's that waives the KB-first gate for one conversation
/// (`/council-without-kb` is a Claude Code command), and Council has not built the other way to
/// waive it there — reading the person's own words. The agent is not what is missing: the record of
/// what the person typed is read already (`Form::QWEN_CODE`); the reader of the command in that
/// shape is Council's to build (HK-7.47). Codex's reader is built (HK-7.49, part 3).
const WAIVER_LACKED: &str = "the person cannot waive the KB-first gate for one conversation: /council-without-kb is a Claude Code command, and neither a command in this agent nor a reader that would take the person's own words for it is built; until one is, the gate is switched off only in the hooks' configuration (kb_gate_enabled), for every conversation";

const CODEX_LACKS: Lacks = &[("workspace-env-urls", Gap::Agent, "a task stand runs Claude Code only, so no session of this agent is ever in a task container whose app URLs it could surface"),("install-status", Gap::Agent, "Codex exec shows a hook's systemMessage to nobody (measured on 0.169.0), so the line would reach no one; the same problems reach the person in Council, Profile → My computers"),("task-note", Gap::Agent, "a task stand runs Claude Code only, so no session of this agent is ever in a task whose working note it could read"),
    ("cleanup-dedup:session-end", Gap::Agent, "Codex hands a hook no session end (measured on 0.169.0), so a session's own state is not dropped when it ends but dropped by the sweep of sessions untouched for two hours that any agent's session start or end runs, and the session's end is learned by that same sweep — up to two hours late"),
];

const QWEN_LACKS: Lacks = &[("workspace-env-urls", Gap::Agent, "a task stand runs Claude Code only, so no session of this agent is ever in a task container whose app URLs it could surface"),("install-status", Gap::Agent, "Qwen Code -p shows a hook's systemMessage to nobody (measured on 0.25.0), so the line would reach no one; the same problems reach the person in Council, Profile → My computers"),("task-note", Gap::Agent, "a task stand runs Claude Code only, so no session of this agent is ever in a task whose working note it could read"),
        ("kb-gate:waiver", Gap::Council, WAIVER_LACKED),
        (
            "deliver-to-agent", Gap::Agent,
            "Qwen Code hands a refused call's reason to the model whole to 190 000 characters, but that room is shared with every other answer of the same batch of calls (200 000 on 0.25.0), so neither Council's rulebook nor a queue is handed over through a refusal; a file's context is rendered to fit beside the call instead and never waits in a queue",
        )];

/// What the program cannot do for `agent`; nothing for an agent with no gap recorded.
pub fn of(agent: &str) -> Lacks {
    match agent {
        "codex" => CODEX_LACKS,
        "qwen-code" => QWEN_LACKS,
        "copilot-cli" => COPILOT_LACKS,
        "factory-droid" => FACTORY_LACKS,
        "codebuddy" => CODEBUDDY_LACKS,
        "devin" => DEVIN_LACKS,
        "kiro" => KIRO_LACKS,
        "kimi-code" => KIMI_LACKS,
        "junie" => JUNIE_LACKS,
        "trae" | "trae-cn" => TRAE_LACKS,
        _ => &[],
    }
}

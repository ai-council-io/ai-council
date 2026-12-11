//! How each agent read through the Claude dialect is known as a process to the hooks it starts
//! (`ClientProcess`): the name its process, executable or script carries, and the variables, if any, in
//! which it hands its hooks its pid and its session. `session-marker` writes the session under that
//! process, where Council's MCP bridge — the same process's child — reads it.

use crate::process::ClientProcess;

/// Claude Code's process is named `claude`; it declares its pid and hands its session id to the
/// hooks it starts (measured 2026-09-08, AF-347).
pub(super) const CLAUDE_CODE_CLIENT: ClientProcess = ClientProcess {
    names: &["claude"],
    pid_var: Some("CLAUDE_PID"),
    session_var: Some("CLAUDE_CODE_SESSION_ID"),
    script: false,
    helper_runs_hooks: false,
};

/// Copilot CLI's native binary starts its hooks and Council's MCP bridge as its own children; the
/// process table names it `MainThread`, its executable is `copilot`, and its hooks get no variable
/// naming its pid or session (measured on 1.0.118, HK-7.37) — the session is the payload's.
pub(super) const COPILOT_CLI_CLIENT: ClientProcess = ClientProcess {
    names: &["copilot"],
    pid_var: None,
    session_var: None,
    script: false,
    helper_runs_hooks: false,
};

/// Codex's native binary — named `codex` in the process table, its npm wrapper `node` — starts its
/// hooks and its MCP servers as its own children, with no shell between, and hands its hooks no
/// variable naming its pid or session (measured on 0.169.0, HK-7.43) — the session is the payload's.
pub(super) const CODEX_CLIENT: ClientProcess = ClientProcess {
    names: &["codex"],
    pid_var: None,
    session_var: None,
    script: false,
    helper_runs_hooks: false,
};

/// Qwen Code is a script its bundled Node runs (`node …/qwen-code/lib/cli-entry.js`, named `node` in
/// the process table and on disk); its hooks — direct children, no shell — and Council's bridge are
/// that process's children (measured on 0.25.0, HK-7.43). It hands its hooks `QWEN_CODE_SESSION_ID`,
/// but the payload's session is taken, as for every agent here but Claude Code.
pub(super) const QWEN_CLIENT: ClientProcess = ClientProcess {
    names: &["qwen"],
    pid_var: None,
    session_var: None,
    script: true,
    helper_runs_hooks: false,
};

/// CodeBuddy is a script Node runs (`node …/codebuddy-code/bin/codebuddy`); the process table names its
/// main thread `MainThread`; it starts its hooks through `sh -c` and Council's bridge directly (measured
/// on 2.188.1, HK-7.43).
pub(super) const CODEBUDDY_CLIENT: ClientProcess = ClientProcess {
    names: &["codebuddy"],
    pid_var: None,
    session_var: None,
    script: true,
    helper_runs_hooks: false,
};

/// Factory Droid's native process is `droid`; hooks through `sh -c`, the bridge directly (HK-7.43).
pub(super) const FACTORY_CLIENT: ClientProcess = ClientProcess {
    names: &["droid"],
    pid_var: None,
    session_var: None,
    script: false,
    helper_runs_hooks: false,
};

/// Junie CLI's process is `junie`; hooks through `sh -c`, the bridge directly (measured on 26.11.4,
/// HK-7.43).
pub(super) const JUNIE_CLIENT: ClientProcess = ClientProcess {
    names: &["junie"],
    pid_var: None,
    session_var: None,
    script: false,
    helper_runs_hooks: false,
};

/// Kimi Code runs under Node but names its process `kimi-code`; hooks through `sh -c`, the bridge
/// directly (measured on 2.8.1, HK-7.43).
pub(super) const KIMI_CLIENT: ClientProcess = ClientProcess {
    names: &["kimi"],
    pid_var: None,
    session_var: None,
    script: false,
    helper_runs_hooks: false,
};

/// Devin CLI's process is `devin`; it starts its hooks and Council's bridge as its direct children, no
/// shell between — measured live on 3000.16.11 through `devin acp`, whose new session runs the
/// SessionStart hooks with no sign-in (HK-7.43). The session is the payload's.
pub(super) const DEVIN_CLIENT: ClientProcess = ClientProcess {
    names: &["devin"],
    pid_var: None,
    session_var: None,
    script: false,
    helper_runs_hooks: false,
};

/// Kiro CLI's V3 engine is a script a runtime the CLI unpacks runs
/// (`…/node_modules/@kiro/agent/dist/server/acp-server.js`); it starts its hooks through a shell
/// (`shell: true`) and its stdio MCP servers directly — read in its code (3.8.1, HK-D22), not seen
/// running: the engine starts only after a sign-in. It hands its hooks `KIRO_SESSION_ID` (the root
/// conversation's), but the payload's session is taken, as for every agent here but Claude Code.
pub(super) const KIRO_CLIENT: ClientProcess = ClientProcess {
    names: &["kiro"],
    pid_var: None,
    session_var: None,
    script: true,
    helper_runs_hooks: false,
};

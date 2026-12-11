//! Is this call the client's own plan work rather than work on the project? `hook_is_plan_work` of
//! `common.sh`, which every hook that refuses or delivers asks first: a plan refused or crowded
//! with project context leaves the person approving a plan that does not exist (defect of
//! 2026-11-02, held by `tests/unit/test_hooks/test_a_plan_file_is_never_intercepted.py`).
//!
//! Two answers, both from what the client states: the path lies under its plans directory
//! (`${CLAUDE_CONFIG_DIR:-$HOME/.claude}/plans/`), whatever the tool and the mode; or the call
//! WRITES a file in `permission_mode: plan`. "Writes" is the adapter's `ToolKind::Writes`, so the
//! rule reads the same for every agent; on Claude Code that is Write, Edit and MultiEdit, the
//! names the bash rule lists.
//!
//! What it does not do: judge a path with `..` by where it starts; treat a Read or a shell call
//! made while planning as plan work.

use crate::env::Env;

/// `hook_is_plan_work TOOL PATH MODE`, with the tool already read as writing a file or not.
pub fn is_plan_work(writes: bool, path: &str, permission_mode: &str, env: &Env) -> bool {
    if in_plans_directory(path, env) {
        return true;
    }
    permission_mode == "plan" && writes
}

fn in_plans_directory(path: &str, env: &Env) -> bool {
    if path.contains("/../") || path.ends_with("/..") {
        return false;
    }
    let config = env
        .get("CLAUDE_CONFIG_DIR")
        .filter(|dir| !dir.is_empty())
        .map_or_else(
            || format!("{}/.claude", env.home().unwrap_or("")),
            str::to_owned,
        );
    let config = config.strip_suffix('/').unwrap_or(&config);
    let plans = format!("{config}/plans/");
    path.strip_prefix(&plans)
        .is_some_and(|rest| !rest.is_empty())
}

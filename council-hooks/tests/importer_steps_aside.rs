//! Devin and Trae run the hooks of Claude Code's settings (`~/.claude/settings.json`) as their own,
//! with a payload whose fields on the events without a tool are Claude Code's own. Claude Code's
//! registration steps aside when the nearest agent process above the hook is one of them, as it does
//! for Cursor's and Grok's payloads (HK-0.4); the defect is
//! `knowledge/note/6b4ee9c7ffb44c6c88762785273689c6`.
//!
//! The process tree here is real: a stand-in named `devin` (or `claude`, …) is a shell script that
//! runs the program as its child — not `exec`, so the stand-in stays its parent, with that name.
//!
//! What this does not cover: the names the real Devin and Trae processes carry. Devin CLI is a
//! binary called `devin` (3000.15.14, downloaded 2026-12-01), but it starts no session without a
//! login, so which of its processes starts a hook was not seen; Trae was not run at all.

mod support;

#[cfg(unix)]
mod unix {
    use std::fs;
    use std::path::{Path, PathBuf};
    use std::process::Output;

    use super::support::{stdout, write_executable, Sandbox};

    const PROGRAM: &str = env!("CARGO_BIN_EXE_council-hooks");

    /// A stand-in that runs its arguments as a child and outlives it.
    const RUNS_ITS_ARGUMENTS: &str = "#!/bin/sh\n\"$@\"\nexit $?\n";

    fn stand_in(sandbox: &Sandbox, dir: &str, name: &str, text: &str) -> PathBuf {
        let path = sandbox.path().join(dir).join(name);
        fs::create_dir_all(path.parent().unwrap()).unwrap();
        write_executable(&path, text);
        path
    }

    fn recorded_prompt() -> String {
        let path =
            Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/payloads/claude-code/prompt.json");
        fs::read_to_string(path).unwrap()
    }

    fn plant_notice(sandbox: &Sandbox) -> PathBuf {
        let path =
            PathBuf::from(sandbox.var("HOME")).join(".claude/hooks/.ai-council-update-notice");
        fs::create_dir_all(path.parent().unwrap()).unwrap();
        fs::write(&path, "replaced: x.sh\n").unwrap();
        path
    }

    fn log(sandbox: &Sandbox) -> String {
        fs::read_to_string(sandbox.var("AI_COUNCIL_HOOK_LOG_FILE")).unwrap_or_default()
    }

    /// `update-notice` under `agent`'s registration, started through `chain` — the outermost first.
    fn notice_through(sandbox: &Sandbox, chain: &[&Path], agent: &str) -> Output {
        let (first, rest) = chain.split_first().unwrap();
        let mut args: Vec<&str> = rest.iter().map(|p| p.to_str().unwrap()).collect();
        args.extend([PROGRAM, "--agent", agent, "update-notice"]);
        sandbox.hook_at(first, &args, &recorded_prompt())
    }

    fn assert_steps_aside(sandbox: &Sandbox, out: &Output, notice: &Path, caller: &str) {
        assert_eq!((out.status.code(), stdout(out).as_str()), (Some(0), ""));
        assert!(notice.exists(), "a hook that steps aside leaves the notice");
        let line = format!(
            "step aside: called by {caller}, not by Claude Code (event=UserPromptSubmit markers=process="
        );
        assert!(log(sandbox).contains(&line), "{}", log(sandbox));
    }

    fn assert_acts(out: &Output, notice: &Path) {
        assert_eq!(out.status.code(), Some(0));
        assert!(stdout(out).contains("replaced: x.sh"), "{}", stdout(out));
        assert!(!notice.exists());
    }

    #[test]
    fn under_devin_the_claude_code_registration_steps_aside() {
        let sandbox = Sandbox::new();
        let notice = plant_notice(&sandbox);
        let devin = stand_in(&sandbox, "a", "devin", RUNS_ITS_ARGUMENTS);
        let out = notice_through(&sandbox, &[&devin], "claude-code");
        assert_steps_aside(&sandbox, &out, &notice, "devin");
    }

    /// An agent may hand a hook's command to a shell; the shell is not the caller.
    #[test]
    fn a_shell_between_devin_and_the_hook_does_not_hide_devin() {
        let sandbox = Sandbox::new();
        let notice = plant_notice(&sandbox);
        let devin = stand_in(
            &sandbox,
            "a",
            "devin",
            "#!/bin/sh\nsh -c '\"$@\"; exit $?' sh \"$@\"\nexit $?\n",
        );
        let out = notice_through(&sandbox, &[&devin], "claude-code");
        assert_steps_aside(&sandbox, &out, &notice, "devin");
    }

    #[test]
    fn under_trae_it_steps_aside_whatever_the_case_of_the_name() {
        let sandbox = Sandbox::new();
        let notice = plant_notice(&sandbox);
        let trae = stand_in(&sandbox, "a", "Trae", RUNS_ITS_ARGUMENTS);
        let out = notice_through(&sandbox, &[&trae], "claude-code");
        assert_steps_aside(&sandbox, &out, &notice, "trae");
    }

    /// The control: Claude Code's own process above the hook.
    #[test]
    fn under_claude_code_the_hook_acts() {
        let sandbox = Sandbox::new();
        let notice = plant_notice(&sandbox);
        let claude = stand_in(&sandbox, "a", "claude", RUNS_ITS_ARGUMENTS);
        assert_acts(
            &notice_through(&sandbox, &[&claude], "claude-code"),
            &notice,
        );
    }

    /// Claude Code started from Devin's terminal: the nearest agent is Claude Code.
    #[test]
    fn claude_code_started_inside_devin_still_acts() {
        let sandbox = Sandbox::new();
        let notice = plant_notice(&sandbox);
        let devin = stand_in(&sandbox, "a", "devin", RUNS_ITS_ARGUMENTS);
        let claude = stand_in(&sandbox, "b", "claude", RUNS_ITS_ARGUMENTS);
        let out = notice_through(&sandbox, &[&devin, &claude], "claude-code");
        assert_acts(&out, &notice);
        assert!(!log(&sandbox).contains("step aside"), "{}", log(&sandbox));
    }

    /// Claude Code run by node (an npm install) is known by the pid it declares to its hooks.
    #[test]
    fn a_claude_code_known_by_its_declared_pid_still_acts_inside_devin() {
        let sandbox = Sandbox::new();
        let notice = plant_notice(&sandbox);
        let devin = stand_in(&sandbox, "a", "devin", RUNS_ITS_ARGUMENTS);
        let node = stand_in(
            &sandbox,
            "b",
            "node",
            "#!/bin/sh\nCLAUDE_PID=$$ \"$@\"\nexit $?\n",
        );
        assert_acts(
            &notice_through(&sandbox, &[&devin, &node], "claude-code"),
            &notice,
        );
    }

    /// Devin and Trae import Claude Code's settings only; Codex's registration is Codex's.
    #[test]
    fn another_registration_under_devin_acts() {
        let sandbox = Sandbox::new();
        let notice = plant_notice(&sandbox);
        let devin = stand_in(&sandbox, "a", "devin", RUNS_ITS_ARGUMENTS);
        assert_acts(&notice_through(&sandbox, &[&devin], "codex"), &notice);
    }

    /// Devin's own registration (HK-7.35) is what Council runs in Devin: it acts under Devin, in the
    /// envelope Devin's documentation names, while Claude Code's registration beside it steps aside.
    #[test]
    fn devins_own_registration_acts_under_devin() {
        let sandbox = Sandbox::new();
        let notice = plant_notice(&sandbox);
        let devin = stand_in(&sandbox, "a", "devin", RUNS_ITS_ARGUMENTS);
        let out = notice_through(&sandbox, &[&devin], "devin");
        assert_acts(&out, &notice);
        assert!(
            stdout(&out).contains("\"hookSpecificOutput\""),
            "{}",
            stdout(&out)
        );
    }
}

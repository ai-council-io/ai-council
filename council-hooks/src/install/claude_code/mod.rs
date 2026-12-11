//! `install claude-code <step>`: Council in Claude Code, a step at a time (HK-D16). The bash
//! installer's Claude Code target is the sequence of these calls.
//!
//! Steps:
//! - `commands` — the slash commands' links, and the links of commands the package no longer ships
//!   taken out (`links.rs`);
//! - `skill` — the skill's link at user scope (`links.rs`);
//! - `hooks --mcp-url <url>` — the registrations in `settings.json`, reconciled with what an earlier
//!   install or a person left there, the `env` block the hooks authenticate with, and the version
//!   check (`hooks.rs`);
//! - `mcp --mcp-url <url>` — the `ai-council` server at user scope and the `.mcp.json` copies that
//!   would shadow it (`mcp.rs`, `shadow.rs`);
//! - `describe` — where the target writes, for the installer's report;
//! - `uninstall` — only what the steps above put in (`uninstall.rs`).
//!
//! Each takes `--link <scripts dir>` for an install from a checkout (the checkout is its parent);
//! without it the package is the one unpacked in the hooks root.
//!
//! On Windows the skill is a junction and a command a hard link where a symbolic link is refused
//! (`install/links.rs`).

mod hooks;
mod json_file;
mod links;
mod mcp;
mod probe;
mod reconcile;
mod shadow;
mod table;
mod unattributed;
mod uninstall;
mod version;

use std::path::{Path, PathBuf};

use crate::env::Env;
use crate::places::Places;

/// The id the registry gives Claude Code (`agents.json`); the program picks its adapter by it.
pub const AGENT: &str = "claude-code";

/// The hook package's directory name, in the hooks root and in a checkout's `scripts/hooks`.
pub const PACKAGE: &str = "ai-council-conventions";

pub fn run(env: &Env, args: &[String]) -> i32 {
    let rest = args.get(1..).unwrap_or_default();
    match args.first().map(String::as_str) {
        Some("hooks") => hooks::run(env, rest),
        Some("commands") => with_source(rest, |source| links::commands(env, &source)),
        Some("skill") => with_source(rest, |source| links::skill(env, &source)),
        Some("mcp") => mcp::run(env, rest),
        Some("describe") => with_source(rest, |source| describe(env, &source)),
        Some("uninstall") => with_source(rest, |source| uninstall::run(env, &source)),
        _ => super::usage_error(
            "claude-code takes a step: commands, skill, hooks, mcp, describe or uninstall",
        ),
    }
}

/// Where the package the links point into lives: a checkout's `scripts/` (`--link`), or the hooks
/// root a download unpacked it into.
pub enum Source {
    Checkout(PathBuf),
    Unpacked,
}

impl Source {
    /// `--link <scripts dir>` or nothing; anything else is refused before a write.
    pub fn parse(args: &[String]) -> Result<Self, String> {
        match args {
            [] => Ok(Self::Unpacked),
            [flag, scripts] if flag == "--link" => Ok(Self::Checkout(PathBuf::from(scripts))),
            _ => Err("takes --link <scripts dir> or nothing".to_owned()),
        }
    }

    pub fn package(&self, env: &Env) -> PathBuf {
        match self {
            Self::Checkout(scripts) => scripts.join("hooks").join(PACKAGE),
            Self::Unpacked => Places::resolve(env).hooks_root.join(PACKAGE),
        }
    }

    /// The checkout's root, as the installer's `PROJECT_ROOT`.
    pub fn project(&self) -> Option<PathBuf> {
        match self {
            Self::Checkout(scripts) => Some(scripts.parent().unwrap_or(scripts).to_path_buf()),
            Self::Unpacked => None,
        }
    }
}

fn with_source(args: &[String], step: impl FnOnce(Source) -> i32) -> i32 {
    match Source::parse(args) {
        Ok(source) => step(source),
        Err(why) => super::usage_error(&why),
    }
}

/// Claude Code's own directory: `$CLAUDE_CONFIG_DIR` when that is set, `~/.claude` otherwise —
/// measured on 2.1.326: hooks fired from `$CLAUDE_CONFIG_DIR/settings.json`, and
/// `~/.claude/settings.json` was not read.
pub fn claude_home(env: &Env) -> PathBuf {
    match env.get("CLAUDE_CONFIG_DIR") {
        Some(dir) => PathBuf::from(dir),
        None => PathBuf::from(env.home().unwrap_or_default()).join(".claude"),
    }
}

/// Where Claude Code keeps user-scope servers: `$CLAUDE_CONFIG_DIR/.claude.json` when the variable
/// is set, `~/.claude.json` otherwise — measured on 2.1.280, `claude mcp add --scope user` writes
/// there and nowhere else.
pub fn user_config(env: &Env) -> PathBuf {
    let dir = env.get("CLAUDE_CONFIG_DIR").or_else(|| env.home());
    PathBuf::from(dir.unwrap_or_default()).join(".claude.json")
}

/// The program where an install puts it — what Claude Code runs for a hook and for the bridge.
pub fn program(env: &Env) -> PathBuf {
    Places::resolve(env)
        .hooks_root
        .join("ai-council-bin")
        .join(format!("council-hooks{}", std::env::consts::EXE_SUFFIX))
}

fn commands_dir(env: &Env, source: &Source) -> PathBuf {
    match source.project() {
        Some(project) => project.join(".claude").join("commands"),
        None => claude_home(env).join("commands"),
    }
}

/// What the target writes, one place per line, for the installer's report.
fn describe(env: &Env, source: &Source) -> i32 {
    let home = claude_home(env);
    let shown = |path: &Path| path.display().to_string();
    println!("      hooks     {}", shown(&home.join("settings.json")));
    println!(
        "      MCP       {} (server ai-council)",
        shown(&user_config(env))
    );
    println!(
        "      skill     {}",
        shown(&home.join("skills").join("ai-council"))
    );
    println!("      commands  {}", shown(&commands_dir(env, source)));
    0
}

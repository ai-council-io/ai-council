//! The words the install ends with.
//!
//! Cursor and Grok Build run the hooks registered for Claude Code too — both import Claude Code's
//! hook settings by default — and the hooks step aside for them (HK-0.4): each starts, sees whose
//! call it is, and exits. Both have Council's own hooks besides (HK-6.3, HK-6.5). Switching the
//! import off saves that start on every call, and it also stops every OTHER Claude Code hook the
//! person runs in that agent — so it is said here, never done. Cursor's switch lives in Cursor's own
//! settings store, so it is named whenever Cursor is there; Grok's is in its `config.toml`, so it
//! is named unless that file already turns the import off.

use std::fs;
use std::path::PathBuf;

use super::{Run, Source};
use crate::agents_here::Found;
use crate::env::Env;

pub fn other_agents(env: &Env, found: Option<&[Found]>) {
    let found = found.unwrap_or_default();
    let here = |id: &str| found.iter().any(|agent| agent.id == id);
    let grok_home = env.get("GROK_HOME").map_or_else(
        || PathBuf::from(env.home().unwrap_or_default()).join(".grok"),
        PathBuf::from,
    );
    let grok_config = grok_home.join("config.toml");
    let cursor = here("cursor");
    let grok = here("grok-build") && grok_runs_claude_hooks(&grok_config);
    if !cursor && !grok {
        return;
    }
    say_the_import(cursor);
    if grok {
        say_grok(&grok_home, &grok_config);
    }
}

fn say_the_import(cursor: bool) {
    println!();
    println!(
        "Other agents on this machine run these hooks too. They step aside there; switching the"
    );
    println!(
        "import off saves starting them on every call, and stops every other Claude Code hook you"
    );
    println!("run in it.");
    if cursor {
        println!("  - Cursor: Settings -> Agents -> Third-Party Imports (on by default).");
    }
}

fn say_grok(grok_home: &std::path::Path, grok_config: &std::path::Path) {
    println!("  - Grok Build: add to {}", grok_config.display());
    println!("        [compat.claude]");
    println!("        hooks = false");
    println!(
        "    Council's own hooks for Grok Build ({}) stay either way.",
        grok_home.join("hooks").join("ai-council.json").display()
    );
}

/// Grok imports Claude Code's hooks unless its config says `[compat.claude] hooks = false`. A file
/// that is absent or does not parse turns nothing off.
fn grok_runs_claude_hooks(config: &std::path::Path) -> bool {
    let Ok(text) = fs::read_to_string(config) else {
        return true;
    };
    let Ok(doc) = crate::install::toml_table::parse(&text) else {
        return true;
    };
    doc["compat"]["claude"]["hooks"].as_bool() != Some(false)
}

pub fn closing(run: &Run) {
    let Source::Download { base, .. } = &run.source else {
        return;
    };
    println!();
    println!("Remote install complete. Hooks and MCP point at: {base}");
    println!();
    println!("IMPORTANT — project name resolution:");
    println!("  Hooks resolve the Council project from the basename of your project");
    println!("  folder. Open Claude Code from a directory whose name matches the");
    println!("  project name in AI Council (or the basename of its repository URL).");
    println!("  If they differ, add a per-project override in <project>/.claude/settings.json:");
    println!(
        "      {{ \"env\": {{ \"AI_COUNCIL_PROJECT_NAME\": \"<exact-council-project-name>\" }} }}"
    );
    println!("  Do NOT put AI_COUNCIL_PROJECT_NAME in ~/.claude/settings.json — it would");
    println!("  pin every project to one name.");
    println!();
    println!("Restart Claude Code to apply the new settings.");
}

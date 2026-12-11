//! `council-hooks install`: putting Council on this machine (HK-D16). The loader
//! (`scripts/install-hooks.sh`) gets this machine's build ready and runs it; everything else is here.
//!
//! - `install (--link <scripts dir> | --archive <file> --from <URL>) [--program <platform>]` — the
//!   whole install, and `install --uninstall [--link <scripts dir>]` — Council taken out (`run/`);
//! - `tree` — Council's own tree in the hooks root (`tree.rs`);
//! - `claude-code <step>` — Council in Claude Code: its hooks, MCP server, skill and commands, what
//!   it writes, and taking it out (`claude_code/`);
//! - `<agent> install|describe|uninstall` — Council in an agent whose target is pieces the registry
//!   describes: its MCP entry (JSON, JSONC, YAML or a TOML table), its hooks (YAML settings, JSON
//!   hooks in the agent's layout — Claude Code's groups, Cursor's handlers, Antigravity's named entry —
//!   or Council's plugin for an agent that runs plugins), skill link and rules (`pieces/`), the YAML
//!   edited line by line (`yaml_block/`), the TOML table spliced in and read back (`toml_table.rs`).
//!
//! The steps stay callable one by one: the tests and the smoke legs drive them so.

pub(crate) mod archive;
mod attention;
mod built;
mod claude_code;
mod config_merge;
mod files;
/// Public for the tests, which read a JSONC file as the agent does.
pub mod jsonc;
mod links;
mod manifest;
mod outcome;
pub(crate) mod pieces;
mod run;
pub(crate) mod toml_table;
mod tree;
mod yaml_block;
pub(crate) mod zip;

use crate::env::Env;

const USAGE: &str = "usage: council-hooks install (--link <scripts dir> | --archive <hooks archive> --from <Council URL>) [--program <platform>]
       council-hooks install --uninstall [--link <scripts dir>]
       council-hooks install tree \
(--link <scripts dir> | --archive <hooks archive> --from <Council URL>) [--program <what was installed>]
       council-hooks install claude-code (commands | skill | describe | uninstall) [--link <scripts dir>]
       council-hooks install claude-code hooks --mcp-url <the MCP endpoint>
       council-hooks install claude-code mcp --mcp-url <the MCP endpoint> [--link <scripts dir>]
       council-hooks install <agent> (install [--mcp-url <the MCP endpoint>] | describe | uninstall)";

/// Exit 2 for a call it cannot read, before anything is written; 1 when the step failed; 0 when done.
pub fn run(env: &Env, args: &[String]) -> i32 {
    match args.first().map(String::as_str) {
        Some(flag) if flag.starts_with("--") => run::run(env, args),
        Some("tree") => tree::run(env, &args[1..]),
        Some("claude-code") => claude_code::run(env, &args[1..]),
        Some(agent) => pieces::run(env, agent, &args[1..]),
        None => {
            eprintln!("{USAGE}");
            2
        }
    }
}

fn usage_error(why: &str) -> i32 {
    eprintln!("council-hooks install: {why}\n{USAGE}");
    2
}

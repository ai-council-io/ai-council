//! `install claude-code hooks --mcp-url <url>`: Council's hook registrations in Claude Code's
//! `settings.json`, and the `env` block Claude Code hands every hook — the one place the Council
//! address, the endpoint and the key live for its hooks.
//!
//! - A Claude Code older than the registry's `min_version` gets no hook on the program: they are
//!   named, and the level is recorded refused (`version.rs`). What an earlier install registered
//!   stays as it was.
//! - The file is written once, after every edit, by a rename: Claude Code reading it meets the old
//!   file or the new one. A file that is not a JSON object is refused and left as it was.

use std::path::Path;

use serde_json::{Map, Value};

use super::reconcile::{self, Counts};
use super::table::{self, Row};
use super::{claude_home, json_file, program as program_path, version, AGENT};
use crate::env::Env;
use crate::install::{outcome, usage_error};
use crate::places::Places;

pub fn run(env: &Env, args: &[String]) -> i32 {
    let mcp_url = match args {
        [flag, url] if flag == "--mcp-url" => url.clone(),
        _ => return usage_error("claude-code hooks takes --mcp-url <the MCP endpoint>"),
    };
    let settings = claude_home(env).join("settings.json");
    let too_old = version::too_old(env);
    if let Err(why) = register(env, &settings, &mcp_url, too_old.as_deref()) {
        eprintln!("ERROR: {why}");
        return 1;
    }
    let shown = settings.display().to_string();
    match too_old {
        Some(why) => outcome::record(env, AGENT, "hooks", false, &why),
        None => outcome::record(env, AGENT, "hooks", true, &shown),
    }
    0
}

fn register(
    env: &Env,
    settings: &Path,
    mcp_url: &str,
    too_old: Option<&str>,
) -> Result<(), String> {
    let mut doc = json_file::read(settings)?;
    let root = Places::resolve(env).hooks_root;
    let program = program_path(env);
    let rows = table::rows(AGENT);
    let ready = too_old.is_none() && program.is_file();
    if !ready {
        say_left_out(&rows, too_old, &program);
    }
    let counts = match hooks_of(&mut doc)? {
        hooks if ready => reconcile::place(hooks, &rows, &program)?,
        _ => Counts::default(),
    };
    write_env(&mut doc, env, mcp_url)?;
    let hooks = hooks_of(&mut doc)?;
    reconcile::prune(hooks, &root, &program, &rows);
    reconcile::sweep(hooks);
    reconcile::warn_shared_matchers(hooks);
    json_file::write(settings, &doc)?;
    let Counts {
        added,
        upgraded,
        skipped,
    } = counts;
    println!("[ok] Hooks: {added} added, {upgraded} upgraded, {skipped} already current");
    Ok(())
}

fn hooks_of(doc: &mut Map<String, Value>) -> Result<&mut Map<String, Value>, String> {
    json_file::object_at(doc, "hooks", "settings.json")
}

/// Never pointed at a file that is not there, and never replaced by a bash copy: each hook has one
/// implementation (HK invariant 1).
fn say_left_out(rows: &[Row], too_old: Option<&str>, program: &Path) {
    let names: Vec<String> = rows.iter().map(Row::name).collect();
    let why = too_old.map_or_else(
        || format!("there is no {}", program.display()),
        str::to_owned,
    );
    println!(
        "[warn] not registered on this machine, they run on the hook program: {}",
        names.join(", ")
    );
    println!("       ({why})");
}

/// The Council address, the endpoint and the key, beside the hooks Claude Code hands them to. The
/// endpoint goes in whenever the hooks' packaged default (the co-located one) would not be it: a
/// remote install (`AI_COUNCIL_URL`) or an explicit `AI_COUNCIL_MCP_URL`. A run with none of them
/// leaves the block as it was; a value given again replaces the one there.
fn write_env(doc: &mut Map<String, Value>, env: &Env, mcp_url: &str) -> Result<(), String> {
    let given = env_given(env, mcp_url);
    if given.is_empty() {
        return Ok(());
    }
    let block = json_file::object_at(doc, "env", "settings.json")?;
    for (name, value) in &given {
        block.insert((*name).to_owned(), Value::from(*value));
    }
    let names: Vec<&str> = given.iter().map(|(name, _)| *name).collect();
    println!("[ok] env: wrote {} to settings.json", names.join(", "));
    Ok(())
}

/// The values a run gives, in the order the block gets them: the address without its trailing
/// slash, the endpoint where the hooks' default would not be it, and the key.
fn env_given<'a>(env: &'a Env, mcp_url: &'a str) -> Vec<(&'static str, &'a str)> {
    let token = env.get("AI_COUNCIL_API_TOKEN").unwrap_or_default().trim();
    let url = env.get("AI_COUNCIL_URL").unwrap_or_default().trim();
    let url = url.trim_end_matches('/');
    let given_endpoint = !url.is_empty() || env.get("AI_COUNCIL_MCP_URL").is_some();
    let mcp = if given_endpoint { mcp_url.trim() } else { "" };
    [
        ("AI_COUNCIL_URL", url),
        ("AI_COUNCIL_MCP_URL", mcp),
        ("AI_COUNCIL_API_TOKEN", token),
    ]
    .into_iter()
    .filter(|(_, value)| !value.is_empty())
    .collect()
}

//! Which Council project a hook's directory is, found the way `common.sh` finds it
//! (`hook_resolve_project`): the name is `AI_COUNCIL_PROJECT_NAME`, else the directory's own name;
//! `config.json` → `projects.<name>` decides at once; else a resolution cached for ten minutes under
//! `<state root>/_projects/resolved-<name>@<path>`; else mcp-server is asked
//! (`GET <mcp>/hooks/project?name=…&remote=…`, the remote's digest only when the name was not set)
//! and its answer is cached. A confirmed miss is kept for one minute for the same credentials and
//! query, so a newly registered project becomes visible on the next lookup after expiry.
//!
//! What it does not do: refresh a cache line when the config names the project — the config wins
//! before the cache is read, as in bash. A failed lookup has no project id to return to the hook.

use std::fs;
use std::path::{Path, PathBuf};
use std::time::Duration;

use ring::digest;
use serde_json::Value;

use crate::budget::Budget;
use crate::config::Config;
use crate::env::Env;
use crate::git;
use crate::http::Http;
use crate::json::field;
use crate::log::HookLog;
use crate::state;

/// How long a resolution read from mcp-server is trusted.
pub const CACHE_FOR: Duration = Duration::from_secs(10 * 60);
const NO_MATCH_CACHE_FOR: Duration = Duration::from_secs(60);
/// The cap on the question to mcp-server when `AI_COUNCIL_TIMEOUT` does not name one.
const ASK_FOR: Duration = Duration::from_secs(2);

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Project {
    pub id: String,
    /// The repository's directory inside the project, when the project has several.
    pub repo_prefix: Option<String>,
}

/// What finding a project needs from the hook that asks.
pub struct Ask<'a> {
    pub env: &'a Env,
    pub config: &'a Config,
    pub state_root: &'a Path,
    pub http: &'a Http,
    pub budget: &'a Budget,
    pub log: &'a HookLog,
}

/// The directory a hook resolves its project from: `CLAUDE_PROJECT_DIR`, as the bash hooks take it
/// (Claude Code always sets it); else the session's directory as the agent's payload names it
/// (`Event::cwd` — Antigravity starts its hooks in a directory of its own); else the process's.
pub fn hook_dir(env: &Env, session_cwd: &str) -> PathBuf {
    let named = env
        .get("CLAUDE_PROJECT_DIR")
        .map(|dir| PathBuf::from(crate::path_text::forward(dir)));
    let session =
        (!session_cwd.is_empty()).then(|| PathBuf::from(crate::path_text::forward(session_cwd)));
    named
        .or(session)
        .or_else(|| std::env::current_dir().ok())
        .unwrap_or_default()
}

/// `resolve` with a budget of its own, `allowance` from now: what a hook asks before it detaches.
pub fn find(
    env: &Env,
    config: &Config,
    log: &HookLog,
    dir: &Path,
    allowance: Duration,
) -> Option<Project> {
    let places = crate::places::Places::resolve(env);
    let http = Http::new(config);
    let budget = Budget::from_start(std::time::Instant::now(), allowance, env);
    let ask = Ask {
        env,
        config,
        state_root: &places.state_root,
        http: &http,
        budget: &budget,
        log,
    };
    resolve(&ask, dir)
}

pub fn resolve(ask: &Ask, project_dir: &Path) -> Option<Project> {
    let named = ask.env.get("AI_COUNCIL_PROJECT_NAME").map(str::to_owned);
    let name = named.clone().unwrap_or_else(|| base_name(project_dir));
    if let Some(id) = ask.config.project_override(&name) {
        return Some(Project {
            id,
            repo_prefix: None,
        });
    }
    // `hook_project_resolution_file` names the cache through `hook_project_state_dir`, which makes the
    // directory: every bash hook that asked for its project left it, found or not.
    let _ = state::ensure_project_state_dir(ask.state_root);
    let cache = resolution_file(ask.state_root, project_dir, &name);
    let cached = fresh(&cache);
    if let Some(project) = cached.as_ref().and_then(|(line, _)| resolved_project(line)) {
        return Some(project);
    }
    let token = ask.config.token.as_ref()?;
    let url = lookup_url(ask, project_dir, &name, named.is_some());
    // The leading space keeps the id empty for known() and for older readers.
    let no_match = format!(
        " no-visible-project {}",
        sha256_hex(&format!("{url}\n{token}"))
    );
    if cached.is_some_and(|(line, age)| line == no_match && age < NO_MATCH_CACHE_FOR) {
        return None;
    }
    let line = match ask_mcp_server(ask, &url, &name)? {
        Lookup::Found(line) => line,
        Lookup::NoVisibleMatch => no_match,
    };
    let _ = fs::write(cache, &line);
    resolved_project(&line)
}

/// `hook_known_project`: the project of `dir` as far as it is known without the network — the
/// config's own map, else a resolution some hook cached, however old (`hook_known_project` reads
/// the cache without its ten minutes: only asking again needs them).
pub fn known(env: &Env, config: &Config, state_root: &Path, dir: &Path) -> Option<Project> {
    let name = env
        .get("AI_COUNCIL_PROJECT_NAME")
        .map_or_else(|| base_name(dir), str::to_owned);
    if let Some(id) = config.project_override(&name) {
        return Some(Project {
            id,
            repo_prefix: None,
        });
    }
    // `hook_project_resolution_file` names the file through `hook_project_state_dir`, which makes
    // `_projects` and keeps the root private on the way: asked even outside a project.
    let _ = state::ensure_project_state_dir(state_root);
    let line = fs::read_to_string(resolution_file(state_root, dir, &name)).ok()?;
    resolved_project(line.trim_end_matches('\n'))
}

/// `hook_project_resolution_file DIR NAME`: `resolved-<name, / as _>@<path, / as %>`, or
/// `resolved-<name>-<16 hex of the path's sha256>` when that is longer than 200 characters.
/// On Windows a key containing filename separators or reserved characters uses its full digest.
pub fn resolution_file(state_root: &Path, dir: &Path, name: &str) -> PathBuf {
    let name = name.replace('/', "_");
    let path = dir.display().to_string();
    let mut key = format!("{name}@{}", path.replace('/', "%"));
    if cfg!(windows) && key.contains([':', '\\', '<', '>', '"', '|', '?', '*']) {
        key = sha256_hex(&key);
    } else if key.chars().count() > 200 {
        key = format!("{name}-{}", &sha256_hex(&path)[..16]);
    }
    state::project_state_dir(state_root).join(format!("resolved-{key}"))
}

/// `hook_query_string`: `name=value` pairs joined by `&`, each byte outside `A-Za-z0-9._/~-` as `%XX`.
pub fn query_string(pairs: &[(&str, &str)]) -> String {
    let encode = |value: &str| -> String {
        value
            .bytes()
            .map(|byte| match byte {
                b'A'..=b'Z' | b'a'..=b'z' | b'0'..=b'9' | b'.' | b'_' | b'/' | b'~' | b'-' => {
                    (byte as char).to_string()
                }
                _ => format!("%{byte:02X}"),
            })
            .collect()
    };
    let parts: Vec<String> = pairs
        .iter()
        .map(|(name, value)| format!("{name}={}", encode(value)))
        .collect();
    parts.join("&")
}

/// `hook_mcp_endpoint`: `AI_COUNCIL_MCP_URL`, else the config's (`Config::mcp_url`);
/// one trailing slash off.
pub fn mcp_endpoint(env: &Env, config: &Config) -> String {
    let configured = config.mcp_url.clone();
    let endpoint = env
        .get("AI_COUNCIL_MCP_URL")
        .map_or(configured, str::to_owned);
    endpoint
        .strip_suffix('/')
        .map_or(endpoint.clone(), str::to_owned)
}

enum Lookup {
    Found(String),
    NoVisibleMatch,
}

fn ask_mcp_server(ask: &Ask, url: &str, name: &str) -> Option<Lookup> {
    let cap = ask
        .env
        .get("AI_COUNCIL_TIMEOUT")
        .and_then(|s| s.parse().ok())
        .map_or(ASK_FOR, Duration::from_secs);
    let answer = match ask.http.get_within(url, ask.budget, cap) {
        Ok(answer) if answer.status == 200 => answer,
        Ok(answer) if answer.status == 404 && is_no_visible_match(&answer.body) => {
            ask.log
                .step("project resolution: no visible project matches");
            return Some(Lookup::NoVisibleMatch);
        }
        Ok(answer) => {
            return said(
                ask,
                &format!("mcp-server answered HTTP {} for {name}", answer.status),
            )
        }
        Err(_) => return said(ask, &format!("mcp-server answered HTTP 000 for {name}")),
    };
    found_project(ask, &answer.body)
}

fn found_project(ask: &Ask, body: &str) -> Option<Lookup> {
    let doc: Value = serde_json::from_str(body).unwrap_or(Value::Null);
    let (id, repo) = (field(&doc, "project_id"), field(&doc, "repository"));
    if id.is_empty() || !id.chars().all(|c| c.is_ascii_alphanumeric() || c == '-') {
        return said(ask, "mcp-server's answer names no project id");
    }
    ask.log.step(&format!(
        "project resolved by {}: {id}{}",
        or_unknown(&field(&doc, "matched_by")),
        spaced(&repo)
    ));
    Some(Lookup::Found(format!("{id}{}", spaced(&repo))))
}

fn is_no_visible_match(body: &str) -> bool {
    serde_json::from_str::<Value>(body)
        .is_ok_and(|doc| field(&doc, "code") == "no_visible_project_match")
}

/// `<mcp>/hooks/project?name=<name>&remote=<digest of origin>` — no remote when the name was given.
fn lookup_url(ask: &Ask, dir: &Path, name: &str, named: bool) -> String {
    let remote = if named {
        String::new()
    } else {
        git::remote_digest(dir)
    };
    let query = query_string(&[("name", name), ("remote", &remote)]);
    format!(
        "{}/hooks/project?{query}",
        mcp_endpoint(ask.env, ask.config)
    )
}

fn said(ask: &Ask, why: &str) -> Option<Lookup> {
    ask.log.step(&format!("project resolution: {why}"));
    None
}

fn spaced(text: &str) -> String {
    if text.is_empty() {
        String::new()
    } else {
        format!(" {text}")
    }
}

fn or_unknown(text: &str) -> &str {
    if text.is_empty() {
        "?"
    } else {
        text
    }
}

/// `_hook_take_resolution`: `<id>[ <repository>]`.
fn take(line: &str) -> Project {
    match line.split_once(' ') {
        Some((id, repo)) => Project {
            id: id.to_owned(),
            repo_prefix: Some(repo.to_owned()),
        },
        None => Project {
            id: line.to_owned(),
            repo_prefix: None,
        },
    }
}

fn resolved_project(line: &str) -> Option<Project> {
    let project = take(line);
    (!project.id.is_empty()).then_some(project)
}

fn fresh(cache: &Path) -> Option<(String, Duration)> {
    let file = fs::File::open(cache).ok()?;
    let age = file
        .metadata()
        .ok()?
        .modified()
        .ok()?
        .elapsed()
        .unwrap_or_default();
    if age >= CACHE_FOR {
        return None;
    }
    let line = std::io::read_to_string(file).ok()?;
    // `$(cat "$cache")`, as bash reads it: trailing newlines are not part of the line.
    Some((line.trim_end_matches('\n').to_owned(), age))
}

fn base_name(dir: &Path) -> String {
    dir.file_name()
        .map(|name| name.to_string_lossy().into_owned())
        .unwrap_or_default()
}

fn sha256_hex(text: &str) -> String {
    let hash = digest::digest(&digest::SHA256, text.as_bytes());
    hash.as_ref()
        .iter()
        .map(|byte| format!("{byte:02x}"))
        .collect()
}

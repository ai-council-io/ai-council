//! Is Council's MCP server registered in Claude Code, and how is it reached? `kb-gate.sh`'s
//! `_mcp_registration` (its embedded Python at 16a1ad7c) ported rule for rule (HK-3.2): the
//! `ai-council` entry the client uses, in its own order — local scope (`projects.<dir>` of
//! `.claude.json`), then the nearest `.mcp.json` in the project or any folder above it, then user
//! scope — and one sentence naming it. `.claude.json` lives in `$CLAUDE_CONFIG_DIR` when that is
//! set and in the home directory otherwise.
//!
//! Council's stdio bridge is named in both forms a machine can hold: the hook program's own
//! (`<hooks>/ai-council-bin/council-hooks mcp-bridge`, written since HK-3.4) and the Python
//! `mcp-bridge.py` it replaced, which the port keeps naming as the Python did.
//!
//! The sentence names an address only: scheme, host, port and path, rebuilt by Python's
//! `urlsplit` rules (`address`). A registration carries its token too, and a URL can hide one in
//! its userinfo or its query.
//!
//! Codex and Qwen Code keep the entry where Council's installer writes it: `[mcp_servers.ai-council]`
//! of `$CODEX_HOME/config.toml` (else `~/.codex`), read by a real TOML reader; `mcpServers.ai-council`
//! of `~/.qwen/settings.json`, whose `httpUrl` is Qwen's streamable HTTP (`url` there is SSE).
//!
//! Copilot CLI keeps it in `mcpServers.ai-council` of `${COPILOT_HOME:-~/.copilot}/mcp-config.json`;
//! CodeBuddy in the one user MCP file it reads (`codebuddy`); Kimi Code in its `mcp.json`, the
//! project's over the person's (`kimi_code`).
//!
//! What it does not do: see a dead server (the gate's denial budget is for that); tell which of
//! several `.mcp.json` wins or whether the person approved a project server — not measured; read
//! a Codex or Qwen server registered for one project only (`.codex/config.toml`, `.qwen/settings.json`
//! in the project) — not measured, and such a session is let through as unregistered; read the home
//! directory from the password database when HOME is not set; name a `type` or a `command` that is
//! not text the way Python's `repr` does (it names it as JSON).

use std::path::Path;

use serde_json::Value;

use crate::env::Env;

const SERVER: &str = "ai-council";

/// The sentence for the refusal when the server is registered: what it is and where it was read.
pub fn claude_code(env: &Env, project_dir: &str, cwd: &Path) -> Option<String> {
    let home_config = join(
        env.get("CLAUDE_CONFIG_DIR").or(env.home()).unwrap_or(""),
        ".claude.json",
    );
    let (entry, place) = registration(&home_config, &abspath(project_dir, cwd))?;
    // `"ai-council": null` is found, ends the search, and reads as not registered — as in Python.
    if entry.is_null() {
        return None;
    }
    Some(format!("{} (registered in {place})", describe(&entry)))
}

/// Codex's sentence: Council's table in the user's `config.toml`.
pub fn codex(env: &Env, _project_dir: &str, _cwd: &Path) -> Option<String> {
    let home = env
        .get("CODEX_HOME")
        .map(str::to_owned)
        .or_else(|| env.home().map(|home| join(home, ".codex")))?;
    let path = join(&home, "config.toml");
    let text = std::fs::read_to_string(&path).ok()?;
    let config = crate::install::toml_table::parse(&text).ok()?;
    let entry = config.get("mcp_servers")?.get(SERVER)?;
    Some(format!("{} (registered in {path})", describe(entry)))
}

/// Qwen Code's sentence: Council's entry in the user's `settings.json`.
pub fn qwen_code(env: &Env, _project_dir: &str, _cwd: &Path) -> Option<String> {
    let path = join(&join(env.home()?, ".qwen"), "settings.json");
    let mut entry = servers(&load(&path)).get(SERVER)?.clone();
    let streamable = entry.get("httpUrl").filter(|url| truthy(url)).cloned();
    if let (Some(url), Some(map)) = (streamable, entry.as_object_mut()) {
        if !map.get("url").is_some_and(truthy) {
            map.insert("url".to_owned(), url);
            map.entry("type").or_insert_with(|| Value::from("http"));
        }
    }
    Some(format!("{} (registered in {path})", describe(&entry)))
}

/// Copilot CLI's sentence: Council's entry in `${COPILOT_HOME:-~/.copilot}/mcp-config.json`.
pub fn copilot_cli(env: &Env, _project_dir: &str, _cwd: &Path) -> Option<String> {
    let home = match env.get("COPILOT_HOME").filter(|home| !home.is_empty()) {
        Some(home) => home.to_owned(),
        None => join(env.home()?, ".copilot"),
    };
    let path = join(&home, "mcp-config.json");
    let entry = servers(&load(&path)).get(SERVER)?.clone();
    Some(format!("{} (registered in {path})", describe(&entry)))
}

/// CodeBuddy's sentence: Council's entry in the ONE user MCP file CodeBuddy reads — the first of
/// `.mcp.json` and `mcp.json` in `${CODEBUDDY_CONFIG_DIR:-~/.codebuddy}` and `~/.codebuddy.json` that
/// exists (measured on 2.188.1: with all three there only `.mcp.json`'s servers were offered).
pub fn codebuddy(env: &Env, _project_dir: &str, _cwd: &Path) -> Option<String> {
    let home = env.home()?;
    let config = match env
        .get("CODEBUDDY_CONFIG_DIR")
        .filter(|dir| !dir.is_empty())
    {
        Some(dir) => dir.to_owned(),
        None => join(home, ".codebuddy"),
    };
    let candidates = [
        join(&config, ".mcp.json"),
        join(&config, "mcp.json"),
        join(home, ".codebuddy.json"),
    ];
    let path = candidates
        .into_iter()
        .find(|path| Path::new(path).is_file())?;
    let entry = servers(&load(&path)).get(SERVER)?.clone();
    Some(format!("{} (registered in {path})", describe(&entry)))
}

/// Droid's own registration: `mcpServers.ai-council` in `~/.factory/mcp.json`, where the installer writes it.
pub fn factory_droid(env: &Env, _project_dir: &str, _cwd: &Path) -> Option<String> {
    let path = join(&join(env.home()?, ".factory"), "mcp.json");
    let entry = servers(&load(&path)).get(SERVER)?.clone();
    Some(format!("{} (registered in {path})", describe(&entry)))
}

/// Kimi Code's sentence: the project's `.kimi-code/mcp.json` and `.mcp.json`, which Kimi merges over
/// the person's, then `${KIMI_CODE_HOME:-~/.kimi-code}/mcp.json`.
pub fn kimi_code(env: &Env, project_dir: &str, cwd: &Path) -> Option<String> {
    let project = abspath(project_dir, cwd);
    let home = match env.get("KIMI_CODE_HOME").filter(|home| !home.is_empty()) {
        Some(home) => home.to_owned(),
        None => join(env.home()?, ".kimi-code"),
    };
    [
        join(&join(&project, ".kimi-code"), "mcp.json"),
        join(&project, ".mcp.json"),
        join(&home, "mcp.json"),
    ]
    .into_iter()
    .find_map(|path| {
        let entry = servers(&load(&path)).get(SERVER)?.clone();
        Some(format!("{} (registered in {path})", describe(&entry)))
    })
}

/// Junie's one user MCP file, `${JUNIE_HOME:-~/.junie}/mcp/mcp.json` — the place the installer writes
/// (measured on 26.11.4, `knowledge/note/57d3d0917c4e43fb9e2b3e8419832ef5`).
pub fn junie(env: &Env, _project_dir: &str, _cwd: &Path) -> Option<String> {
    let home = match env.get("JUNIE_HOME").filter(|home| !home.is_empty()) {
        Some(home) => home.to_owned(),
        None => join(env.home()?, ".junie"),
    };
    let path = join(&join(&home, "mcp"), "mcp.json");
    let entry = servers(&load(&path)).get(SERVER)?.clone();
    Some(format!("{} (registered in {path})", describe(&entry)))
}

fn registration(home_config: &str, project_dir: &str) -> Option<(Value, String)> {
    let home = load(home_config);
    let local = home
        .get("projects")
        .and_then(|p| p.get(project_dir))
        .map_or(Value::Null, servers);
    if let Some(entry) = local.get(SERVER) {
        return Some((entry.clone(), format!("{home_config} (local scope)")));
    }
    let mut here = project_dir.to_owned();
    loop {
        let path = join(&here, ".mcp.json");
        if let Some(entry) = servers(&load(&path)).get(SERVER) {
            return Some((entry.clone(), path));
        }
        let parent = dirname(&here);
        if parent == here {
            break;
        }
        here = parent;
    }
    servers(&home)
        .get(SERVER)
        .map(|entry| (entry.clone(), home_config.to_owned()))
}

/// A file's JSON object, or an empty one for a file that is missing, unreadable or not an object.
fn load(path: &str) -> Value {
    std::fs::read_to_string(path)
        .ok()
        .and_then(|text| serde_json::from_str::<Value>(&text).ok())
        .filter(Value::is_object)
        .unwrap_or(Value::Object(Default::default()))
}

/// `mcpServers` when it is an object; `Null` (which has no key) otherwise.
fn servers(data: &Value) -> Value {
    data.get("mcpServers")
        .filter(|s| s.is_object())
        .cloned()
        .unwrap_or(Value::Null)
}

fn describe(entry: &Value) -> String {
    let Some(map) = entry.as_object() else {
        return "an ai-council registration this gate cannot read".to_owned();
    };
    let args = map
        .get("args")
        .and_then(Value::as_array)
        .cloned()
        .unwrap_or_default();
    let command = or_empty(map.get("command"));
    if let Some(which) = which_bridge(&command, &args) {
        return bridge(which, map.get("env").filter(|e| e.is_object()));
    }
    if map.get("url").is_some_and(truthy) {
        return reached(map);
    }
    let name = command.rsplit('/').next().unwrap_or("").to_owned();
    let name = if name.is_empty() {
        "an unnamed command".to_owned()
    } else {
        name
    };
    format!("a {} command, {name}", kind_of(map, "stdio"))
}

/// A server reached at an address: its transport and where.
fn reached(map: &serde_json::Map<String, Value>) -> String {
    let kind = kind_of(map, "http");
    match address(&or_empty(map.get("url"))) {
        url if url.is_empty() => format!("{kind} to an address that is not a URL"),
        url => format!("{kind} to {url}"),
    }
}

/// `entry.get("type") or <fallback>`.
fn kind_of(map: &serde_json::Map<String, Value>, fallback: &str) -> String {
    map.get("type")
        .filter(|t| truthy(t))
        .map_or(fallback.to_owned(), py_str)
}

/// Which of Council's stdio bridges a registration starts, if it starts one: the hook program run as
/// its `mcp-bridge` service (the program's file name, whatever directory and separator, and that
/// argument — with `--self-update` after it for an agent without Council's hooks), or the Python
/// `mcp-bridge.py` named as the command or any argument.
fn which_bridge(command: &str, args: &[Value]) -> Option<&'static str> {
    let name = command.rsplit(['/', '\\']).next().unwrap_or("");
    let is_service = match args {
        [Value::String(only)] => only == "mcp-bridge",
        [Value::String(service), Value::String(flag)] => {
            service == "mcp-bridge" && flag == crate::bridge::SELF_UPDATE
        }
        _ => false,
    };
    if matches!(name, "council-hooks" | "council-hooks.exe") && is_service {
        return Some("council-hooks mcp-bridge");
    }
    std::iter::once(command.to_owned())
        .chain(args.iter().map(py_str))
        .any(|a| a.ends_with("mcp-bridge.py"))
        .then_some("mcp-bridge.py")
}

fn bridge(which: &str, env: Option<&Value>) -> String {
    let url = address(&or_empty(env.and_then(|e| e.get("AI_COUNCIL_MCP_URL"))));
    if url.is_empty() {
        return format!(
            "the stdio bridge ({which}), whose registration names no address \
             (AI_COUNCIL_MCP_URL is not set), so it forwards nowhere"
        );
    }
    format!("the stdio bridge ({which}), which forwards to {url}")
}

/// Scheme, host, port and path, and nothing else — empty for what `urlsplit` cannot read.
pub fn address(url: &str) -> String {
    let Some(parts) = split(url.trim()) else {
        return String::new();
    };
    if parts.scheme.is_empty() || parts.host.is_empty() {
        return String::new();
    }
    let host = if parts.host.contains(':') {
        format!("[{}]", parts.host)
    } else {
        parts.host
    };
    let port = parts
        .port
        .filter(|p| *p != 0)
        .map(|p| format!(":{p}"))
        .unwrap_or_default();
    format!("{}://{host}{port}{}", parts.scheme, parts.path)
}

struct Parts {
    scheme: String,
    host: String,
    port: Option<u32>,
    path: String,
}

/// `urlsplit(url)` with `.hostname` and `.port` read: `None` where Python raises `ValueError`.
fn split(url: &str) -> Option<Parts> {
    let url: String = url
        .chars()
        .filter(|c| !matches!(c, '\t' | '\r' | '\n'))
        .collect();
    let (scheme, rest) = scheme_of(&url);
    let (netloc, rest) = match rest.strip_prefix("//") {
        Some(after) => after.split_at(after.find(['/', '?', '#']).unwrap_or(after.len())),
        None => ("", rest),
    };
    check_brackets(netloc)?;
    let path = rest.split(['?', '#']).next().unwrap_or("").to_owned();
    let (host, port) = host_and_port(netloc);
    Some(Parts {
        scheme,
        host,
        port: port_number(port)?,
        path,
    })
}

fn scheme_of(url: &str) -> (String, &str) {
    let Some(i) = url.find(':') else {
        return (String::new(), url);
    };
    let name = &url[..i];
    let valid = name.chars().next().is_some_and(|c| c.is_ascii_alphabetic())
        && name
            .chars()
            .all(|c| c.is_ascii_alphanumeric() || matches!(c, '+' | '-' | '.'));
    if valid {
        (name.to_ascii_lowercase(), &url[i + 1..])
    } else {
        (String::new(), url)
    }
}

/// `_hostinfo`: the host (lowercased, its zone kept as written) and the port text after it.
fn host_and_port(netloc: &str) -> (String, &str) {
    let info = netloc.rsplit_once('@').map_or(netloc, |(_, info)| info);
    let (host, port) = match info.split_once('[') {
        Some((_, bracketed)) => {
            let (host, after) = bracketed.split_once(']').unwrap_or((bracketed, ""));
            (host, after.split_once(':').map_or("", |(_, p)| p))
        }
        None => info.split_once(':').unwrap_or((info, "")),
    };
    let host = match host.split_once('%') {
        Some((name, zone)) => format!("{}%{zone}", name.to_lowercase()),
        None => host.to_lowercase(),
    };
    (host, port)
}

/// `.port`: `None` for no port, `Some(None)`-like failure as `None` from the caller's `?`.
fn port_number(port: &str) -> Option<Option<u32>> {
    if port.is_empty() {
        return Some(None);
    }
    if !port.chars().all(|c| c.is_ascii_digit()) {
        return None;
    }
    let value = port.trim_start_matches('0');
    let number: u64 = if value.is_empty() {
        0
    } else {
        value.parse().ok()?
    };
    (number <= 65_535).then_some(Some(number as u32))
}

/// Python 3.12's bracket checks on the netloc: balanced, nothing before `[`, a port after `]`,
/// and an IPv6 address (or an `IPvFuture`) inside — never an IPv4 one.
fn check_brackets(netloc: &str) -> Option<()> {
    if netloc.contains('[') != netloc.contains(']') {
        return None;
    }
    let info = netloc.rsplit_once('@').map_or(netloc, |(_, info)| info);
    let Some((before, bracketed)) = info.split_once('[') else {
        return Some(());
    };
    let (host, after) = bracketed.split_once(']').unwrap_or((bracketed, ""));
    if !before.is_empty() || (!after.is_empty() && !after.starts_with(':')) {
        return None;
    }
    if let Some(future) = host.strip_prefix('v') {
        let (hex, tail) = future.split_once('.')?;
        let valid =
            !hex.is_empty() && hex.chars().all(|c| c.is_ascii_hexdigit()) && !tail.is_empty();
        return valid.then_some(());
    }
    let address = match host.split_once('%') {
        Some((address, zone)) if !zone.is_empty() && !zone.contains('%') => address,
        Some(_) => return None,
        None => host,
    };
    address.parse::<std::net::Ipv6Addr>().ok().map(|_| ())
}

/// Python truthiness of a JSON value.
fn truthy(value: &Value) -> bool {
    match value {
        Value::Null => false,
        Value::Bool(b) => *b,
        Value::Number(n) => n.as_f64() != Some(0.0),
        Value::String(s) => !s.is_empty(),
        Value::Array(a) => !a.is_empty(),
        Value::Object(o) => !o.is_empty(),
    }
}

/// `str(x or "")`.
fn or_empty(value: Option<&Value>) -> String {
    value.filter(|v| truthy(v)).map(py_str).unwrap_or_default()
}

/// `str(x)` for the scalars a registration holds; arrays and objects as JSON.
fn py_str(value: &Value) -> String {
    match value {
        Value::String(s) => s.clone(),
        Value::Bool(true) => "True".to_owned(),
        Value::Bool(false) => "False".to_owned(),
        Value::Null => "None".to_owned(),
        other => other.to_string(),
    }
}

/// `os.path.join(dir, name)` for a bare file name.
fn join(dir: &str, name: &str) -> String {
    match dir {
        "" => name.to_owned(),
        d if d.ends_with('/') => format!("{d}{name}"),
        d => format!("{d}/{name}"),
    }
}

/// `os.path.dirname` of a normalised absolute path.
pub(crate) fn dirname(path: &str) -> String {
    match path.rfind('/') {
        Some(0) => "/".to_owned(),
        Some(i) => path[..i].to_owned(),
        None => String::new(),
    }
}

/// `os.path.abspath`: made absolute from `cwd`, then `normpath` — lexical, no link is followed.
pub(crate) fn abspath(path: &str, cwd: &Path) -> String {
    let joined = if path.starts_with('/') {
        path.to_owned()
    } else {
        join(&cwd.to_string_lossy(), path)
    };
    let mut parts: Vec<&str> = Vec::new();
    for part in joined.split('/') {
        match part {
            "" | "." => {}
            ".." => {
                parts.pop();
            }
            other => parts.push(other),
        }
    }
    let lead = if joined.starts_with("//") && !joined.starts_with("///") {
        "//"
    } else {
        "/"
    };
    format!("{lead}{}", parts.join("/"))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn an_address_keeps_no_secret() {
        assert_eq!(
            address("http://u:p@Host:080/mcp?token=1"),
            "http://host:80/mcp"
        );
        assert_eq!(address("http://[::1]:8090/mcp"), "http://[::1]:8090/mcp");
        assert_eq!(address("http://[1.2.3.4]/"), "");
        assert_eq!(address("http://h:x/"), "");
        assert_eq!(address("localhost:8090"), "");
    }
}

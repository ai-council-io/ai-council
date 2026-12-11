//! Council's MCP server in DeepSeek Harness's home patch layer (`${DSH_HOME:-~/.dsh}/cordis.patch.yml`,
//! applied after every profile's own patch): a row of its own, `@deepseek-ai/dsh-mcp-client`, inserted
//! by Council's entry `- insert:` and set or taken out line by line (`yaml_block::put_root_item`).
//!
//! Council does not target the profile's `mcp-manager` row: a patch row with `config` replaces that
//! row's whole config, which would take away every server the person added in Settings. The row is the
//! program's stdio bridge, its address and key in the row's `env` — the desktop app gives its servers
//! none of the person's shell environment — so the file holds the key and becomes its owner's alone.
//!
//! What it does not do: write an `http` row (the registry gives this format bridges only); read a key
//! the person rewrote in a form other than a quoted or plain `AI_COUNCIL_MCP_TOKEN:` line.

use serde_json::{json, Map, Value};

use super::server::{read, Server, SERVER};
use super::yaml_server::lines;
use crate::env::Env;
use crate::install::files::write_keeping_mode;
use crate::install::yaml_block;

/// The plugin that carries one MCP server into a dsh composition.
const PLUGIN: &str = "@deepseek-ai/dsh-mcp-client";
const TOKEN: &str = "AI_COUNCIL_MCP_TOKEN";

pub fn put(server: &Server, env: &Env, url: &str, token: &str) -> Result<String, String> {
    let config = server.config.display();
    let text = read(&server.config)?;
    let refused = |why: String| format!("{config}: {why}; it was not changed");
    let ours = yaml_block::root_item_lines(&text, SERVER)
        .map_err(refused)?
        .map(|lines| kept_key(&lines));
    let entry = server.entry(env, url, token, ours.as_ref())?;
    let after = yaml_block::put_root_item(&text, SERVER, &row(&entry)).map_err(refused)?;
    if after == text {
        return Ok(format!("{config}: already as Council writes it"));
    }
    write_keeping_mode(&server.config, &after, true)?;
    Ok(format!("{config}: the {SERVER} server written"))
}

pub fn drop(server: &Server) -> Result<String, String> {
    let config = server.config.display();
    if !server.config.is_file() {
        return Ok(format!("{config}: absent"));
    }
    let text = read(&server.config)?;
    let after = yaml_block::drop_root_item(&text, SERVER)
        .map_err(|why| format!("{config}: {why}; it was not changed"))?;
    if after == text {
        return Ok(format!("{config}: no {SERVER} server"));
    }
    write_keeping_mode(&server.config, &after, true)?;
    Ok(format!("{config}: the {SERVER} server taken out"))
}

/// Council's entry: `- insert:` over the one row that mounts the bridge.
fn row(entry: &Value) -> Vec<String> {
    let mut row = Map::new();
    row.insert("name".to_owned(), json!(PLUGIN));
    row.insert("config".to_owned(), entry.clone());
    let mut out = vec!["- insert:".to_owned(), format!("    - id: {SERVER}")];
    out.extend(lines(&row).into_iter().map(|line| format!("      {line}")));
    out
}

/// Council's own entry read back as far as its key goes, so a run without a key keeps it.
fn kept_key(lines: &[String]) -> Value {
    let value = lines.iter().find_map(|line| {
        let (name, value) = line.trim().split_once(':')?;
        (name == TOKEN).then(|| value.trim().to_owned())
    });
    let value = value.map(|value| {
        if value.starts_with('"') {
            serde_json::from_str::<String>(&value).unwrap_or_default()
        } else {
            value.trim_matches('\'').to_owned()
        }
    });
    json!({"env": {TOKEN: value.unwrap_or_default()}})
}

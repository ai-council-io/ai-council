//! Council's plugin in DeepSeek Harness, whose Cordis loader composes plugins from patch layers: the
//! plugin's two files (`plugin.rs`: `index.js` and `registration.json` in
//! `<levels.hooks.place>/ai-council/`) and a row of Council's own in the home patch
//! (`install.hooks.patch`, `${DSH_HOME:-~/.dsh}/cordis.patch.yml`) — `- insert:` over one row,
//! `id: ai-council-hooks`, whose `name` is the `file://` address of `index.js`. The loader imports a
//! plugin by that address (measured on 0.2.2-rc.5), so every profile, the desktop app's included,
//! runs it with no package installed and no network.
//!
//! The patch is the file Council's MCP row lives in too (`cordis_server.rs`); each row is put in and
//! taken out alone, and the file stays its owner's alone, since that row carries the key.
//!
//! What it does not do: install the Claude Code hooks bridge (`@deepseek-ai/dsh-hooks-claude-code`) —
//! the app does not carry it, and a profile gets it only from npm.

use std::path::{Path, PathBuf};

use serde_json::{json, Map, Value};

use super::plugin::Plugin;
use super::server::read;
use super::yaml_server::lines;
use crate::agents_here::resolve;
use crate::env::Env;
use crate::install::files::write_keeping_mode;
use crate::install::yaml_block;

/// The id of Council's row in the patch, beside the MCP row's `ai-council`.
const ROW: &str = "ai-council-hooks";

pub struct CordisPlugin {
    plugin: Plugin,
    /// The plugin file the row names.
    index: PathBuf,
    /// The patch layer the row goes in; `None` when its place cannot be worked out here.
    patch: Option<PathBuf>,
}

impl CordisPlugin {
    pub fn of(env: &Env, record: &Value, place: &Path) -> Self {
        Self {
            plugin: Plugin::of(record, place),
            index: place.join(super::server::SERVER).join("index.js"),
            patch: resolve(
                &record["install"]["hooks"]["patch"],
                env,
                std::env::consts::OS,
            ),
        }
    }

    pub fn describe(&self) -> Vec<String> {
        let mut out = self.plugin.describe();
        if let Some(patch) = &self.patch {
            out.push(format!(
                "      hooks     {} (the {ROW} row that loads it)",
                patch.display()
            ));
        }
        out
    }

    /// The plugin's files, then the row that loads them: a row naming no file would fail the agent's
    /// boot of that plugin. A patch the row cannot go in is refused before anything is written.
    pub fn put(&self, env: &Env) -> Result<String, String> {
        let patch = self.patch()?;
        let text = read(patch)?;
        let refused = |why: String| format!("{}: {why}; it was not changed", patch.display());
        let after = yaml_block::put_root_item(&text, ROW, &row(&self.index)).map_err(refused)?;
        let files = self.plugin.put(env)?;
        if after == text {
            return Ok(format!(
                "{files}; {}: the {ROW} row in place",
                patch.display()
            ));
        }
        write_keeping_mode(patch, &after, true)?;
        Ok(format!(
            "{files}; {}: the {ROW} row written",
            patch.display()
        ))
    }

    /// The row first, so no profile is left loading a file that is gone; then the plugin's files.
    /// The plugin's files and the patch layer that loads it.
    pub fn files(&self) -> Vec<PathBuf> {
        let mut files = self.plugin.files();
        files.extend(self.patch.clone());
        files
    }

    pub fn drop(&self) -> Result<String, String> {
        let patch = self.patch()?;
        let row = if patch.is_file() {
            let text = read(patch)?;
            let after = yaml_block::drop_root_item(&text, ROW)
                .map_err(|why| format!("{}: {why}; it was not changed", patch.display()))?;
            if after == text {
                format!("{}: no {ROW} row", patch.display())
            } else {
                write_keeping_mode(patch, &after, true)?;
                format!("{}: the {ROW} row taken out", patch.display())
            }
        } else {
            format!("{}: absent", patch.display())
        };
        Ok(format!("{row}; {}", self.plugin.drop()?))
    }

    fn patch(&self) -> Result<&Path, String> {
        self.patch.as_deref().ok_or_else(|| {
            "where DeepSeek Harness keeps its home patch could not be worked out on this machine, so \
             nothing was written"
                .to_owned()
        })
    }
}

/// Council's entry: `- insert:` over the one row that loads the plugin by its address.
fn row(index: &Path) -> Vec<String> {
    let mut row = Map::new();
    row.insert("name".to_owned(), json!(file_url(index)));
    let mut out = vec!["- insert:".to_owned(), format!("    - id: {ROW}")];
    out.extend(lines(&row).into_iter().map(|line| format!("      {line}")));
    out
}

/// `path` as a `file://` address: forward slashes, a Windows drive after a third slash, and every
/// byte outside the unreserved set and `/`, `:` percent-encoded.
pub fn file_url(path: &Path) -> String {
    let text = crate::path_text::forward(&path.to_string_lossy());
    let rooted = if text.starts_with('/') {
        text
    } else {
        format!("/{text}")
    };
    let mut out = String::from("file://");
    for byte in rooted.bytes() {
        if byte.is_ascii_alphanumeric() || b"-._~/:".contains(&byte) {
            out.push(char::from(byte));
        } else {
            out.push_str(&format!("%{byte:02X}"));
        }
    }
    out
}

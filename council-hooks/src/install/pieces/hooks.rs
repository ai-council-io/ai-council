//! Council's hooks in an agent, in the form the agent reads them in: YAML settings (`yaml_hooks.rs`,
//! Hermes), an array of TOML tables (`toml_hooks.rs`, Kimi Code), JSON in the agent's layout (`json_hooks.rs`: Codex, Grok Build, Qwen Code, Gemini CLI,
//! Antigravity, Cursor), or Council's plugin, which the agent runs in its own process (`plugin.rs`:
//! pi, oh-my-pi, opencode; with a row of its own in a Cordis patch layer, `cordis_plugin.rs`: DeepSeek
//! Harness), or a file per event (`event_files.rs`: Cline) — by `levels.hooks.format` of the agent's
//! record.

use std::path::PathBuf;

use serde_json::Value;

use super::claude_plugin::ClaudePlugin;
use super::cordis_plugin::CordisPlugin;
use super::event_files::EventFiles;
use super::json_hooks::JsonHooks;
use super::plugin::Plugin;
use super::toml_hooks::TomlHooks;
use super::yaml_hooks::YamlHooks;
use crate::agents_install::{CLAUDE_PLUGIN, CORDIS, EVENT_FILES};
use crate::env::Env;

pub enum Hooks {
    Yaml(YamlHooks),
    Toml(TomlHooks),
    Json(JsonHooks),
    Plugin(Plugin),
    Cordis(CordisPlugin),
    Files(EventFiles),
    /// Council's plugin in Claude Code's form, in a directory of its own — Claude Desktop's Cowork
    /// (`claude_plugin.rs`).
    Claude(ClaudePlugin),
}

impl Hooks {
    /// The hooks the registry gives `record`, at `place`.
    pub fn of(env: &Env, record: &Value, place: PathBuf) -> Self {
        let format = record["levels"]["hooks"]["format"]
            .as_str()
            .unwrap_or_default();
        if format == "yaml" {
            Self::Yaml(YamlHooks::of(record, place))
        } else if format == "toml" {
            Self::Toml(TomlHooks::of(record, place))
        } else if format == EVENT_FILES {
            Self::Files(EventFiles::of(record, &place))
        } else if format == CORDIS {
            Self::Cordis(CordisPlugin::of(env, record, &place))
        } else if format == CLAUDE_PLUGIN {
            Self::Claude(ClaudePlugin::of(record, &place))
        } else if format.starts_with("JavaScript") {
            Self::Plugin(Plugin::of(record, &place))
        } else {
            Self::Json(JsonHooks::of(record, place))
        }
    }

    /// What the person must do themselves for these hooks to run, when there is something.
    pub fn act(&self) -> Option<&str> {
        let act = match self {
            Self::Yaml(hooks) => hooks.act(),
            Self::Json(hooks) => hooks.act(),
            Self::Plugin(hooks) => hooks.act(),
            Self::Claude(hooks) => hooks.act(),
            Self::Toml(_) | Self::Cordis(_) | Self::Files(_) => "",
        };
        (!act.is_empty()).then_some(act)
    }

    pub fn describe(&self) -> Vec<String> {
        match self {
            Self::Yaml(hooks) => hooks.describe(),
            Self::Toml(hooks) => hooks.describe(),
            Self::Json(hooks) => hooks.describe(),
            Self::Plugin(plugin) => plugin.describe(),
            Self::Cordis(plugin) => plugin.describe(),
            Self::Files(files) => files.describe(),
            Self::Claude(plugin) => plugin.describe(),
        }
    }

    pub fn put(&self, env: &Env) -> Result<String, String> {
        match self {
            Self::Yaml(hooks) => hooks.put(env),
            Self::Toml(hooks) => hooks.put(env),
            Self::Json(hooks) => hooks.put(env),
            Self::Plugin(plugin) => plugin.put(env),
            Self::Cordis(plugin) => plugin.put(env),
            Self::Files(files) => files.put(env),
            Self::Claude(plugin) => plugin.put(env),
        }
    }

    /// The files the hooks are in.
    pub fn files(&self) -> Vec<PathBuf> {
        match self {
            Self::Yaml(hooks) => vec![hooks.file()],
            Self::Toml(hooks) => vec![hooks.file()],
            Self::Json(hooks) => vec![hooks.file()],
            Self::Plugin(plugin) => plugin.files(),
            Self::Cordis(plugin) => plugin.files(),
            Self::Files(files) => files.files(),
            Self::Claude(plugin) => plugin.files(),
        }
    }

    pub fn drop(&self, env: &Env) -> Result<String, String> {
        match self {
            Self::Yaml(hooks) => hooks.drop(env),
            Self::Toml(hooks) => hooks.drop(env),
            Self::Json(hooks) => hooks.drop(env),
            Self::Plugin(plugin) => plugin.drop(),
            Self::Cordis(plugin) => plugin.drop(),
            Self::Files(files) => files.drop(),
            Self::Claude(plugin) => plugin.drop(),
        }
    }
}

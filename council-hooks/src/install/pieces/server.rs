//! Council's MCP entry in one agent's JSON settings, in the form the registry gives it
//! (`install.mcp.form`): `http` — `{**extra, <url_key>: url, "headers": {"Authorization": "Bearer …"}}`;
//! `bridge` — the program's own stdio bridge, `{**extra, "command", "args": ["mcp-bridge"], "env"}` in
//! the agent's own stdio form (`server_bridge.rs`);
//! for an agent Council puts no hooks into, `["mcp-bridge", "--self-update"]`: its bridge is then the
//! one thing that keeps the install current (HK-D21).
//!
//! A run without a key keeps the key Council's own entry already holds, in either form — an `http`
//! entry's header or a bridge's `env` — so an install moving the agent from one form to the other
//! keeps the person's key (never a variable the entry names). Without one, the entry names
//! `placeholder` — the variable in the agent's own expansion syntax, given only for an agent
//! measured or documented to expand it in the place it goes: a header, or the bridge's `env`; a
//! bridge in an agent measured to hand its servers its own environment (`inherits_environment` —
//! Kimi Code, Antigravity, which expand nothing there) carries no key, and reads
//! `AI_COUNCIL_API_TOKEN` there itself — or is refused.
//!
//! The headers go under `headers_key` (`headers` unless the registry names the agent's own, Codex's
//! `http_headers`). Without any key, an agent whose entry can name the variable its key is read from
//! (`token_env_key`, Codex's `bearer_token_env_var`) gets that instead of a header.
//!
//! The file: plain JSON is rewritten whole; a file with comments or trailing commas gets
//! `<key>.ai-council` set or taken out and nothing else (`jsonc`), and the edit is refused unless it
//! reads back as Council wrote it. Where the registry says the file is YAML or TOML
//! (`levels.mcp.format`), the entry goes in as YAML lines (`yaml_server.rs`) or as Council's own
//! TOML table (`toml_server.rs`) instead, and into a dsh loader patch (`yaml patch`) as a row of its
//! own (`cordis_server.rs`). The file holds the key, so it becomes its owner's alone. A file Council's
//! entry was all of goes with the entry (`files::write_or_take_out`).

use std::fs;
use std::io::ErrorKind;
use std::path::{Path, PathBuf};

use serde_json::{json, Map, Value};

use crate::env::Env;
use crate::install::files::{pretty, write_or_take_out};
use crate::install::jsonc;

use super::server_bridge::{is_executable, Stdio};
use super::server_key::{http_token_in, key_in, BRIDGE_TOKEN};

pub const SERVER: &str = "ai-council";
/// The variable an agent that reads its key from the environment is told to read.
const TOKEN_VARIABLE: &str = "AI_COUNCIL_API_TOKEN";

#[derive(PartialEq)]
enum Format {
    Json,
    Yaml,
    Toml,
    /// A dsh loader patch: a YAML list Council adds a row of its own to (`cordis_server.rs`).
    CordisPatch,
}

enum Form {
    Http(Http),
    /// The bridge in the agent's stdio form, and the variable its `env` names when no key is given
    /// (`""`: refused, unless the agent hands the bridge its environment — `inherits`).
    Bridge {
        placeholder: String,
        inherits: bool,
        stdio: Stdio,
    },
}

/// An `http` entry's fields as the registry names them for the agent.
struct Http {
    placeholder: String,
    url_key: String,
    headers_key: String,
    token_env_key: String,
}

pub struct Server {
    pub(super) config: PathBuf,
    pub(super) codex: bool,
    key: Vec<String>,
    format: Format,
    form: Form,
    extra: Map<String, Value>,
    note: Option<String>,
    /// What the person must do themselves for the server to load (`install.mcp.act`).
    act: Option<String>,
    /// Why a bridge without a key would not work in this agent (`install.mcp.no_environment`).
    no_environment: String,
    /// Whether the bridge checks the install at its start: Council puts no hooks into the agent.
    bridge_updates: bool,
}

impl Server {
    /// The entry the registry describes for `record`, in `config`.
    pub fn of(record: &Value, config: PathBuf) -> Self {
        let shape = &record["install"]["mcp"];
        Self {
            config,
            codex: record["id"] == "codex",
            key: key_of(record),
            format: match record["levels"]["mcp"]["format"].as_str() {
                Some("yaml") => Format::Yaml,
                Some("toml") => Format::Toml,
                Some("yaml patch") => Format::CordisPatch,
                _ => Format::Json,
            },
            form: form_of(shape),
            extra: shape["extra"].as_object().cloned().unwrap_or_default(),
            note: shape["note"].as_str().map(str::to_owned),
            act: shape["act"].as_str().map(str::to_owned),
            no_environment: shape["no_environment"].as_str().map_or_else(
                || "the agent is not known to give its servers your environment".to_owned(),
                str::to_owned,
            ),
            // The bridge updates where the agent's hooks do not reach every session: an agent with no
            // hooks at all, or one whose hooks come only where the person has put them (`self_update`,
            // Claude Desktop — the chat has no hooks, so the bridge is its only updater there).
            bridge_updates: shape["self_update"].as_bool().unwrap_or_else(|| {
                !crate::agents::strings(&record["install"]["levels"])
                    .unwrap_or_default()
                    .contains(&"hooks")
            }),
        }
    }

    pub fn act(&self) -> Option<&str> {
        self.act.as_deref()
    }

    /// The settings file the entry is in.
    pub fn file(&self) -> PathBuf {
        self.config.clone()
    }

    pub fn describe(&self) -> Vec<String> {
        let through = match self.form {
            Form::Bridge { .. } => ", through the hook program's MCP bridge",
            Form::Http(_) => "",
        };
        let mut lines = vec![format!(
            "      MCP       {} ({}.{SERVER}{through})",
            self.config.display(),
            self.key.join(".")
        )];
        lines.extend(self.note.iter().map(|note| format!("      {note}")));
        lines
    }

    /// The top-level key of a YAML file the entry goes under.
    pub(super) fn parent(&self) -> &str {
        self.key.first().map_or("", String::as_str)
    }

    /// The path of Council's own table in a TOML file: the key, then the server's name.
    pub(super) fn table_path(&self) -> Vec<&str> {
        let mut path: Vec<&str> = self.key.iter().map(String::as_str).collect();
        path.push(SERVER);
        path
    }

    /// What the line says when the entry names the variable the agent reads its key from — in a
    /// field of its own (`token_env_key`) or as the agent's placeholder in the header.
    pub(super) fn names_the_variable(&self, entry: &Value) -> Option<String> {
        let named = match &self.form {
            Form::Bridge {
                inherits, stdio, ..
            } if *inherits => {
                return entry[stdio.env_key()].get(BRIDGE_TOKEN).is_none().then(|| {
                    format!(
                        " — no key was given, so the bridge reads the one in ${TOKEN_VARIABLE} of the \
                         agent's environment"
                    )
                });
            }
            Form::Bridge {
                placeholder, stdio, ..
            } => {
                let named = entry[stdio.env_key()][BRIDGE_TOKEN].as_str();
                !placeholder.is_empty() && named == Some(placeholder)
            }
            Form::Http(http) => {
                let field = &http.token_env_key;
                let header = entry[&http.headers_key]["Authorization"].as_str();
                (!http.placeholder.is_empty()
                    && header == Some(format!("Bearer {}", http.placeholder).as_str()))
                    || (!field.is_empty() && entry.get(field).is_some())
            }
        };
        named.then(|| {
            format!(" — no key was given, so the agent sends the one in ${TOKEN_VARIABLE} of its environment")
        })
    }

    pub fn put(&self, env: &Env, url: &str, token: &str) -> Result<String, String> {
        let config = self.config.display();
        if url.is_empty() {
            return Err(format!(
                "no MCP address was given, so {config} was not changed"
            ));
        }
        match self.format {
            Format::Yaml => return super::yaml_server::put(self, env, url, token),
            Format::Toml => return super::toml_server::put(self, env, url, token),
            Format::CordisPatch => return super::cordis_server::put(self, env, url, token),
            Format::Json => {}
        }
        let doc = read_object(&self.config)?;
        let ours = servers_in(&doc, &self.key, &self.config)?
            .get(SERVER)
            .cloned();
        let entry = self.entry(env, url, token, ours.as_ref())?;
        if ours.as_ref() == Some(&entry) {
            return Ok(format!("{config}: already as Council writes it"));
        }
        let mut doc = doc;
        object_at(&mut doc, &self.key).insert(SERVER.to_owned(), entry.clone());
        self.store(&doc, Some(&entry))?;
        let said = format!("{config}: the {SERVER} server written");
        Ok(said + &self.names_the_variable(&entry).unwrap_or_default())
    }

    /// Council's entry in the form the registry gives the agent, keeping the key `ours` holds.
    pub(super) fn entry(
        &self,
        env: &Env,
        url: &str,
        token: &str,
        ours: Option<&Value>,
    ) -> Result<Value, String> {
        match &self.form {
            Form::Http { .. } => self.http_entry(url, token, ours),
            Form::Bridge { .. } => self.bridge_entry(env, url, token, ours),
        }
    }

    fn http_entry(&self, url: &str, token: &str, ours: Option<&Value>) -> Result<Value, String> {
        let Form::Http(http) = &self.form else {
            return Err("a bridge entry is not an http one".to_owned());
        };
        let kept = ours
            .map(|entry| http_token_in(entry, &http.headers_key))
            .unwrap_or_default();
        let token = [token, &kept, &http.placeholder]
            .into_iter()
            .find(|candidate| !candidate.is_empty());
        let mut entry = self.extra.clone();
        entry.insert(http.url_key.clone(), json!(url));
        match token {
            Some(token) => {
                let headers = json!({"Authorization": format!("Bearer {token}")});
                entry.insert(http.headers_key.clone(), headers);
            }
            None if !http.token_env_key.is_empty() => {
                entry.insert(http.token_env_key.clone(), json!(TOKEN_VARIABLE));
            }
            None => return Err(self.no_key()),
        }
        Ok(Value::Object(entry))
    }

    fn no_key(&self) -> String {
        format!(
            "no API key was given, and the agent is not known to read one from your environment \
             — run the installer with {TOKEN_VARIABLE} set; {} was not changed",
            self.config.display()
        )
    }

    fn bridge_entry(
        &self,
        env: &Env,
        url: &str,
        token: &str,
        ours: Option<&Value>,
    ) -> Result<Value, String> {
        let config = self.config.display();
        let program = crate::install::claude_code::program(env);
        if !is_executable(&program) {
            return Err(format!(
                "the hook program, which serves Council's MCP bridge, is not installed at {}, so {config} \
                 was not changed",
                program.display()
            ));
        }
        let token = self.bridge_key(token, ours)?;
        let Form::Bridge { stdio, .. } = &self.form else {
            return Err("an http entry is not a bridge one".to_owned());
        };
        let mut variables = json!({"AI_COUNCIL_MCP_URL": url});
        if let Some(token) = token {
            variables[BRIDGE_TOKEN] = json!(token);
        }
        Ok(stdio.entry(self.extra.clone(), &program, &self.bridge_args(), variables))
    }

    /// The bridge's key: the one given, else the one Council's entry holds in either form, else the
    /// variable the agent expands; none where the agent hands the bridge its environment — or
    /// refused in words.
    fn bridge_key(&self, token: &str, ours: Option<&Value>) -> Result<Option<String>, String> {
        let kept = ours.map(key_in).unwrap_or_default();
        let (placeholder, inherits) = match &self.form {
            Form::Bridge {
                placeholder,
                inherits,
                ..
            } => (placeholder.as_str(), *inherits),
            Form::Http(_) => ("", false),
        };
        let found = [token, &kept, placeholder]
            .into_iter()
            .find(|candidate| !candidate.is_empty())
            .map(str::to_owned);
        if found.is_some() || inherits {
            return Ok(found);
        }
        Err(format!(
            "no API key was given, and {} — run the installer with AI_COUNCIL_API_TOKEN set; \
                 {} was not changed",
            self.no_environment,
            self.config.display()
        ))
    }

    /// The bridge's arguments: the service, and the check of the install for an agent without hooks.
    fn bridge_args(&self) -> Vec<&'static str> {
        let mut args = vec!["mcp-bridge"];
        if self.bridge_updates {
            args.push(crate::bridge::SELF_UPDATE);
        }
        args
    }

    /// Council's entry out of the key; a key Council's entry was the last of goes with it, as an
    /// emptied hooks table does.
    pub fn drop(&self) -> Result<String, String> {
        match self.format {
            Format::Yaml => return super::yaml_server::drop(self),
            Format::Toml => return super::toml_server::drop(self),
            Format::CordisPatch => return super::cordis_server::drop(self),
            Format::Json => {}
        }
        let config = self.config.display();
        if !self.config.is_file() {
            return Ok(format!("{config}: absent"));
        }
        let mut doc = read_object(&self.config)?;
        if !servers_in(&doc, &self.key, &self.config)?.contains_key(SERVER) {
            return Ok(format!("{config}: no {SERVER} server"));
        }
        let servers = object_at(&mut doc, &self.key);
        servers.shift_remove(SERVER);
        if servers.is_empty() {
            if let Some((last, parent)) = self.key.split_last() {
                object_at(&mut doc, parent).shift_remove(last);
            }
        }
        if self.store(&doc, None)? {
            return Ok(format!(
                "{config}: the {SERVER} server taken out, and the file, which held nothing else"
            ));
        }
        Ok(format!("{config}: the {SERVER} server taken out"))
    }

    /// `doc` back into the file: plain JSON whole, JSONC by the one member, read back before it is
    /// written — or the file out, when Council's entry was all it held; whether it went.
    fn store(&self, doc: &Map<String, Value>, entry: Option<&Value>) -> Result<bool, String> {
        let (config, text) = (self.config.display(), read(&self.config)?);
        if text.trim().is_empty() || serde_json::from_str::<Value>(&text).is_ok() {
            let whole = String::from_utf8(pretty(&Value::Object(doc.clone()))).unwrap_or_default();
            return write_or_take_out(&self.config, &whole, true);
        }
        let mut path: Vec<&str> = self.key.iter().map(String::as_str).collect();
        path.push(SERVER);
        let after = match entry {
            Some(entry) => jsonc::set_member(&text, &path, entry),
            None => drop_ours(&text, &path, doc),
        }
        .map_err(|why| format!("{config}: {why}; it was not changed"))?;
        if jsonc::loads(&after).as_ref() != Ok(doc) {
            return Err(format!(
                "{config}: the edit would not read back as Council wrote it; it was not changed"
            ));
        }
        write_or_take_out(&self.config, &after, true)
    }
}

/// Council's entry out of a JSONC `text` — with its key, when `doc`, the result, no longer has it.
fn drop_ours(
    text: &str,
    path: &[&str],
    doc: &Map<String, Value>,
) -> Result<String, jsonc::Unreadable> {
    let key = &path[..path.len() - 1];
    let mut here = Some(doc);
    for part in key {
        here = here
            .and_then(|inner| inner.get(*part))
            .and_then(Value::as_object);
    }
    jsonc::drop_member(text, if here.is_some() { path } else { key })
}

/// The key of the agent's settings the servers live under: one key, or a path of keys.
fn key_of(record: &Value) -> Vec<String> {
    match &record["levels"]["mcp"]["key"] {
        Value::String(key) => vec![key.clone()],
        parts => crate::agents::strings(parts)
            .unwrap_or_default()
            .into_iter()
            .map(str::to_owned)
            .collect(),
    }
}

fn form_of(shape: &Value) -> Form {
    let text = |field: &str| shape[field].as_str().map(str::to_owned);
    match shape["form"].as_str() {
        Some("bridge") => Form::Bridge {
            placeholder: text("placeholder").unwrap_or_default(),
            inherits: shape["inherits_environment"].as_bool().unwrap_or(false),
            stdio: Stdio::of(shape),
        },
        _ => Form::Http(Http {
            placeholder: text("placeholder").unwrap_or_default(),
            url_key: text("url_key").unwrap_or_else(|| "url".to_owned()),
            headers_key: text("headers_key").unwrap_or_else(|| "headers".to_owned()),
            token_env_key: text("token_env_key").unwrap_or_default(),
        }),
    }
}

pub(super) fn read(path: &Path) -> Result<String, String> {
    match fs::read_to_string(path) {
        Ok(text) => Ok(text),
        Err(error) if matches!(error.kind(), ErrorKind::NotFound | ErrorKind::IsADirectory) => {
            Ok(String::new())
        }
        Err(error) => Err(format!("could not read {}: {error}", path.display())),
    }
}

/// The JSON object in `config` (`{}` when there is none), comments and trailing commas allowed;
/// refused when it is anything else.
fn read_object(config: &Path) -> Result<Map<String, Value>, String> {
    let text = read(config)?;
    if text.trim().is_empty() {
        return Ok(Map::new());
    }
    let doc = match serde_json::from_str::<Value>(&text) {
        Ok(Value::Object(doc)) => Some(doc),
        Ok(_) => None,
        Err(_) => jsonc::loads(&text).ok(),
    };
    doc.ok_or_else(|| {
        format!(
            "{} is not a JSON object this installer can edit safely; it was not changed",
            config.display()
        )
    })
}

/// The object at `key` in `doc` (`{}` when it is not there); refused when it is anything else.
fn servers_in(
    doc: &Map<String, Value>,
    key: &[String],
    config: &Path,
) -> Result<Map<String, Value>, String> {
    let mut here = doc.clone();
    for part in key {
        here = match here.get(part) {
            None => Map::new(),
            Some(Value::Object(inner)) => inner.clone(),
            Some(_) => {
                return Err(format!(
                    "{} has \"{}\" that is not an object; it was not changed",
                    config.display(),
                    key.join(".")
                ))
            }
        };
    }
    Ok(here)
}

/// The object at `key`, made on the way; `servers_in` has already refused anything else there.
fn object_at<'a>(doc: &'a mut Map<String, Value>, key: &[String]) -> &'a mut Map<String, Value> {
    key.iter().fold(doc, |here, part| {
        let inner = here.entry(part.clone()).or_insert_with(|| json!({}));
        if !inner.is_object() {
            *inner = json!({});
        }
        inner.as_object_mut().expect("made an object just above")
    })
}

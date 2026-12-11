//! `install <agent> install|describe|uninstall [--mcp-url <url>]`: Council in an agent whose target
//! is made of pieces the registry describes (`agents.json`), with no code of the agent's own here —
//! the MCP entry (`install.mcp`, under `levels.mcp.key` of `levels.mcp.place`, JSON, YAML or TOML by
//! `levels.mcp.format`), the hooks (`install.hooks`, in `levels.hooks.place`: YAML settings, or a JSON
//! hooks file in the agent's layout — the agent's own or one of Council's in its hooks directory —
//! or Council's plugin in its plugins directory), the link to Council's skill in
//! `levels.skill.place`, and Council's block in the rules file `levels.rules.place` — or in a file
//! of its own that file lists (`install.rules.file`), or in a file of its own in the rules
//! directory `levels.rules.place` (`install.rules.own_file`).
//!
//! Each piece is Council's own and is put in and taken out alone: another server, skill or text
//! stays. A piece that is refused is said (`[warn] <agent>: why`), recorded for the installer's
//! report (`AC_LEVEL_OUTCOMES`) and makes the step exit 1; the other pieces run all the same.
//! The key comes from `AI_COUNCIL_API_TOKEN` in the step's environment, never from its arguments.
//!
//! What it does not do: hooks the registry does not describe in `install.hooks` — such an agent is
//! refused here, its target is code of its own. On Windows the skill is a junction (`install/links.rs`),
//! or a marked copy for an agent the registry names as listing no junction (`pieces/skill.rs`),
//! and an agent's hooks are written for the shells the registry names (`command_word.rs`).

mod claude_plugin;
mod command_word;
mod cordis_plugin;
mod cordis_server;
mod emptied;
mod event_files;
mod hooks;
mod json_hook_layouts;
mod json_hooks;
mod plugin;
mod rules;
mod server;
mod server_bridge;
mod server_key;
mod skill;
mod toml_hooks;
mod toml_server;
mod trust;
mod yaml_hooks;
mod yaml_server;

use std::path::PathBuf;

use serde_json::Value;

use crate::agents::{self, strings};
use crate::agents_here::resolve;
use crate::agents_retired;
use crate::env::Env;
use crate::install::outcome;
use crate::places::Places;
pub use command_word::Shell;
use hooks::Hooks;
use rules::Listed;
use server::Server;
use trust::Trust;

/// Council's rules: its block in the agent's rules file, in a file of its own the agent's settings
/// list, or in a file of its own in the directory the agent reads every rules file from.
enum Rules {
    Block(PathBuf),
    Listed(Listed),
    Own(PathBuf),
}

/// One agent of the registry as this step writes it; a place that could not be worked out on this
/// machine is `None` and refuses its piece.
struct Target {
    id: String,
    name: String,
    /// The agent the rules block names: `install.rules.name` where a rules file is shared (Gemini
    /// CLI and Antigravity read one `GEMINI.md`, so both write one block named for both).
    rules_name: String,
    levels: Vec<String>,
    server: Option<Server>,
    /// Council's server trusted where the agent would ask before each call (`install.mcp.trust`).
    trust: Option<Trust>,
    hooks: Option<Hooks>,
    skill: Option<PathBuf>,
    /// The skill is copied rather than linked (Windows, an agent that does not follow a junction).
    skill_copy: bool,
    rules: Option<Rules>,
    /// What the uninstall may take out of the directories its pieces emptied.
    keep: emptied::Keep,
}

enum Step {
    Install(String),
    Describe,
    Uninstall,
}

/// Exit 2 for a call it cannot read or an agent it does not install, before anything is written;
/// 1 when a piece was refused; 0 when every piece is in place.
pub fn run(env: &Env, agent: &str, args: &[String]) -> i32 {
    let step = match parse(args) {
        Ok(step) => step,
        Err(why) => return super::usage_error(&why),
    };
    let target = match Target::of(env, agent, matches!(step, Step::Uninstall)) {
        Ok(target) => target,
        Err(why) => return super::usage_error(&why),
    };
    match step {
        Step::Install(url) => target.install(env, &url),
        Step::Describe => target.describe(env),
        Step::Uninstall => target.uninstall(env),
    }
}

/// What a piece did, then what it tells the person — a note, and what they must do — on one line.
fn said_with(said: String, more: [&str; 2]) -> String {
    let mut line = said;
    for part in more.into_iter().filter(|part| !part.is_empty()) {
        line.push(' ');
        line.push_str(part);
    }
    line
}

fn parse(args: &[String]) -> Result<Step, String> {
    let words: Vec<&str> = args.iter().map(String::as_str).collect();
    match words.as_slice() {
        ["install"] => Ok(Step::Install(String::new())),
        ["install", "--mcp-url", url] => Ok(Step::Install((*url).to_owned())),
        ["describe"] => Ok(Step::Describe),
        ["uninstall"] => Ok(Step::Uninstall),
        _ => Err("an agent's step is install [--mcp-url <url>], describe or uninstall".to_owned()),
    }
}

impl Target {
    /// The agent's record in the registry the program carries, read as pieces — or, to take
    /// Council out (`uninstalling`), the record of an agent Council no longer supports; refused when
    /// the record gives it no target, a target with hooks, or an MCP level with no entry to write.
    fn of(env: &Env, id: &str, uninstalling: bool) -> Result<Self, String> {
        let owned = record_of(id, uninstalling)?;
        let record = &owned;
        let install = &record["install"];
        if install["target"] != id {
            return Err(format!("the registry has no target for {id}"));
        }
        let levels: Vec<String> = strings(&install["levels"])
            .unwrap_or_default()
            .into_iter()
            .map(str::to_owned)
            .collect();
        if levels.iter().any(|level| level == "hooks") && install["hooks"].is_null() {
            return Err(format!(
                "{id} registers hooks the program does not write, so its target is code of its own"
            ));
        }
        if levels.iter().any(|level| level == "mcp") && install["mcp"].is_null() {
            return Err(format!(
                "the registry gives {id} no MCP entry the program writes"
            ));
        }
        Ok(Self::from_record(env, record, levels))
    }

    fn from_record(env: &Env, record: &Value, levels: Vec<String>) -> Self {
        let place = |level: &str| {
            let installed = levels.iter().any(|installed| installed == level);
            let place = &record["levels"][level]["place"];
            installed
                .then(|| resolve(place, env, std::env::consts::OS))
                .flatten()
        };
        let rules = place("rules").and_then(|config| rules_of(env, record, config));
        let mcp = place("mcp").map(|config| mcp_file(env, record, config));
        let name = record["name"].as_str().unwrap_or_default().to_owned();
        Self {
            id: record["id"].as_str().unwrap_or_default().to_owned(),
            rules_name: record["install"]["rules"]["name"]
                .as_str()
                .map_or_else(|| name.clone(), str::to_owned),
            name,
            trust: mcp.as_deref().and_then(|file| Trust::of(env, record, file)),
            server: mcp.map(|file| Server::of(record, file)),
            hooks: place("hooks").map(|config| Hooks::of(env, record, config)),
            skill: place("skill").map(|dir| dir.join(server::SERVER)),
            skill_copy: cfg!(windows) && skill::copies_on_windows(record),
            rules,
            levels,
            keep: emptied::Keep::of(env, record),
        }
    }

    fn install(&self, env: &Env, url: &str) -> i32 {
        let token = env.get("AI_COUNCIL_API_TOKEN").unwrap_or_default();
        let skill = skill_source(env);
        let mut refused = false;
        for level in &self.levels {
            let done = match level.as_str() {
                "mcp" => {
                    refused |= !self.put_mcp(env, url, token);
                    continue;
                }
                "hooks" => self.on_hooks(|hooks| hooks.put(env)),
                "skill" => self.on(&self.skill, "skill", |link| match self.skill_copy {
                    true => skill::put_copy(link, &skill),
                    false => skill::put(link, &skill),
                }),
                "rules" => self.on_rules(|rules| match rules {
                    Rules::Block(file) | Rules::Own(file) => rules::put(file, &self.rules_name),
                    Rules::Listed(_) => Err(rules::NOT_LISTED_ANY_MORE.to_owned()),
                }),
                _ => continue,
            };
            refused |= !self.report(env, level, done);
        }
        i32::from(refused)
    }

    fn uninstall(&self, env: &Env) -> i32 {
        let root = Places::resolve(env).hooks_root;
        let mut refused = false;
        for level in &self.levels {
            let were = emptied::present(self.files_of(level));
            let done = match level.as_str() {
                "mcp" => self.drop_mcp(),
                "hooks" => self.on_hooks(|hooks| hooks.drop(env)),
                "skill" => self.on(&self.skill, "skill", |link| skill::drop(link, &root)),
                "rules" => self.on_rules(|rules| match rules {
                    Rules::Block(file) | Rules::Own(file) => rules::drop(file),
                    Rules::Listed(listed) => listed.drop(),
                }),
                _ => continue,
            };
            emptied::take_out(&were, &self.keep);
            // Taking a piece out records nothing for the report: there is no install to report.
            refused |= !self.say(done);
        }
        i32::from(refused)
    }

    /// The files and links a level of this agent is made of, wherever they could be worked out.
    fn files_of(&self, level: &str) -> Vec<PathBuf> {
        match level {
            "mcp" => {
                let trust = self.trust.iter().filter_map(Trust::place);
                self.server.iter().map(Server::file).chain(trust).collect()
            }
            "hooks" => self.hooks.iter().flat_map(Hooks::files).collect(),
            "skill" => self.skill.iter().cloned().collect(),
            "rules" => match &self.rules {
                Some(Rules::Block(file) | Rules::Own(file)) => vec![file.clone()],
                Some(Rules::Listed(listed)) => vec![listed.file.clone(), listed.config.clone()],
                None => Vec::new(),
            },
            _ => Vec::new(),
        }
    }

    /// What is in place, then — made to catch the eye — what the person must do themselves.
    fn describe(&self, env: &Env) -> i32 {
        let mut lines: Vec<String> = self.hooks.iter().flat_map(Hooks::describe).collect();
        lines.extend(self.server.iter().flat_map(Server::describe));
        lines.extend(self.trust.iter().map(Trust::describe));
        lines.extend(self.skill.iter().map(|link| match self.skill_copy {
            true => format!(
                "      skill     {} (a copy: the agent lists no junction)",
                link.display()
            ),
            false => format!("      skill     {}", link.display()),
        }));
        lines.extend(self.rules.iter().map(|rules| match rules {
            Rules::Block(file) => {
                format!("      rules     {} (the AI Council block)", file.display())
            }
            Rules::Listed(listed) => listed.describe(),
            Rules::Own(file) => format!("      rules     {}", file.display()),
        }));
        for line in lines {
            println!("{line}");
        }
        let hooks = self.hooks.iter().filter_map(Hooks::act);
        for act in hooks.chain(self.server.iter().filter_map(Server::act)) {
            println!("      {}", crate::install::attention::line(env, act));
        }
        0
    }

    /// Council's server, then its trust. A server written and not trusted is in place and works only
    /// in part — the agent asks before each call, and a run with no one to ask refuses it — so the
    /// level is `partly` and the person is told why, never refused.
    fn put_mcp(&self, env: &Env, url: &str, token: &str) -> bool {
        let done = self.on_server(|server| server.put(env, url, token));
        let (Ok(said), Some(trust)) = (&done, &self.trust) else {
            return self.report(env, "mcp", done);
        };
        match trust.put() {
            Ok(trusted) => self.report(env, "mcp", Ok(format!("{said}; {trusted}"))),
            Err(why) => {
                let what = format!(
                    "{} has Council's MCP server, but Council could not trust it: {why} — the agent \
                     asks before each call of a Council tool, and a run with no one to ask refuses it",
                    self.name
                );
                outcome::record_partly(env, &self.id, "mcp", &what);
                println!("[ok] {}: {said}", self.name);
                eprintln!("[warn] {}: {what}", self.name);
                true
            }
        }
    }

    fn drop_mcp(&self) -> Result<String, String> {
        let said = self.on_server(Server::drop)?;
        match &self.trust {
            Some(trust) => trust.drop().map(|taken| format!("{said}; {taken}")),
            None => Ok(said),
        }
    }

    fn on_hooks(
        &self,
        step: impl FnOnce(&Hooks) -> Result<String, String>,
    ) -> Result<String, String> {
        self.hooks
            .as_ref()
            .map_or_else(|| Err(self.unplaced("hook settings")), step)
    }

    fn on_rules(
        &self,
        step: impl FnOnce(&Rules) -> Result<String, String>,
    ) -> Result<String, String> {
        self.rules
            .as_ref()
            .map_or_else(|| Err(self.unplaced("rules file")), step)
    }

    fn on_server(
        &self,
        step: impl FnOnce(&Server) -> Result<String, String>,
    ) -> Result<String, String> {
        match &self.server {
            Some(server) => step(server),
            None => Err(self.unplaced("MCP settings")),
        }
    }

    fn on(
        &self,
        place: &Option<PathBuf>,
        what: &str,
        step: impl FnOnce(&std::path::Path) -> Result<String, String>,
    ) -> Result<String, String> {
        place
            .as_deref()
            .map_or_else(|| Err(self.unplaced(what)), step)
    }

    fn unplaced(&self, what: &str) -> String {
        format!(
            "where {} keeps its {what} could not be worked out on this machine, so nothing was written",
            self.name
        )
    }

    /// The piece's line, and its outcome for the installer's report; whether it was done.
    fn report(&self, env: &Env, level: &str, done: Result<String, String>) -> bool {
        let said = match &done {
            Ok(said) | Err(said) => said.clone(),
        };
        outcome::record(env, &self.id, level, done.is_ok(), &said);
        self.say(done)
    }

    fn say(&self, done: Result<String, String>) -> bool {
        match done {
            Ok(said) => {
                println!("[ok] {}: {said}", self.name);
                true
            }
            Err(why) => {
                eprintln!("[warn] {}: {why}", self.name);
                false
            }
        }
    }
}

/// The agent's record: the registry's, else a retired agent's — only to take Council out of it.
fn record_of(id: &str, uninstalling: bool) -> Result<Value, String> {
    let table = agents::checked().map_err(|found| found.join("; "))?;
    let supported = table["agents"]
        .as_array()
        .and_then(|all| all.iter().find(|agent| agent["id"] == id));
    if let Some(record) = supported {
        return Ok(record.clone());
    }
    let retired = agents_retired::record(id)
        .ok_or_else(|| format!("{id} is not an agent of the registry"))?;
    if uninstalling {
        return Ok(retired);
    }
    Err(format!(
        "AI Council no longer supports {} ({}): it only takes out what an earlier install left there",
        retired["name"].as_str().unwrap_or(id),
        retired["retired"]["why"].as_str().unwrap_or_default()
    ))
}

/// The rules piece for `record`: Council's own file listed in `config` when the registry gives one
/// (`install.rules.file`), its block in `config` otherwise; `None` when the file's place cannot be
/// worked out here.
fn rules_of(env: &Env, record: &Value, config: PathBuf) -> Option<Rules> {
    if let Some(name) = record["install"]["rules"]["own_file"].as_str() {
        return Some(Rules::Own(config.join(name)));
    }
    let file = &record["install"]["rules"]["file"];
    if file.is_null() {
        return Some(Rules::Block(config));
    }
    Some(Rules::Listed(Listed {
        file: resolve(file, env, std::env::consts::OS)?,
        config,
        key: record["levels"]["rules"]["key"]
            .as_str()
            .unwrap_or_default()
            .to_owned(),
    }))
}

/// The settings file Council's server goes in: `config`, or the first file the agent reads instead
/// (`install.mcp.fallback_place`, a place or a list of them in the agent's order) that is there when
/// `config` is not — opencode reads `opencode.json` when it has no `opencode.jsonc`, CodeBuddy the
/// first of `.mcp.json`, `mcp.json` and `~/.codebuddy.json` there is, and only that one.
fn mcp_file(env: &Env, record: &Value, config: PathBuf) -> PathBuf {
    if config.is_file() {
        return config;
    }
    let fallback = &record["install"]["mcp"]["fallback_place"];
    let places = match fallback {
        Value::Array(places) => places.iter().collect(),
        Value::Null => Vec::new(),
        place => vec![place],
    };
    places
        .into_iter()
        .filter_map(|place| resolve(place, env, std::env::consts::OS))
        .find(|instead| instead.is_file())
        .unwrap_or(config)
}

/// Council's skill in the hooks root — in a checkout's install, a link into the checkout.
fn skill_source(env: &Env) -> PathBuf {
    Places::resolve(env)
        .hooks_root
        .join("ai-council-conventions")
        .join("skills")
        .join(server::SERVER)
}

//! The hooks' `config.json` and the environment that overrides it, read as `common.sh` reads them
//! (`hook_load_config`, `hook_get_token`, `hook_config_value`).
//!
//! The file is found beside the program, as a bash hook finds it beside itself: the program
//! lives in `<hooks root>/ai-council-bin/`, the file in `<hooks root>/ai-council-conventions/`.
//!
//! What it does not do: match `exclude_patterns` itself — `crate::exclude` does, with the one
//! engine; here it is only read, env `AI_COUNCIL_EXCLUDE` first, as `hook_load_config` reads it.

use std::fs;
use std::path::{Path, PathBuf};
use std::time::Duration;

use serde_json::Value;

use crate::env::Env;
use crate::json::field;

#[derive(Debug, Clone)]
pub struct Config {
    /// Council's address: `AI_COUNCIL_URL`, else the address the install was made from, else the
    /// file's `api_url`, else the local default.
    pub api_url: String,
    /// The MCP endpoint before `AI_COUNCIL_MCP_URL` (`project::mcp_endpoint`): the install's
    /// override, else `<the install's address>/mcp`, else the file's `mcp_url`, else the default.
    pub mcp_url: String,
    pub timeout: Duration,
    pub connect_timeout: Duration,
    pub retries: u32,
    pub retry_delay: Duration,
    pub token: Option<String>,
    /// The paths that never count as work, an ERE: `AI_COUNCIL_EXCLUDE`, else `exclude_patterns`,
    /// else `DEFAULT_EXCLUDE`.
    pub exclude: String,
    /// The hooks' state root (`places::STATE_ROOT`), where the machine remembers a service away
    /// (`crate::away`).
    pub state_root: PathBuf,
    doc: Value,
}

/// The regex `config.json` ships as `exclude_patterns`, for a hook that finds no config
/// (`tests/unit/test_hooks/test_significant_files_have_one_definition.py` pins the two equal).
pub const DEFAULT_EXCLUDE: &str = r"node_modules|\.git/|__pycache__|\.pyc$|\.lock$|\.min\.|\.map$";

impl Config {
    /// An unreadable or absent file is the packaged defaults, as it is for the bash hooks.
    pub fn load(env: &Env, file: &Path) -> Self {
        let doc = fs::read_to_string(file)
            .ok()
            .and_then(|text| serde_json::from_str(&text).ok())
            .unwrap_or(Value::Null);
        let setting = |name: &str, key: &str, default: &str| -> String {
            let from_file = field(&doc, key);
            let value = env.get(name).unwrap_or(&from_file);
            if value.is_empty() { default } else { value }.to_owned()
        };
        let installed = Installed::beside(file);
        Self {
            api_url: installed.api_url(env, &doc),
            mcp_url: installed.mcp_url(&doc),
            timeout: seconds(&setting("AI_COUNCIL_TIMEOUT", "timeout", "5"), 5),
            connect_timeout: seconds(
                &setting("AI_COUNCIL_CONNECT_TIMEOUT", "connect_timeout", "2"),
                2,
            ),
            retries: setting("AI_COUNCIL_RETRIES", "retries", "5")
                .parse()
                .unwrap_or(5),
            retry_delay: seconds(&setting("AI_COUNCIL_RETRY_DELAY", "retry_delay", "1"), 1),
            token: token(env, &doc, file),
            exclude: setting("AI_COUNCIL_EXCLUDE", "exclude_patterns", DEFAULT_EXCLUDE),
            state_root: crate::places::resolved(env, crate::places::STATE_ROOT),
            doc,
        }
    }

    /// `hook_config_value KEY DEFAULT`: the file's value of KEY, or DEFAULT when it is empty.
    pub fn value(&self, key: &str, default: &str) -> String {
        let value = field(&self.doc, key.trim_start_matches('.'));
        if value.is_empty() {
            default.to_owned()
        } else {
            value
        }
    }
}

impl Config {
    /// `projects.<name>` of the file — the name as one key, whatever dots it holds, as bash reads it
    /// (`hook_json_field … "projects${HOOK_JSON_SEP}<name>"`). `None` when absent or empty.
    pub fn project_override(&self, name: &str) -> Option<String> {
        let value = self.doc.get("projects")?.get(name)?;
        let id = match value {
            Value::String(text) => text.clone(),
            Value::Number(number) => number.to_string(),
            _ => return None,
        };
        (!id.is_empty()).then_some(id)
    }
}

/// The install's state file in the hooks root (`install::tree`), read here for the address the
/// install was made from — what an agent that hands its hooks no environment (Codex, Qwen, Gemini,
/// …) leaves the program with on a machine whose Council is not `localhost` (HK-4.1).
pub const INSTALL_STATE_FILE: &str = ".ai-council-hooks-state.json";

/// `download_base` and `mcp_url_override` of the install's state; empty when there is none (a
/// checkout in link mode records no address, and the file's own values stand).
struct Installed {
    base: String,
    mcp: String,
}

impl Installed {
    fn beside(file: &Path) -> Self {
        let doc = file
            .parent()
            .and_then(Path::parent)
            .and_then(|root| fs::read_to_string(root.join(INSTALL_STATE_FILE)).ok())
            .and_then(|text| serde_json::from_str::<Value>(&text).ok())
            .unwrap_or(Value::Null);
        Self {
            base: field(&doc, "download_base")
                .trim_end_matches('/')
                .to_owned(),
            mcp: field(&doc, "mcp_url_override"),
        }
    }

    fn api_url(&self, env: &Env, doc: &Value) -> String {
        let handed = env.get("AI_COUNCIL_URL").unwrap_or("").to_owned();
        first_of(
            [handed, self.base.clone(), field(doc, "api_url")],
            "http://localhost:8000",
        )
    }

    fn mcp_url(&self, doc: &Value) -> String {
        let installed = if self.base.is_empty() {
            String::new()
        } else {
            format!("{}/mcp", self.base)
        };
        first_of(
            [self.mcp.clone(), installed, field(doc, "mcp_url")],
            "http://localhost:8090/mcp",
        )
    }
}

/// The first of `values` that is not empty, else `default`.
fn first_of<const N: usize>(values: [String; N], default: &str) -> String {
    values
        .into_iter()
        .find(|value| !value.is_empty())
        .unwrap_or_else(|| default.to_owned())
}

/// The key file the installer writes beside the packages, in the hooks root (`install-hooks.sh`,
/// `keep_api_key`), for an agent that hands its hooks no environment of its own.
pub const API_KEY_FILE: &str = ".ai-council-api-key";

/// A token the hook was handed (`AI_COUNCIL_TOKEN`: every bash hook reads `hook_get_token` only
/// when it is empty), then the environment's API token, then the key file in the hooks root, then
/// the file's `api_token` (`hook_get_token`). The bash hooks never read the key file: they run in
/// Claude Code, which hands them the variable.
fn token(env: &Env, doc: &Value, file: &Path) -> Option<String> {
    let handed = env
        .get("AI_COUNCIL_TOKEN")
        .or_else(|| env.get("AI_COUNCIL_API_TOKEN"))
        .map(str::to_owned);
    let kept = || {
        let root = file.parent()?.parent()?;
        let key = fs::read_to_string(root.join(API_KEY_FILE)).ok()?;
        Some(key.trim().to_owned()).filter(|key| !key.is_empty())
    };
    handed
        .or_else(kept)
        .or_else(|| Some(field(doc, "api_token")).filter(|key| !key.is_empty()))
}

fn seconds(text: &str, default: u64) -> Duration {
    Duration::from_secs(text.parse().unwrap_or(default))
}

/// `<the program's directory>/../ai-council-conventions/config.json`.
pub fn file_beside(program: &Path) -> PathBuf {
    let bin_dir = program.parent().unwrap_or(Path::new("."));
    let hooks_root = bin_dir.parent().unwrap_or(Path::new("."));
    hooks_root
        .join("ai-council-conventions")
        .join("config.json")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_environment_wins_over_the_file_and_the_file_over_the_default() {
        let tmp = tempfile::tempdir().unwrap();
        let file = tmp.path().join("config.json");
        fs::write(
            &file,
            r#"{"api_url": "http://file:1", "timeout": 9, "api_token": "from-file"}"#,
        )
        .unwrap();
        let env = Env::from_pairs([("AI_COUNCIL_URL", "http://env:2")]);
        let config = Config::load(&env, &file);
        assert_eq!(config.api_url, "http://env:2");
        assert_eq!(config.timeout, Duration::from_secs(9));
        assert_eq!(config.connect_timeout, Duration::from_secs(2));
        assert_eq!(config.token.as_deref(), Some("from-file"));
    }

    #[test]
    fn a_token_the_hook_was_handed_wins_over_the_api_token_and_the_file() {
        let tmp = tempfile::tempdir().unwrap();
        let file = tmp.path().join("config.json");
        fs::write(&file, r#"{"api_token": "from-file"}"#).unwrap();
        let both = Env::from_pairs([
            ("AI_COUNCIL_TOKEN", "handed"),
            ("AI_COUNCIL_API_TOKEN", "api"),
        ]);
        assert_eq!(Config::load(&both, &file).token.as_deref(), Some("handed"));
        let api = Env::from_pairs([("AI_COUNCIL_TOKEN", ""), ("AI_COUNCIL_API_TOKEN", "api")]);
        assert_eq!(Config::load(&api, &file).token.as_deref(), Some("api"));
    }

    #[test]
    fn the_key_beside_the_packages_is_read_when_the_agent_hands_no_variable() {
        let root = tempfile::tempdir().unwrap();
        let file = root
            .path()
            .join("ai-council-conventions")
            .join("config.json");
        fs::create_dir_all(file.parent().unwrap()).unwrap();
        fs::write(&file, r#"{"api_token": ""}"#).unwrap();
        assert_eq!(Config::load(&Env::default(), &file).token, None);
        fs::write(root.path().join(API_KEY_FILE), "aic_from_the_file\n").unwrap();
        let config = Config::load(&Env::default(), &file);
        assert_eq!(config.token.as_deref(), Some("aic_from_the_file"));
        let handed = Env::from_pairs([("AI_COUNCIL_API_TOKEN", "aic_handed")]);
        assert_eq!(
            Config::load(&handed, &file).token.as_deref(),
            Some("aic_handed"),
            "a variable wins"
        );
    }

    /// A hooks root with the packaged `config.json` and, when `state` is given, the install's state.
    fn hooks_root(state: Option<&str>) -> (tempfile::TempDir, PathBuf) {
        let root = tempfile::tempdir().unwrap();
        let file = root
            .path()
            .join("ai-council-conventions")
            .join("config.json");
        fs::create_dir_all(file.parent().unwrap()).unwrap();
        let packaged =
            r#"{"api_url": "http://localhost:8000", "mcp_url": "http://localhost:8090/mcp"}"#;
        fs::write(&file, packaged).unwrap();
        if let Some(state) = state {
            fs::write(root.path().join(INSTALL_STATE_FILE), state).unwrap();
        }
        (root, file)
    }

    /// Codex, Qwen, Gemini and the other agents hand a hook no environment of their own, so on a
    /// machine installed from a Council that is not this machine the packaged `localhost` reached
    /// nothing (measured on Windows, HK-4.1): the address the install was made from is read instead.
    #[test]
    fn the_address_the_install_was_made_from_is_read_when_the_agent_hands_no_variable() {
        let (_none_root, none) = hooks_root(None);
        let none = Config::load(&Env::default(), &none);
        assert_eq!(none.api_url, "http://localhost:8000");
        assert_eq!(none.mcp_url, "http://localhost:8090/mcp");
        let state = r#"{"download_base": "http://council.lan", "mcp_url_override": ""}"#;
        let (_root, file) = hooks_root(Some(state));
        let installed = Config::load(&Env::default(), &file);
        assert_eq!(installed.api_url, "http://council.lan");
        assert_eq!(installed.mcp_url, "http://council.lan/mcp");
        let handed = Env::from_pairs([("AI_COUNCIL_URL", "http://env:2")]);
        assert_eq!(
            Config::load(&handed, &file).api_url,
            "http://env:2",
            "a variable wins"
        );
    }

    #[test]
    fn the_install_s_own_mcp_address_wins_over_the_one_made_from_its_base() {
        let state = r#"{"download_base": "http://council.lan/", "mcp_url_override": "http://mcp.lan:8090/mcp"}"#;
        let (_root, file) = hooks_root(Some(state));
        let config = Config::load(&Env::default(), &file);
        assert_eq!(config.api_url, "http://council.lan");
        assert_eq!(config.mcp_url, "http://mcp.lan:8090/mcp");
    }

    #[test]
    fn no_file_is_the_packaged_defaults() {
        let config = Config::load(&Env::default(), Path::new("/nonexistent/config.json"));
        assert_eq!(config.api_url, "http://localhost:8000");
        assert_eq!(config.retries, 5);
        assert_eq!(config.token, None);
        assert_eq!(config.value(".kb_gate_enabled", "true"), "true");
    }

    #[test]
    fn the_file_is_looked_for_beside_the_program() {
        let found = file_beside(Path::new("/h/hooks/ai-council-bin/council-hooks"));
        assert_eq!(
            found,
            Path::new("/h/hooks/ai-council-conventions/config.json")
        );
    }
}

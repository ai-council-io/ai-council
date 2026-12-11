//! The bridge's entry in the agent's own stdio form (`install.mcp.stdio`): the field its command goes
//! in (`command_key`, `command` unless named — Goose's `cmd`), the field its variables go in
//! (`env_key`, `env` unless named — opencode's and Kilo's `environment`, Goose's `envs`), and whether
//! the agent takes the whole command line as one array in that field (`argv` — opencode, Kilo) or the
//! program alone with its arguments in `args`.

use std::path::Path;

use serde_json::{json, Map, Value};

pub(super) struct Stdio {
    command_key: String,
    env_key: String,
    argv: bool,
}

impl Stdio {
    pub(super) fn of(shape: &Value) -> Self {
        let stdio = &shape["stdio"];
        let text = |field: &str, default: &str| {
            stdio[field]
                .as_str()
                .map_or_else(|| default.to_owned(), str::to_owned)
        };
        Self {
            command_key: text("command_key", "command"),
            env_key: text("env_key", "env"),
            argv: stdio["argv"].as_bool().unwrap_or(false),
        }
    }

    /// The field of the entry the bridge's variables are in.
    pub(super) fn env_key(&self) -> &str {
        &self.env_key
    }

    /// `entry` (the registry's `extra`) with the program, its arguments and its variables put in.
    pub(super) fn entry(
        &self,
        mut entry: Map<String, Value>,
        program: &Path,
        args: &[&str],
        variables: Value,
    ) -> Value {
        let program = json!(program.display().to_string());
        if self.argv {
            let mut line = vec![program];
            line.extend(args.iter().map(|arg| json!(arg)));
            entry.insert(self.command_key.clone(), Value::Array(line));
        } else {
            entry.insert(self.command_key.clone(), program);
            entry.insert("args".to_owned(), json!(args));
        }
        entry.insert(self.env_key.clone(), variables);
        Value::Object(entry)
    }
}

#[cfg(unix)]
pub(super) fn is_executable(path: &Path) -> bool {
    use std::os::unix::fs::PermissionsExt;
    path.metadata()
        .is_ok_and(|meta| meta.is_file() && meta.permissions().mode() & 0o111 != 0)
}

#[cfg(not(unix))]
pub(super) fn is_executable(path: &Path) -> bool {
    path.is_file()
}

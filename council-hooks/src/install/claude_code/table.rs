//! How Claude Code registers Council's hooks: `council-hooks/hook-registrations.json`, built into
//! the program. One row per hook per event, in the order the settings file gets them. The tests and
//! instruments in the tree read the same file (`tests/hook_table.py`), so the table has one copy;
//! why each row is as it is lives in the knowledge base (`knowledge/note/2d67ee6aed6e44c3a69333a4ae11d09e`).

use std::path::Path;

use serde_json::{json, Value};

const TABLE: &str = include_str!("../../../hook-registrations.json");

pub struct Row {
    pub event: String,
    pub matcher: String,
    pub hook: String,
    timeout: u64,
    detached: bool,
}

impl Row {
    /// The registration as Claude Code's settings carry it: the program run with no shell between
    /// (`command` + `args`, HK-D7), naming its agent, since the program refuses a hook that does not.
    pub fn registration(&self, program: &Path, agent: &str) -> Value {
        let mut hook = json!({
            "type": "command",
            "command": program.to_string_lossy(),
            "args": ["--agent", agent, self.hook],
            "timeout": self.timeout,
        });
        if self.detached {
            hook["async"] = Value::Bool(true);
        }
        hook
    }

    /// The hook as people read it in the installer's words: `council-hooks kb-gate`.
    pub fn name(&self) -> String {
        format!("council-hooks {}", self.hook)
    }
}

/// The rows for `agent`; a table without them is a broken build, which the crate's tests catch.
pub fn rows(agent: &str) -> Vec<Row> {
    let table: Value = serde_json::from_str(TABLE).unwrap_or_default();
    let text = |row: &Value, key: &str| row[key].as_str().unwrap_or_default().to_owned();
    table[agent]
        .as_array()
        .map(|rows| {
            rows.iter()
                .map(|row| Row {
                    event: text(row, "event"),
                    matcher: text(row, "matcher"),
                    hook: text(row, "hook"),
                    timeout: row["timeout"].as_u64().unwrap_or_default(),
                    detached: row["async"].as_bool().unwrap_or(false),
                })
                .collect()
        })
        .unwrap_or_default()
}

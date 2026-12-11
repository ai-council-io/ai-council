//! Agents Council no longer supports (`retired-agents.json`, HK-D19). Each record is the agent's
//! record as the registry (`agents.json`) last held it, plus `retired`: when, by which owner
//! decision, and why in the person's words. The program only takes out what an earlier install left
//! for such an agent — `council-hooks install <id> uninstall` reads the record for its places — and
//! never installs into it; `council-hooks agents` does not list it.
//!
//! What it does not do: find these agents on a machine. A machine is cleared because its last
//! install's report names the agent (`install/run/since.rs`), or by `install --uninstall`.

use serde_json::Value;

use crate::agents::{self, is_text};

pub const TABLE: &str = include_str!("../retired-agents.json");

/// Every way the table falls short: a record the registry would refuse, a `retired` without its
/// date, decision or words, or an agent the registry still supports.
pub fn problems(text: &str) -> Vec<String> {
    let mut found = agents::problems(text);
    let table: Value = serde_json::from_str(text).unwrap_or_default();
    let live: Value = serde_json::from_str(agents::TABLE).unwrap_or_default();
    for agent in table["agents"].as_array().into_iter().flatten() {
        let id = agent["id"].as_str().unwrap_or("<no id>");
        let retired = &agent["retired"];
        if !["on", "decision", "why"]
            .iter()
            .all(|field| is_text(&retired[*field]))
        {
            found.push(format!(
                "{id}: retired names when (on), the owner's decision and why, each text"
            ));
        }
        let supported = live["agents"].as_array().into_iter().flatten();
        if supported.clone().any(|known| known["id"] == agent["id"]) {
            found.push(format!(
                "{id}: still in agents.json — an agent is supported or retired, not both"
            ));
        }
    }
    found
}

/// The record of a retired agent; `None` when the table does not hold it or is not whole.
pub fn record(id: &str) -> Option<Value> {
    if !problems(TABLE).is_empty() {
        return None;
    }
    let table: Value = serde_json::from_str(TABLE).ok()?;
    let all = table["agents"].as_array()?;
    all.iter().find(|agent| agent["id"] == id).cloned()
}

/// `(id, name, why)` of every retired agent, in the table's order; none when it is not whole.
pub fn every() -> Vec<(String, String, String)> {
    if !problems(TABLE).is_empty() {
        return Vec::new();
    }
    let table: Value = serde_json::from_str(TABLE).unwrap_or_default();
    let rows = table["agents"].as_array().cloned().unwrap_or_default();
    rows.iter()
        .map(|agent| {
            let text = |value: &Value| value.as_str().unwrap_or_default().to_owned();
            (
                text(&agent["id"]),
                text(&agent["name"]),
                text(&agent["retired"]["why"]),
            )
        })
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    fn table_after(change: impl FnOnce(&mut Value)) -> Vec<String> {
        let mut table: Value = serde_json::from_str(TABLE).unwrap();
        change(&mut table);
        problems(&table.to_string())
    }

    #[test]
    fn the_table_the_program_carries_is_whole() {
        assert_eq!(problems(TABLE), Vec::<String>::new());
        let ids: Vec<String> = every().into_iter().map(|(id, _, _)| id).collect();
        assert_eq!(ids, ["roo-code", "aider", "kimi"]);
    }

    #[test]
    fn a_record_without_its_reason_is_refused() {
        let found = table_after(|t| t["agents"][0]["retired"]["why"] = Value::Null);
        assert_eq!(
            found,
            ["roo-code: retired names when (on), the owner's decision and why, each text"]
        );
    }

    #[test]
    fn an_agent_still_supported_is_not_retired() {
        let live: Value = serde_json::from_str(agents::TABLE).unwrap();
        let found = table_after(|t| t["agents"][1]["id"] = live["agents"][0]["id"].clone());
        assert!(
            found
                .iter()
                .any(|problem| problem.contains("still in agents.json")),
            "{found:?}"
        );
    }
}

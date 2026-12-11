//! Where Council's hook rows sit in the member of an agent's JSON file that holds its hooks, by
//! `install.hooks.layout` of the agent's record:
//! - `groups` (no layout given) — Claude Code's form, `{<event>: [{"matcher"?, "hooks": [{"type":
//!   "command", "command", "timeout"}]}]}`, each row its own group (Codex, Grok Build, Qwen Code,
//!   Gemini CLI);
//! - `handlers` — `{<event>: [{"command", "timeout"}]}` (Cursor);
//! - `entry` — a member that is Council's alone, so it is built whole: a row with a matcher becomes
//!   a group `{"matcher", "hooks": [handler]}`, a row without one a handler `{"type": "command",
//!   "command", "timeout"}` straight in the event's list (Antigravity's `hooks.json` entry).
//! - `flat` — `{<event>: [{"matcher"?, "command", "timeout"}]}`, the matcher on the handler itself
//!   (Crush's `crush.json`, HK-7.17);
//! - `top` — Claude Code's groups as `groups` has them, but at the top of the file, no member around
//!   them (Factory Droid's `hooks.json`, HK-7.35);
//! - `list` — one list of hooks, each naming its event: `{"name", "trigger", "matcher"?, "action":
//!   {"type": "command", "command"}, "timeout"}` (Kiro's v1 hook document, HK-7.35).
//!
//! In the layouts the person shares, a hook whose command's first word starts with `marker`
//! (`<hooks root>/ai-council-`) is Council's: all of them go first, then the rows are appended in
//! their order, so a moved tree or a renamed hook leaves no stale one; an event or a group left empty
//! by that goes too. The person's hooks stay where they stand.

use serde_json::{json, Map, Value};

use super::command_word::{first_word, names_program};

pub struct Row {
    pub event: String,
    pub matcher: Option<String>,
    pub hook: String,
    pub timeout: u64,
}

#[derive(Clone, Copy, PartialEq, Eq)]
pub enum Layout {
    Groups,
    Handlers,
    Entry,
    Flat,
    Top,
    List,
}

impl Layout {
    /// An event's list holds handlers themselves, not groups of them.
    pub fn lists_handlers(self) -> bool {
        matches!(self, Self::Handlers | Self::Flat)
    }

    pub fn of(name: &Value) -> Self {
        match name.as_str() {
            Some("handlers") => Self::Handlers,
            Some("entry") => Self::Entry,
            Some("flat") => Self::Flat,
            Some("top") => Self::Top,
            Some("list") => Self::List,
            _ => Self::Groups,
        }
    }
}

/// One edit of one file's hooks: its layout, the start of Council's commands (`<hooks
/// root>/ai-council-`), and the file's name for what is said.
pub struct Edit<'a> {
    pub layout: Layout,
    pub marker: &'a str,
    pub file: &'a str,
}

/// `table` with Council's earlier hooks out and `rows` in, each running `command(<hook>)`.
pub fn put(
    edit: &Edit,
    table: &mut Map<String, Value>,
    rows: &[Row],
    command: &dyn Fn(&str) -> String,
) -> Result<(), String> {
    let (layout, file) = (edit.layout, edit.file);
    if layout == Layout::Entry {
        table.clear();
    } else {
        without_ours(edit, table)?;
    }
    for row in rows {
        let item = item(layout, row, &command(&row.hook));
        let items = table.entry(row.event.clone()).or_insert_with(|| json!([]));
        let Some(items) = items.as_array_mut() else {
            return Err(format!(
                "{file} has a {} entry that is not a list of hook groups; it was not changed",
                row.event
            ));
        };
        items.push(item);
    }
    Ok(())
}

/// What one row is in the layout's list of an event.
fn item(layout: Layout, row: &Row, command: &str) -> Value {
    let handler = |typed: bool| {
        let mut handler = Map::new();
        if typed {
            handler.insert("type".to_owned(), json!("command"));
        }
        handler.insert("command".to_owned(), json!(command));
        handler.insert("timeout".to_owned(), json!(row.timeout));
        Value::Object(handler)
    };
    match (layout, &row.matcher) {
        (Layout::Handlers, _) => handler(false),
        (Layout::Flat, matcher) => flat(matcher.as_deref(), handler(false)),
        (Layout::Entry, None) => handler(true),
        (_, matcher) => group(matcher.as_deref(), handler(true)),
    }
}

/// A handler with its own matcher first, as Crush lists it.
fn flat(matcher: Option<&str>, handler: Value) -> Value {
    let Some(matcher) = matcher else {
        return handler;
    };
    let mut item = Map::new();
    item.insert("matcher".to_owned(), json!(matcher));
    if let Value::Object(fields) = handler {
        item.extend(fields);
    }
    Value::Object(item)
}

fn group(matcher: Option<&str>, handler: Value) -> Value {
    let mut group = Map::new();
    if let Some(matcher) = matcher {
        group.insert("matcher".to_owned(), json!(matcher));
    }
    group.insert("hooks".to_owned(), json!([handler]));
    Value::Object(group)
}

/// `items` — a `list` layout's hooks — with Council's earlier hooks out and `rows` in, each running
/// `command(<hook>)`; the person's hooks stay where they stand.
pub fn put_listed(
    marker: &str,
    items: &mut Vec<Value>,
    rows: &[Row],
    command: &dyn Fn(&str) -> String,
) {
    without_ours_listed(marker, items);
    items.extend(rows.iter().map(|row| {
        let mut item = Map::new();
        item.insert(
            "name".to_owned(),
            json!(format!("ai-council {} on {}", row.hook, row.event)),
        );
        item.insert("trigger".to_owned(), json!(row.event));
        if let Some(matcher) = &row.matcher {
            item.insert("matcher".to_owned(), json!(matcher));
        }
        let action = json!({"type": "command", "command": command(&row.hook)});
        item.insert("action".to_owned(), action);
        item.insert("timeout".to_owned(), json!(row.timeout));
        Value::Object(item)
    }));
}

/// Council's hooks out of a `list` layout's hooks; whether anything was taken.
pub fn without_ours_listed(marker: &str, items: &mut Vec<Value>) -> bool {
    retain(items, |item| !is_ours(&item["action"], marker))
}

/// Council's hooks out of a table the person shares; whether anything was taken. An event left
/// empty by that goes too. A `handlers` or `flat` event that is not a list is refused: the file is
/// not one the agent reads; in `groups` such an event is the agent's business and stays.
pub fn without_ours(edit: &Edit, table: &mut Map<String, Value>) -> Result<bool, String> {
    let (layout, marker, file) = (edit.layout, edit.marker, edit.file);
    let mut taken = false;
    let events: Vec<String> = table.keys().cloned().collect();
    for event in events {
        let Some(items) = table.get_mut(&event).and_then(Value::as_array_mut) else {
            if layout.lists_handlers() {
                return Err(format!(
                    "{file} has {event} hooks that are not a list; it was not changed"
                ));
            }
            continue;
        };
        let here = if layout.lists_handlers() {
            retain(items, |item| !is_ours(item, marker))
        } else {
            without_ours_in_groups(items, marker)
        };
        taken |= here;
        // Deliberate, as the Python targets had it: in `groups` an empty event goes once anything was
        // taken anywhere, in `handlers` only when Council's leaving emptied it.
        let emptied = if layout.lists_handlers() { here } else { taken };
        if emptied && items.is_empty() {
            table.shift_remove(&event);
        }
    }
    Ok(taken)
}

fn without_ours_in_groups(groups: &mut Vec<Value>, marker: &str) -> bool {
    let mut taken = false;
    groups.retain_mut(|group| {
        let Some(hooks) = group.get_mut("hooks").and_then(Value::as_array_mut) else {
            return true;
        };
        if !retain(hooks, |hook| !is_ours(hook, marker)) {
            return true;
        }
        taken = true;
        !hooks.is_empty()
    });
    taken
}

/// `items` keeping what `keep` says; whether anything went.
fn retain(items: &mut Vec<Value>, keep: impl Fn(&Value) -> bool) -> bool {
    let before = items.len();
    items.retain(keep);
    items.len() != before
}

fn is_ours(hook: &Value, marker: &str) -> bool {
    let first = hook["command"].as_str().and_then(first_word);
    first.is_some_and(|first| names_program(&first, marker))
}

#[cfg(test)]
mod tests {
    use super::is_ours;
    use serde_json::json;

    #[test]
    fn a_windows_command_is_known_as_council_s_in_every_form_written() {
        let marker = r"C:\Users\Anna Lee\.claude\hooks\ai-council-bin\council-hooks";
        for command in [
            r#""C:\Users\Anna Lee\.claude\hooks\ai-council-bin\council-hooks.exe" --agent codex x"#,
            r"& 'C:\Users\Anna Lee\.claude\hooks\ai-council-bin\council-hooks.exe' --agent cursor x",
        ] {
            assert!(is_ours(&json!({"command": command}), marker), "{command}");
        }
        let bare = r"C:\Users\anna\.claude\hooks\ai-council-bin\council-hooks.exe --agent codex x";
        let plain = r"C:\Users\anna\.claude\hooks\ai-council-bin\council-hooks";
        assert!(is_ours(&json!({"command": bare}), plain));
        let slashed =
            "C:/Users/anna/.claude/hooks/ai-council-bin/council-hooks.exe --agent grok-build x";
        assert!(is_ours(&json!({"command": slashed}), plain));
        assert!(!is_ours(&json!({"command": "notify-send done"}), plain));
    }
}

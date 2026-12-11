//! Council's registrations in a Claude Code `hooks` object, reconciled with what is there.
//!
//! - **Identity is (event, hook)**, not (event, matcher, hook): keyed on the matcher, a matcher that
//!   changed left the old registration beside the new one, and the hook ran twice on every tool the
//!   two share. Every registration of the hook under its event is taken out and one current one
//!   written, which also repairs an install that already carries duplicates.
//! - **One group per matcher**: two groups with the same matcher stopped a hook on PreToolUse.
//! - **What goes** (`prune`): a registration in Council's tree whose file is gone, a script of ours
//!   the table no longer writes, a hook the program no longer carries, and a hook under an event
//!   the table no longer gives it. A registration outside Council's tree is never touched.
//!
//! The incidents behind each rule: knowledge base, `knowledge/note/2d67ee6aed6e44c3a69333a4ae11d09e`.

use std::collections::BTreeSet;
use std::path::Path;

use serde_json::{json, Map, Value};

use super::table::Row;
use super::AGENT;

#[derive(Default)]
pub struct Counts {
    pub added: usize,
    pub upgraded: usize,
    pub skipped: usize,
}

/// What a registration runs, in either form: `command` + `args`, or a shell line from before HK-D7.
/// `words` leave out the program's `--agent <id>`: a registration naming no agent, or another, is
/// the same hook.
struct Runs {
    file: String,
    words: Vec<String>,
}

fn runs(hook: &Value) -> Runs {
    let command = hook["command"].as_str().unwrap_or_default();
    let (file, mut words) = match hook["args"].as_array() {
        Some(args) => (command.to_owned(), args.iter().map(word).collect()),
        None => {
            let mut parts = command.split_whitespace().map(str::to_owned);
            (parts.next().unwrap_or_default(), parts.collect::<Vec<_>>())
        }
    };
    if words.len() >= 2 && words[0] == "--agent" {
        words.drain(..2);
    }
    Runs { file, words }
}

fn word(value: &Value) -> String {
    value
        .as_str()
        .map_or_else(|| value.to_string(), str::to_owned)
}

impl Runs {
    fn base_name(&self) -> &str {
        self.file.rsplit(['/', '\\']).next().unwrap_or_default()
    }

    fn is_program(&self) -> bool {
        let name = self.base_name();
        name.strip_suffix(".exe").unwrap_or(name) == "council-hooks"
    }

    /// As the installer's lines name it: `gone.sh`, `council-hooks kb-gate`.
    fn name(&self) -> String {
        [self.base_name().to_owned()]
            .into_iter()
            .chain(self.words.iter().cloned())
            .collect::<Vec<_>>()
            .join(" ")
    }
}

fn groups_of<'a>(
    hooks: &'a mut Map<String, Value>,
    event: &str,
) -> Result<&'a mut Vec<Value>, String> {
    hooks
        .entry(event)
        .or_insert_with(|| json!([]))
        .as_array_mut()
        .ok_or_else(|| format!("settings.json: hooks.{event} is not a list of groups"))
}

fn matcher_of(group: &Value) -> &str {
    group["matcher"].as_str().unwrap_or_default()
}

/// Every row of the table into `hooks`, each in the one group of its matcher.
pub fn place(
    hooks: &mut Map<String, Value>,
    rows: &[Row],
    program: &Path,
) -> Result<Counts, String> {
    let mut counts = Counts::default();
    for row in rows {
        let groups = groups_of(hooks, &row.event)?;
        let previous = take_previous(groups, &row.hook, &row.event)?;
        let registration = row.registration(program, AGENT);
        join_group(groups, &row.matcher, registration.clone());
        if previous.is_empty() {
            counts.added += 1;
        } else if previous.len() == 1
            && previous[0].0 == row.matcher
            && previous[0].1 == registration
        {
            counts.skipped += 1;
        } else {
            if previous.len() > 1 {
                println!(
                    "[fix] {}: {} registrations on {} collapsed into one ({})",
                    row.name(),
                    previous.len(),
                    row.event,
                    row.matcher
                );
            }
            counts.upgraded += 1;
        }
    }
    Ok(counts)
}

/// Takes every registration of `hook` out of `groups`, with the matcher it sat under. An emptied
/// group stays where it is: the row rejoins it by matcher, which keeps its place in the file; empty
/// groups are swept once every row is placed.
fn take_previous(
    groups: &mut [Value],
    hook: &str,
    event: &str,
) -> Result<Vec<(String, Value)>, String> {
    let mut previous = Vec::new();
    for group in groups.iter_mut() {
        let matcher = matcher_of(group).to_owned();
        let not_a_group = || {
            format!("settings.json: a group of hooks.{event} is not an object with a hooks list")
        };
        let entry = group.as_object_mut().ok_or_else(not_a_group)?;
        let list = entry.entry("hooks").or_insert_with(|| json!([]));
        let list = list.as_array_mut().ok_or_else(not_a_group)?;
        let (theirs, kept): (Vec<Value>, Vec<Value>) = list.drain(..).partition(|h| {
            let runs = runs(h);
            runs.is_program() && runs.words == [hook]
        });
        *list = kept;
        previous.extend(theirs.into_iter().map(|h| (matcher.clone(), h)));
    }
    Ok(previous)
}

fn join_group(groups: &mut Vec<Value>, matcher: &str, registration: Value) {
    let owner = groups.iter_mut().find(|group| matcher_of(group) == matcher);
    match owner.and_then(|group| group["hooks"].as_array_mut()) {
        Some(list) => list.push(registration),
        None => groups.push(json!({"matcher": matcher, "hooks": [registration]})),
    }
}

enum Why {
    Missing,
    NotWritten,
    Retired,
    MovedTo(String),
}

/// Takes out of `hooks` what `prune` says goes, and tells each in the installer's words.
pub fn prune(hooks: &mut Map<String, Value>, root: &Path, program: &Path, rows: &[Row]) {
    let mut pruned = Vec::new();
    for (event, groups) in hooks.iter_mut() {
        for group in groups.as_array_mut().into_iter().flatten() {
            let Some(list) = group.get_mut("hooks").and_then(Value::as_array_mut) else {
                continue;
            };
            list.retain(|hook| {
                let runs = runs(hook);
                let why = verdict(event, &runs, root, program, rows);
                why.map(|why| pruned.push((event.clone(), runs.name(), why)))
                    .is_none()
            });
        }
    }
    for (event, name, why) in pruned {
        say_pruned(&event, &name, &why);
    }
}

/// Whether `file` lies in one of Council's directories of the hooks root (`ai-council-*`).
fn in_councils_tree(file: &Path, root: &Path) -> bool {
    let first = file
        .strip_prefix(root)
        .ok()
        .and_then(|rest| rest.components().next());
    first.is_some_and(|part| {
        part.as_os_str()
            .to_string_lossy()
            .starts_with("ai-council-")
    })
}

fn verdict(event: &str, runs: &Runs, root: &Path, program: &Path, rows: &[Row]) -> Option<Why> {
    let file = Path::new(&runs.file);
    let ours = in_councils_tree(file, root);
    let is_program = file == program;
    if ours && !file.exists() {
        return Some(Why::Missing);
    }
    if ours && !is_program {
        return Some(Why::NotWritten);
    }
    if !is_program {
        return None;
    }
    let events: BTreeSet<&str> = rows
        .iter()
        .filter(|row| runs.words == [row.hook.as_str()])
        .map(|row| row.event.as_str())
        .collect();
    if events.is_empty() {
        return Some(Why::Retired);
    }
    (!events.contains(event))
        .then(|| Why::MovedTo(events.into_iter().collect::<Vec<_>>().join(", ")))
}

fn say_pruned(event: &str, name: &str, why: &Why) {
    let because = match why {
        Why::Missing => "no such file (a registration pointing at a missing file errors on every matching tool call)".to_owned(),
        Why::NotWritten => "this installer no longer registers it (its hook runs on the program now)".to_owned(),
        Why::Retired => "the hook program no longer has it (left here, it would answer 'unknown subcommand' on every call)".to_owned(),
        Why::MovedTo(events) => format!("it is registered on {events} now (left here, it would run on both)"),
    };
    println!("[fix] {event}: removed {name} — {because}");
}

/// Groups nothing is registered in any more go, in one pass after every row is placed. The event
/// itself stays, as an empty list, as the bash installer left it.
pub fn sweep(hooks: &mut Map<String, Value>) {
    for groups in hooks.values_mut() {
        if let Some(groups) = groups.as_array_mut() {
            groups.retain(|group| {
                group["hooks"]
                    .as_array()
                    .is_some_and(|list| !list.is_empty())
            });
        }
    }
}

/// Groups of another installer sharing a matcher: named, never touched. Whether a later group fires
/// depends on the event (measured: yes on UserPromptSubmit, no on PreToolUse), so the words say what
/// to do rather than what will happen.
pub fn warn_shared_matchers(hooks: &Map<String, Value>) {
    for (event, groups) in hooks {
        let mut by_matcher: Vec<(&str, Vec<&Value>)> = Vec::new();
        for group in groups.as_array().into_iter().flatten() {
            match by_matcher
                .iter_mut()
                .find(|(matcher, _)| *matcher == matcher_of(group))
            {
                Some((_, same)) => same.push(group),
                None => by_matcher.push((matcher_of(group), vec![group])),
            }
        }
        for (matcher, same) in by_matcher.iter().filter(|(_, same)| same.len() > 1) {
            warn_one(event, matcher, same);
        }
    }
}

fn warn_one(event: &str, matcher: &str, same: &[&Value]) {
    let dead: Vec<String> = same[1..]
        .iter()
        .flat_map(|group| group["hooks"].as_array().into_iter().flatten())
        .map(|hook| {
            let runs = runs(hook);
            let line = [runs.file.clone()]
                .into_iter()
                .chain(runs.words)
                .collect::<Vec<_>>()
                .join(" ");
            line.rsplit('/').next().unwrap_or_default().to_owned()
        })
        .collect();
    let shown = if matcher.is_empty() {
        "(no matcher — all events)"
    } else {
        matcher
    };
    println!(
        "[warn] {event}: {} groups share the matcher {shown}.",
        same.len()
    );
    println!("       Duplicated across groups: {}", dead.join(", "));
    println!("       Whether a later group fires depends on the event — measured true for UserPromptSubmit, false for PreToolUse. If one of these is not");
    println!(
        "       running, merge the groups. Not fixed here — they belong to another installer."
    );
}

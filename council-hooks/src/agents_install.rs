//! The `install` record of an agent in the registry (`agents.json`): the target and its levels, and
//! the pieces the program writes itself (`council-hooks install <id>`) — the MCP entry
//! (`install.mcp`), the hooks (`install.hooks`: rows in a settings file, or Council's plugin) and
//! the rules (`install.rules`). Each function names what makes a record incomplete; none of them
//! proves a record right (`agents.rs`).

use serde_json::Value;

use crate::agents::{is_id, is_item, is_text, strings, LEVELS};
use crate::agents_hook_layouts::{json_layout_problems, top_events_problem};
use crate::agents_install_mcp::mcp_shape_problems;

/// A target is named after its agent: the installer finds a target's code by the agent's id
/// (`target_<id>_install` in scripts/install-hooks.sh), so a second name would be a second key.
pub(crate) fn install_problems(agent: &Value) -> Vec<String> {
    let (install, levels, id) = (&agent["install"], &agent["levels"], &agent["id"]);
    match (install["target"].as_str(), install["pending"].as_str()) {
        (Some(target), None) if id != target => vec![format!(
            "install: the target is named after its agent, {id}, not {target:?}"
        )],
        (Some(_), None) => {
            let mut found = target_problems(install, levels);
            found.extend(mcp_entry_problems(install, levels));
            found.extend(hooks_entry_problems(install, levels));
            found.extend(rules_entry_problems(install, levels));
            found.extend(listed_rules_problem(agent));
            found.extend(skill_entry_problems(install));
            found
        }
        (None, Some(item)) if is_item(item) => Vec::new(),
        (None, Some(_)) => vec![
            "install: pending names the tracker item that adds a target, HK-<n>.<n>".to_owned(),
        ],
        _ => vec!["install: give a target, or the pending item that adds one".to_owned()],
    }
}

/// A level whose place another agent's target writes (`levels.<level>.installed_by`, Copilot in VS
/// Code's hooks, which are Copilot CLI's `~/.copilot/hooks`): the named agent installs that level at
/// that same place, and this agent's own target withholds it — Council stands there when, and only
/// when, the other agent is found.
pub(crate) fn installed_by_problems(agents: &[Value]) -> Vec<String> {
    let mut found = Vec::new();
    for agent in agents {
        let id = agent["id"].as_str().unwrap_or("<no id>");
        for level in LEVELS {
            let Some(by) = agent["levels"][level]["installed_by"].as_str() else {
                continue;
            };
            let other = agents.iter().find(|other| other["id"] == by);
            let installs = other.is_some_and(|other| {
                strings(&other["install"]["levels"]).is_some_and(|levels| levels.contains(&level))
                    && other["levels"][level]["place"] == agent["levels"][level]["place"]
            });
            if !installs {
                found.push(format!(
                    "{id}: levels.{level}.installed_by names {by}, which does not install {level} at the same place"
                ));
            }
            if !is_text(&agent["install"]["withheld"][level]) {
                found.push(format!(
                    "{id}: levels.{level}.installed_by needs the level withheld from its own target, with why"
                ));
            }
        }
    }
    found
}

/// Every supported level is either installed by the target or withheld with a reason, and a
/// target installs nothing the agent does not support.
fn target_problems(install: &Value, levels: &Value) -> Vec<String> {
    let installs = strings(&install["levels"]).unwrap_or_default();
    let mut found = Vec::new();
    if installs.is_empty() {
        found.push("install: a target installs at least one level".to_owned());
    }
    for level in installs.iter().filter(|level| !LEVELS.contains(level)) {
        found.push(format!("install: {level:?} is not a level"));
    }
    for level in LEVELS {
        let supported = levels[level]["status"] == "supported";
        let installed = installs.contains(&level);
        let withheld = is_text(&install["withheld"][level]);
        match (supported, installed, withheld) {
            (false, true, _) => found.push(format!(
                "install: {level} is installed, but the agent's {level} is not supported"
            )),
            (true, false, false) => found.push(format!(
                "install: {level} is supported, and neither installed nor withheld with a reason"
            )),
            (_, true, true) => {
                found.push(format!("install: {level} is both installed and withheld"))
            }
            _ => {}
        }
    }
    found
}

/// `install.mcp`, when the program writes the agent's MCP entry itself (`council-hooks install <id>`):
/// its form, the shapes of its optional fields, and the key in the agent's settings it goes under.
fn mcp_entry_problems(install: &Value, levels: &Value) -> Vec<String> {
    let entry = &install["mcp"];
    if entry.is_null() {
        return Vec::new();
    }
    let mut found = mcp_shape_problems(entry);
    found.extend(not_installed(install, "mcp"));
    let key = &levels["mcp"]["key"];
    let key_ok = is_text(key)
        || strings(key).is_some_and(|parts| {
            !parts.is_empty() && parts.iter().all(|part| !part.trim().is_empty())
        });
    if !key_ok {
        found.push(
            "install: mcp needs levels.mcp.key, the key of the agent's settings its servers live under"
                .to_owned(),
        );
    }
    if levels["mcp"]["format"] == "yaml" && !is_text(key) {
        found.push("install: mcp in YAML is an entry under one top-level key".to_owned());
    }
    if levels["mcp"]["format"] == "yaml patch" && !(entry["form"] == "bridge" && key == "insert") {
        found.push(
            "install: mcp in a dsh loader patch is a bridge row Council inserts (key \"insert\")"
                .to_owned(),
        );
    }
    found
}

/// The hooks format of a plugin in Claude Code's own form, which the agent loads from a directory of
/// its own — Claude Desktop's Cowork (`install/pieces/claude_plugin.rs`): the manifest, the hooks
/// file, and the zip of both the person uploads into the claude.ai account.
pub const CLAUDE_PLUGIN: &str = "claude plugin";

/// The hooks format of an agent that runs one file per event from a directory, each file named after
/// its event (Cline): Council's file runs `council-hooks hook-file`, which runs the hooks it lists.
pub const EVENT_FILES: &str = "event files";

/// The hooks format of an agent that runs hooks only from plugins, each a directory of its own in
/// `levels.hooks.place` holding its hooks file (Goose): `install.hooks.file` is the path of Council's
/// plugin's file in it.
pub const PLUGIN_DIRECTORIES: &str = "json in plugin directories";

/// `install.hooks`, when the program registers the agent's hooks: one row per hook (event, hook,
/// timeout in the agent's unit, and a matcher where the agent's form carries one), in YAML settings
/// under the top-level key `key`, in TOML as an array of tables named `key`, or in JSON — the agent's own file, or a file of Council's own
/// (`file`) in the directory the agent reads hooks from — in its `layout` (`json_layout_problems`).
fn hooks_entry_problems(install: &Value, levels: &Value) -> Vec<String> {
    let entry = &install["hooks"];
    if entry.is_null() {
        return Vec::new();
    }
    let mut found: Vec<String> = not_installed(install, "hooks").into_iter().collect();
    if levels["hooks"]["format"].as_str() == Some(CLAUDE_PLUGIN) {
        found.extend(claude_plugin_problems(entry));
        found.extend(hook_rows_problems(entry));
        return found;
    }
    if is_plugin(levels) || !entry["plugin"].is_null() {
        found.extend(plugin_problems(entry, levels));
        return found;
    }
    if !hooks_format_ok(entry, levels) {
        found.push(
            "install: hooks the program writes are YAML under install.hooks.key, an array of TOML tables \
             named install.hooks.key, a JSON hooks file, a JSON file of Council's own \
             (install.hooks.file) in a hooks directory or a plugins one, or a file per event"
                .to_owned(),
        );
    }
    found.extend(hook_rows_problems(entry));
    found.extend(json_layout_problems(
        entry,
        levels["hooks"]["format"] == "yaml",
    ));
    found.extend(top_events_problem(entry, levels));
    found.extend(windows_shells_problem(entry));
    found
}

/// Whether `install.hooks` names its place the way the agent's hooks format reads it.
fn hooks_format_ok(entry: &Value, levels: &Value) -> bool {
    match levels["hooks"]["format"].as_str() {
        Some("yaml" | "toml") => is_text(&entry["key"]),
        Some("json") => entry["file"].is_null() && entry["key"].is_null(),
        Some("json files in a directory" | PLUGIN_DIRECTORIES) => {
            is_text(&entry["file"]) && entry["key"].is_null()
        }
        Some(EVENT_FILES) => {
            entry["file"].is_null() && entry["key"].is_null() && entry["layout"].is_null()
        }
        _ => false,
    }
}

/// `install.hooks.windows_shells`: the shells the agent hands a hook command to on Windows, from
/// the names `Shell::of_name` reads, with the source that says so. Absent, the agent's hooks are
/// not registered on Windows, and that is said (`pieces/command_word.rs`).
fn windows_shells_problem(entry: &Value) -> Option<String> {
    let shells = &entry["windows_shells"];
    if shells.is_null() {
        return None;
    }
    let named = strings(shells).is_some_and(|names| {
        !names.is_empty()
            && names
                .iter()
                .all(|name| crate::install::pieces::Shell::of_name(name).is_some())
    });
    (!(named && is_text(&entry["windows_shells_source"]))).then(|| {
        "install: hooks windows_shells is a list from cmd, cmd-argv, powershell, git-bash, no-shell and mvdan-sh, with \
         windows_shells_source saying where that was read"
            .to_owned()
    })
}

fn hook_rows_problems(entry: &Value) -> Vec<String> {
    let mut found = Vec::new();
    let rows = entry["rows"]
        .as_array()
        .map(Vec::as_slice)
        .unwrap_or_default();
    let row_ok = |row: &Value| {
        is_text(&row["event"])
            && is_text(&row["hook"])
            && row["timeout"].as_u64() > Some(0)
            // An empty matcher is one: Qwen Code's form carries `"matcher": ""` on its prompt event.
            && (row["matcher"].is_null() || row["matcher"].is_string())
    };
    if rows.is_empty() || !rows.iter().all(row_ok) {
        found.push(
            "install: hooks rows are {event, hook, timeout in the agent's unit, matcher?}, at least one"
                .to_owned(),
        );
    }
    for field in ["note", "act"] {
        if !(entry[field].is_null() || is_text(&entry[field])) {
            found.push(format!("install: hooks {field} is text when it is given"));
        }
    }
    found
}

/// `install.skill`: on Windows a copy instead of a junction (`windows = "copy"`), with the source that
/// says the agent does not follow a junction (`pieces/skill.rs`).
fn skill_entry_problems(install: &Value) -> Vec<String> {
    let entry = &install["skill"];
    if entry.is_null() {
        return Vec::new();
    }
    let mut found: Vec<String> = not_installed(install, "skill").into_iter().collect();
    if !(entry["windows"] == "copy" && is_text(&entry["windows_source"])) {
        found.push(
            "install: skill is {\"windows\": \"copy\"} with windows_source saying where it was measured"
                .to_owned(),
        );
    }
    found
}

/// A level the record describes how to write, and its target does not install.
fn not_installed(install: &Value, level: &str) -> Option<String> {
    let installed = strings(&install["levels"])
        .unwrap_or_default()
        .contains(&level);
    (!installed).then(|| format!("install: {level} is described, and {level} is not installed"))
}

/// The hooks format of a plugin the agent loads through a row of a Cordis patch layer (DeepSeek
/// Harness): the plugin's files and the row that names them (`install/pieces/cordis_plugin.rs`).
pub(crate) const CORDIS: &str = "JavaScript cordis plugin";

/// `install.hooks` of a plugin in Claude Code's form (`pieces/claude_plugin.rs`): the manifest's
/// `name` (a plugin name: lower-case letters, digits and hyphens) and `description`, the rows of
/// hooks the plugin's file gives (`rows`), and the line the person acts on — the upload into the
/// claude.ai account, `act` — and nothing of the fields a settings file or a JavaScript plugin has.
fn claude_plugin_problems(entry: &Value) -> Vec<String> {
    let manifest = &entry["plugin"];
    let ok = plugin_name_ok(&manifest["name"])
        && is_text(&manifest["description"])
        && is_text(&entry["act"])
        && claude_plugin_alone(entry)
        && (entry["note"].is_null() || is_text(&entry["note"]));
    if ok {
        return Vec::new();
    }
    vec![
        "install: hooks of a Claude Code plugin are the manifest's name (lower-case letters, digits \
         and hyphens) and description, the rows of hooks, and act — the upload the person makes — \
         and nothing of the fields a settings file or a JavaScript plugin has"
            .to_owned(),
    ]
}

/// A plugin's name: lower-case letters, digits and hyphens, never empty.
fn plugin_name_ok(name: &Value) -> bool {
    name.as_str().is_some_and(|name| {
        !name.is_empty()
            && name
                .chars()
                .all(|part| part.is_ascii_lowercase() || part.is_ascii_digit() || part == '-')
    })
}

/// Nothing of the fields a hooks settings file or a JavaScript plugin carries.
fn claude_plugin_alone(entry: &Value) -> bool {
    [
        "key",
        "file",
        "layout",
        "guard",
        "entry",
        "version",
        "single_file",
        "with",
        "patch",
        "timeout_s",
        "events",
    ]
    .iter()
    .all(|field| entry[*field].is_null())
}

/// The hooks format of an agent that runs Council's plugin in its own process (pi, oh-my-pi, opencode): its hooks are a
/// JavaScript file the agent loads from its plugins directory.
fn is_plugin(levels: &Value) -> bool {
    levels["hooks"]["format"]
        .as_str()
        .is_some_and(|format| format.starts_with("JavaScript"))
}

/// `install.hooks` of a plugin: the shipped file (`plugin`, under Council's package), the hooks each
/// of the agent's events runs (`events`, in the order the plugin runs them), the time limit of one
/// hook in seconds (`timeout_s`), the patch layer whose row loads it (`patch`, DeepSeek Harness's
/// Cordis loader only), `single_file: true` where the agent loads single files from its plugins
/// directory and not directories (Kilo Code), `with` — the package's other shipped files copied beside
/// the plugin (OpenClaw), never together with `single_file` — and nothing of the rows a settings file
/// carries.
fn plugin_problems(entry: &Value, levels: &Value) -> Vec<String> {
    let bare = ["rows", "key", "file", "layout", "guard", "entry", "version"]
        .iter()
        .all(|field| entry[*field].is_null());
    let patch_ok = match levels["hooks"]["format"] == CORDIS {
        true => is_text(&entry["patch"]),
        false => entry["patch"].is_null(),
    };
    let ok = is_plugin(levels)
        && patch_ok
        && plugin_file_ok(entry)
        && plugin_events_ok(entry)
        && entry["timeout_s"].as_u64() > Some(0)
        && bare
        && (entry["single_file"].is_null() || entry["single_file"] == true)
        && with_ok(entry)
        && (entry["note"].is_null() || is_text(&entry["note"]));
    if ok {
        return Vec::new();
    }
    vec![
        "install: hooks of a plugin are the plugin file under Council's package, the hooks each event \
         runs, timeout_s, single_file true at most or the package's other files (with), a note at most, and the patch layer whose row \
         loads it exactly where the hooks are a Cordis plugin — for an agent whose hooks are JavaScript"
            .to_owned(),
    ]
}

/// The package's other files (`with`): absent, or a non-empty list of paths under Council's package
/// for a plugin that lies in a directory of its own.
fn with_ok(entry: &Value) -> bool {
    match &entry["with"] {
        Value::Null => true,
        Value::Array(files) => {
            !files.is_empty()
                && entry["single_file"].is_null()
                && files
                    .iter()
                    .all(|file| file.as_str().is_some_and(under_package))
        }
        _ => false,
    }
}

/// The plugin's file: a path under Council's package, never absolute and never out of it.
fn plugin_file_ok(entry: &Value) -> bool {
    entry["plugin"].as_str().is_some_and(under_package)
}

/// A path under Council's package, never absolute and never out of it.
fn under_package(file: &str) -> bool {
    !file.trim().is_empty() && !file.starts_with('/') && !file.split('/').any(|part| part == "..")
}

/// The plugin's events, each with the hooks it runs, in order.
fn plugin_events_ok(entry: &Value) -> bool {
    entry["events"].as_object().is_some_and(|events| {
        !events.is_empty()
            && events.values().all(|hooks| {
                strings(hooks)
                    .is_some_and(|hooks| !hooks.is_empty() && hooks.iter().all(|hook| is_id(hook)))
            })
    })
}

/// `install.rules.own_file`: a bare file name, and no other field naming a file beside it.
fn own_file_problem(entry: &Value) -> Option<String> {
    let bare_name = entry["own_file"]
        .as_str()
        .is_some_and(|name| is_text(&entry["own_file"]) && !name.contains(['/', '\\']));
    (!(bare_name && entry["file"].is_null())).then(|| {
        "install: rules own_file is the name of Council's own file in the rules directory, and \
         nothing else names a file"
            .to_owned()
    })
}

/// A rules file of Council's own listed in the agent's settings (`install.rules.file`) is only
/// taken out — nothing writes one any more (`pieces/rules.rs`) — so only a retired agent's record
/// carries it (HK-D19).
fn listed_rules_problem(agent: &Value) -> Option<String> {
    let listed = !agent["install"]["rules"]["file"].is_null();
    (listed && agent["retired"].is_null()).then(|| {
        "install: rules file — Council's own file listed in the agent's settings — is only taken \
         out, so only a retired agent's record carries it"
            .to_owned()
    })
}

/// `install.rules`: the agent a shared rules block names (`name`); when Council's block lives in a
/// file of its own that the agent's YAML settings list, the file and the list (`levels.rules.key`
/// of `levels.rules.place`) its path joins; when it lives in a file of its own in the directory the
/// agent reads every rules file from, that file's name (`own_file`).
fn rules_entry_problems(install: &Value, levels: &Value) -> Vec<String> {
    let entry = &install["rules"];
    if entry.is_null() {
        return Vec::new();
    }
    let mut found = Vec::new();
    if !(entry["name"].is_null() || is_text(&entry["name"])) {
        found.push("install: rules name is the agent a shared rules block names, text".to_owned());
    }
    if !entry["own_file"].is_null() {
        found.extend(own_file_problem(entry));
        return found;
    }
    let rules = &levels["rules"];
    let listed = rules["format"] == "yaml" && is_text(&rules["key"]);
    let named_only = entry["file"].is_null() && is_text(&entry["name"]);
    if !(named_only || (is_text(&entry["file"]) && listed)) {
        found.push(
            "install: rules in a file of Council's own need install.rules.file, and levels.rules a YAML \
             format and the key of the list that names it"
                .to_owned(),
        );
    }
    found
}

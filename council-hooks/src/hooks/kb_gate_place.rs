//! What a call touches and whether that place is open (`super::kb_gate`, steps 2 and 4): the
//! project's CODE, named by the shell command's operands or the file tool's path; its TERRITORY;
//! and the two signals that open it — the marker `kb-marker` leaves in the agent's window after a
//! knowledge call, and the agent's own transcript asking the base about it in this window (the
//! input of its own knowledge call names the place — `super::kb_gate_asked`).
//!
//! A relative path in a call is read from where the agent's shell stands — the payload's `cwd`,
//! past a `cd` the command makes — and folded to a path from the project's root, so a place is
//! named as the project knows it (`scripts`, not `..`; `engine/tests`, not the root's `tests`).
//!
//! What it does not do: open on a question asked before the last compaction — the summary does not
//! carry the answer (KC-0.2); open on a call to another server's tools; read a transcript line that
//! grep would print as "Binary file matches"; follow a symbolic link when it folds `..` (as text,
//! like `written::normal_path` everywhere in this program); tell apart the directories of a command
//! that changes directory more than once (the last `cd` names one directory for all its operands).

use std::path::Path;

use super::kb_gate::{current_window, or, Call, KB_TOOLS};
use crate::event::ToolKind;
use crate::project::Project;
use crate::{bash_reads, exclude, plan_work, window, written};

/// What the call touches: the path, from the project's root, that names its territory ("" for a
/// read of the whole project).
pub(super) struct Touched {
    pub(super) gated_path: String,
}

/// The place, as far as the gate has read it, for the steps after it.
pub(super) struct Place {
    pub(super) territory: String,
    pub(super) gated_file: String,
    /// The agent's own transcript — a subagent's, not its parent's.
    pub(super) transcript: String,
    pub(super) asked_in_window: u64,
    pub(super) asked_before: u64,
    pub(super) transcript_read: bool,
}

impl Place {
    fn new(territory: String, gated_file: String, transcript: String) -> Self {
        Self {
            territory,
            gated_file,
            transcript,
            asked_in_window: 0,
            asked_before: 0,
            transcript_read: false,
        }
    }
}

/// Step 2; `None` when the call touches no code of the project (it is let through, and logged).
pub(super) fn touched(call: &Call) -> Option<Touched> {
    let root = call
        .project_dir
        .strip_suffix('/')
        .unwrap_or(&call.project_dir)
        .to_owned();
    match &call.tool.kind {
        ToolKind::Shell { command } => shell(call, command, &root),
        _ => file_tool(call, &root),
    }
}

fn shell(call: &Call, command: &str, root: &str) -> Option<Touched> {
    let from = shell_directory(call, command);
    let Some(read) = bash_reads::reads_from(command, root, &from) else {
        call.log
            .step("Bash reads nothing inside the project — allow");
        return None;
    };
    // As `$(…)` hands the lines over: an operand with a line break is two lines, the last ones gone.
    let joined = read.join("\n");
    for line in joined.trim_end_matches('\n').split('\n') {
        // `*`: a read that names no operand reads the directory it runs in.
        let Some(operand) = (line == "*").then_some(".").or(line.strip_prefix('+')) else {
            continue;
        };
        let Some(inside) = from_root(root, &from, operand) else {
            call.log.step(&format!("{operand} is outside the project"));
            continue;
        };
        if inside.is_empty()
            || !exclude::is_excluded(&format!("{root}/{inside}"), &call.config.exclude)
        {
            return Some(Touched { gated_path: inside });
        }
    }
    call.log
        .step("Bash reads only excluded paths or paths outside the project — allow");
    None
}

/// Where a call's relative paths are read from: the agent's shell's directory (the payload's
/// `cwd`), else the project's.
fn call_directory(call: &Call) -> String {
    let cwd = crate::path_text::forward(&call.event.cwd);
    if cwd.is_empty() {
        call.project_dir.clone()
    } else {
        cwd
    }
}

/// Where a shell command reads its operands from: past a `cd` the command makes, as
/// `written::command_directory` settles it; else the call's directory.
fn shell_directory(call: &Call, command: &str) -> String {
    let start = call_directory(call);
    let home = call.hook.env.home().unwrap_or("");
    written::command_directory(&written::shell_code(command), &start, home).unwrap_or(start)
}

/// `path` as a path from the project's `root` ("" for the root itself): read from `from` when it is
/// relative, `.` and `..` folded as text — `None` when it lands outside the project.
fn from_root(root: &str, from: &str, path: &str) -> Option<String> {
    let path = crate::path_text::forward(path);
    let joined = if crate::path_text::is_absolute(&path) {
        path
    } else {
        format!("{from}/{path}")
    };
    let (landed, root) = (written::normal_path(&joined), written::normal_path(root));
    if landed == root {
        return Some(String::new());
    }
    landed
        .strip_prefix(&format!("{}/", root.trim_end_matches('/')))
        .map(str::to_owned)
}

fn file_tool(call: &Call, root: &str) -> Option<Touched> {
    let gated = (call.gate.gated_path)(call.tool);
    let writes = matches!(call.tool.kind, ToolKind::Writes { .. });
    let name = &call.tool.name;
    if plan_work::is_plan_work(writes, &gated, &call.event.permission_mode, call.hook.env) {
        call.log.step(&format!("{name} is plan work — allow"));
        return None;
    }
    if gated.is_empty() {
        return Some(Touched { gated_path: gated });
    }
    let Some(inside) = from_root(root, &call_directory(call), &gated) else {
        call.log.step(&format!(
            "{name} touches a path outside the project — allow"
        ));
        return None;
    };
    if exclude::is_excluded(&format!("{root}/{inside}"), &call.config.exclude) {
        call.log
            .step(&format!("{name} touches an excluded path: {gated} — allow"));
        return None;
    }
    Some(Touched { gated_path: inside })
}

/// `hook_territory_of`: `services/<name>` and `packages/<name>` keep two segments, the rest one.
pub(super) fn territory_of(path: &str) -> String {
    let path = path.strip_prefix("./").unwrap_or(path);
    let deep = ["services/", "packages/"].iter().any(|top| {
        path.strip_prefix(top)
            .is_some_and(|rest| rest.contains('/'))
    });
    let keep = if deep { 2 } else { 1 };
    path.split('/').take(keep).collect::<Vec<_>>().join("/")
}

/// `hook_kb_marker_in WINDOW PROJECT [TERRITORY]`.
pub(super) fn marker(window: &Path, project_id: &str, territory: &str) -> std::path::PathBuf {
    window.join(marker_name(project_id, territory))
}

pub(super) fn marker_name(project_id: &str, territory: &str) -> String {
    let suffix = if territory.is_empty() {
        String::new()
    } else {
        format!("-{}", territory.replace('/', "_"))
    };
    format!("kb-ok-{project_id}{suffix}")
}

/// Step 4; `None` when the place is open (the call is let through, and logged).
pub(super) fn place(call: &Call, project: &Project, touched: &Touched) -> Option<Place> {
    let gated_file = touched.gated_path.clone();
    let territory = territory(call, &gated_file);
    let transcript =
        window::agent_transcript(&call.event.reader.transcript, &call.event.reader.agent_id);
    let mut place = Place::new(territory, gated_file, transcript);
    let shown = or_window(&place.territory).to_owned();
    if marked(call, project, &place) {
        call.log.step(&format!(
            "KB already consulted for {shown} (marker) — allow"
        ));
        return None;
    }
    if asked_about(call, &mut place) {
        call.log.step(&format!(
            "KB already consulted about {shown} (transcript) — allow"
        ));
        return None;
    }
    Some(place)
}

/// The territory of the file, if it IS somewhere in the project.
fn territory(call: &Call, gated_file: &str) -> String {
    let mut territory = territory_of(gated_file);
    if !territory.is_empty() && !Path::new(&format!("{}/{territory}", call.project_dir)).exists() {
        call.log.step(&format!(
            "territory '{territory}' is not a path in the project — falling back to session-wide"
        ));
        territory.clear();
    }
    call.log
        .step(&format!("territory={}", or(&territory, "<session-wide>")));
    territory
}

/// The marker of this window and territory.
fn marked(call: &Call, project: &Project, place: &Place) -> bool {
    let window = current_window(call, place);
    let opened = window.is_some_and(|w| marker(&w, &project.id, &place.territory).is_file());
    !call.event.session_id.is_empty() && opened
}

pub(super) fn or_window(territory: &str) -> &str {
    if territory.is_empty() {
        "this window"
    } else {
        territory
    }
}

/// The transcript half of step 4: a knowledge call in this window about the place opens it; the
/// calls counted either way, for the refusal's sentence.
fn asked_about(call: &Call, place: &mut Place) -> bool {
    let path = Path::new(&place.transcript);
    if place.transcript.is_empty() || !path.is_file() {
        return false;
    }
    let bytes = std::fs::read(path).unwrap_or_default();
    let (lines, start) = window_lines(&bytes, call.form.compaction);
    let prefix = call.gate.prefix.as_bytes();
    let own = |line: &[u8]| (call.form.kb_calls)(line, prefix, &KB_TOOLS);
    let calls: Vec<&&[u8]> = lines[start..].iter().filter(|l| own(l) > 0).collect();
    let territory = &place.territory;
    let about = territory.is_empty()
        || calls.iter().any(|l| {
            (call.form.kb_inputs)(l, prefix, &KB_TOOLS)
                .iter()
                .any(|input| super::kb_gate_asked::names(input, territory, &call.project_dir))
        });
    if !calls.is_empty() && about {
        return true;
    }
    place.asked_in_window = calls.iter().map(|l| own(l)).sum();
    place.asked_before = lines[..start].iter().map(|l| own(l)).sum();
    place.transcript_read = true;
    false
}

/// The transcript's lines, and the first after its LAST compaction boundary.
fn window_lines(bytes: &[u8], mark: crate::transcript::Mark) -> (Vec<&[u8]>, usize) {
    let mut lines: Vec<&[u8]> = bytes.split(|b| *b == b'\n').collect();
    if lines.last().is_some_and(|l| l.is_empty()) {
        lines.pop();
    }
    let start = lines.iter().rposition(|l| mark(l)).map_or(0, |i| i + 1);
    (lines, start)
}

#[cfg(test)]
mod tests {
    use super::from_root;

    #[test]
    fn a_path_is_read_from_where_the_call_stands_and_named_from_the_root() {
        let (root, sub) = ("/w/p", "/w/p/engine");
        assert_eq!(
            from_root(root, sub, "../scripts/x.sh").as_deref(),
            Some("scripts/x.sh")
        );
        assert_eq!(
            from_root(root, sub, "tests/a.rs").as_deref(),
            Some("engine/tests/a.rs")
        );
        assert_eq!(
            from_root(root, sub, "./src/../src/b.rs").as_deref(),
            Some("engine/src/b.rs")
        );
        assert_eq!(from_root(root, sub, "..").as_deref(), Some(""));
        assert_eq!(
            from_root("/w/p/", sub, "/w/p/engine/../c").as_deref(),
            Some("c")
        );
    }

    #[test]
    fn a_path_that_lands_outside_the_root_is_none() {
        assert_eq!(from_root("/w/p", "/w/p/engine", "../../x"), None);
        assert_eq!(from_root("/w/p", "/w/p", "/w/pq/x"), None);
        assert_eq!(from_root("/w/p", "/elsewhere", "x"), None);
    }
}

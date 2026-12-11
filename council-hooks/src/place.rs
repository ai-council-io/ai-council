//! `council-hooks place <what> [args…]`: one place where the program keeps its state, printed on one
//! line — for a smoke leg or a test that has to look at what the hooks wrote and must not spell the
//! path itself. The hooks write there, so the program is where the answer comes from.
//!
//! What it does not do: only name. Except that, like the hooks it answers for, naming the session,
//! agent and window directories CREATES them (and the window's naming records the transcript scan,
//! which can open the next window), and naming a shared project place creates the shared directory.
//! Another hook of the same session does the same, so the call is safe beside a live one.

use std::path::Path;

use crate::env::Env;
use crate::places::Places;
use crate::{git_facts, placement, project, side_log, state, window};

const USAGE: &str =
    "usage: council-hooks place <log | state-root | project-state | session SESSION | \
agent SESSION AGENT | window SESSION AGENT [TRANSCRIPT] | project-resolution DIR NAME | \
project-changed PROJECT_ID | project-default-branches PROJECT_ID | side-log HOOK | tree-id DIR | tree-id-of-toplevel PATH>";

pub fn run(env: &Env, args: &[String]) -> i32 {
    let args: Vec<&str> = args.iter().map(String::as_str).collect();
    let place = a_log(env, &args)
        .or_else(|| a_project_place(env, &args))
        .or_else(|| named(env, &args));
    match place {
        Some(place) => {
            println!("{place}");
            0
        }
        None => {
            eprintln!("{USAGE}");
            1
        }
    }
}

/// The logs, which lie beside the hooks root rather than under the state root (HK-D17).
fn a_log(env: &Env, args: &[&str]) -> Option<String> {
    let path = match args {
        ["log"] => Places::resolve(env).log_file,
        ["side-log", hook] => side_log::path(env, hook),
        _ => return None,
    };
    Some(path.display().to_string())
}

fn named(env: &Env, args: &[&str]) -> Option<String> {
    let root = Places::resolve(env).state_root;
    let text = |path: &Path| path.display().to_string();
    Some(match args {
        ["state-root"] => text(&root),
        ["session", session] => text(&state::ensure_session_dir(&root, session).ok()?),
        ["agent", session, agent] => text(&window::agent_dir(&root, session, agent)?),
        ["window", session, agent] => {
            text(&window::window_dir(&root, session, agent, claude_code(""))?)
        }
        ["window", session, agent, transcript] => {
            let own = window::agent_transcript(transcript, agent);
            text(&window::window_dir(
                &root,
                session,
                agent,
                claude_code(&own),
            )?)
        }
        ["tree-id", dir] => tree_of_directory(dir),
        ["tree-id-of-toplevel", toplevel] => git_facts::tree_id(toplevel),
        _ => return None,
    })
}

/// The places shared by every session of a project; naming one creates the shared directory.
fn a_project_place(env: &Env, args: &[&str]) -> Option<String> {
    let root = Places::resolve(env).state_root;
    if !args.first()?.starts_with("project-") {
        return None;
    }
    let shared = state::ensure_project_state_dir(&root).ok()?;
    let path = match args {
        ["project-state"] => shared,
        ["project-resolution", dir, name] => project::resolution_file(&root, Path::new(dir), name),
        ["project-changed", id] => state::project_changed_file(&shared, id),
        ["project-default-branches", id] => placement::default_branches_cache(&shared, id),
        _ => return None,
    };
    Some(path.display().to_string())
}

/// The tree the context hook names for a file in `dir` — its own reading, not a second formula.
fn tree_of_directory(dir: &str) -> String {
    let file = Path::new(dir).join(".council-place");
    git_facts::of_file(&file.display().to_string())
        .map(|facts| facts.tree_id)
        .unwrap_or_default()
}

/// A transcript read as Claude Code's: `place window` names the window of a Claude Code reader, the
/// one whose places the tests and the smoke legs ask for.
fn claude_code(path: &str) -> window::Transcript<'_> {
    window::Transcript {
        path,
        mark: Some(crate::adapters::claude_transcripts::CLAUDE_CODE.compaction),
    }
}

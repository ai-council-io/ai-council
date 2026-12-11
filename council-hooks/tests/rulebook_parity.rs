//! `council_hooks::rulebook` against the REAL bash helpers it replaces — `hook_rulebook_marker`,
//! `hook_rulebook_in_window`, `hook_commit_rules_versions` of `common.sh` and the transcript witness
//! `rulebook_in_window.py` — on the same state and transcripts, and the claim `deliver-to-agent.sh`
//! takes before it fetches.

mod support;

use std::path::{Path, PathBuf};
use std::time::Duration;

use council_hooks::refusal;
use council_hooks::rulebook::{self, Claim, Mode, Taken};
use serde_json::json;
use support::{stdout, Sandbox};

const PROJECT: &str = "a1000000-0000-4000-8000-000000000001";

fn root(sandbox: &Sandbox) -> PathBuf {
    PathBuf::from(sandbox.var("AI_COUNCIL_STATE_ROOT"))
}

fn path_text(path: &Path) -> String {
    path.display().to_string()
}

/// The first sentence `deliver-to-agent.sh` refuses with when it hands the rulebook over, as a live
/// session recorded it.
fn delivery_sentence(tool: &str, project: &str) -> String {
    format!(
        "{tool} was not run yet — this session is receiving the project rulebook in full first (project {project})."
    )
}

fn refused_row(call: &str, text: &str, is_error: bool) -> String {
    json!({"type": "user", "message": {"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": call, "is_error": is_error, "content": text}]}})
    .to_string()
}

fn delivered_row(project: &str) -> String {
    let notice = refusal::notice("deliver-to-agent", "Bash", "/h/deliver-to-agent.sh").unwrap();
    let first = delivery_sentence("Bash", project);
    refused_row(
        "toolu_d",
        &format!("PreToolUse:Bash hook error: {notice}\n\n{first}\n\nProject rules:\n"),
        true,
    )
}

fn boundary_row() -> String {
    json!({"type": "system", "subtype": "compact_boundary", "content": "Conversation compacted"})
        .to_string()
}

fn write_transcript(sandbox: &Sandbox, name: &str, lines: &[String]) -> PathBuf {
    let path = sandbox.path().join(name);
    std::fs::write(&path, lines.join("\n") + "\n").unwrap();
    path
}

/// `rulebook_in_window.py`'s answer: exit 0 means the rulebook is in the window.
fn python_holds(sandbox: &Sandbox, transcript: &Path, project: &str) -> bool {
    let run = sandbox.bash(
        "python3 \"$_COMMON_DIR/rulebook_in_window.py\" \"$1\" \"$2\" </dev/null >/dev/null 2>&1",
        &[&path_text(transcript), project],
    );
    run.status.success()
}

#[test]
fn the_marker_is_where_the_bash_hook_keeps_it() {
    let sandbox = Sandbox::new();
    let root = root(&sandbox);
    let compacted = write_transcript(
        &sandbox,
        "c.jsonl",
        &[delivered_row(PROJECT), boundary_row()],
    );
    for (agent, transcript) in [
        ("", String::new()),
        ("", path_text(&compacted)),
        ("a1b2c3", path_text(&compacted)),
    ] {
        for project in [PROJECT, ""] {
            let bash = stdout(&sandbox.bash(
                "hook_rulebook_marker s-m \"$1\" \"$2\" \"$3\"",
                &[agent, &transcript, project],
            ));
            let own = support::claude_code(&transcript);
            let ours = rulebook::marker(&root, "s-m", agent, own, project).unwrap();
            assert_eq!(
                path_text(&ours),
                bash,
                "agent {agent:?} transcript {transcript:?} project {project:?}"
            );
        }
    }
}

type Case = (&'static str, Vec<String>, bool);

/// Transcripts on which the delivery is, or is not, in the window.
fn window_cases() -> Vec<Case> {
    vec![
        ("delivered", vec![delivered_row(PROJECT)], true),
        (
            "another-project",
            vec![delivered_row("other-project")],
            false,
        ),
        (
            "compacted-after",
            vec![delivered_row(PROJECT), boundary_row()],
            false,
        ),
        (
            "delivered-after",
            vec![boundary_row(), delivered_row(PROJECT)],
            true,
        ),
        ("empty", vec![], false),
    ]
}

/// The shapes of a result the witness must tell apart: a call that ran, the delivery without the
/// client's prefix or header, the generic tool name, a list-shaped result.
fn shape_cases() -> Vec<Case> {
    let first = delivery_sentence("Read", PROJECT);
    let generic = delivery_sentence("This tool", PROJECT);
    let listed = json!({"type": "user", "message": {"content": [{"type": "tool_result",
        "tool_use_id": "toolu_l", "is_error": true, "content": [{"type": "text", "text": first}]}]}});
    vec![
        ("ran", vec![refused_row("toolu_r", &first, false)], false),
        ("bare", vec![refused_row("toolu_b", &first, true)], true),
        (
            "this-tool",
            vec![refused_row("toolu_t", &generic, true)],
            true,
        ),
        ("listed", vec![listed.to_string()], true),
    ]
}

/// Text that only quotes a delivery: below the first line, a tag below a delivery of another
/// project, a line that is not a record.
fn quoting_cases() -> Vec<Case> {
    let first = delivery_sentence("Read", PROJECT);
    let below = format!("BLOCKED.\n{first}");
    let tag_below = format!(
        "{}\nsee (project {PROJECT})",
        delivery_sentence("Read", "other-project")
    );
    let junk = vec!["{not json is receiving the project rulebook".to_owned()];
    vec![
        (
            "below-first-line",
            vec![refused_row("toolu_x", &below, true)],
            false,
        ),
        (
            "tag-below-first-line",
            vec![refused_row("toolu_g", &tag_below, true)],
            false,
        ),
        ("junk", junk, false),
    ]
}

#[test]
fn the_transcript_is_read_as_rulebook_in_window_py_reads_it() {
    let sandbox = Sandbox::new();
    for (name, lines, expected) in window_cases()
        .into_iter()
        .chain(shape_cases())
        .chain(quoting_cases())
    {
        let transcript = write_transcript(&sandbox, &format!("{name}.jsonl"), &lines);
        assert_eq!(
            python_holds(&sandbox, &transcript, PROJECT),
            expected,
            "control: python on {name}"
        );
        assert_eq!(
            rulebook::transcript_holds(&transcript, PROJECT),
            expected,
            "{name}"
        );
    }
}

#[test]
fn a_delivery_the_transcript_shows_restores_the_marker_the_bash_hook_then_reads() {
    let sandbox = Sandbox::new();
    let root = root(&sandbox);
    let transcript = path_text(&write_transcript(
        &sandbox,
        "t.jsonl",
        &[delivered_row(PROJECT)],
    ));
    let marker =
        rulebook::marker(&root, "s-r", "", support::claude_code(&transcript), PROJECT).unwrap();
    assert!(!marker.exists());
    assert!(rulebook::in_window(
        &root,
        "s-r",
        "",
        support::claude_code(&transcript),
        PROJECT
    ));
    assert!(marker.is_file(), "restored");
    let bash_marker = stdout(&sandbox.bash(
        "hook_rulebook_marker s-r '' \"$1\" \"$2\"",
        &[&transcript, PROJECT],
    ));
    assert_eq!(
        bash_marker,
        path_text(&marker),
        "the bash hooks look where it was restored"
    );
}

#[test]
fn without_marker_or_delivery_the_rulebook_is_not_in_the_window() {
    let sandbox = Sandbox::new();
    let root = root(&sandbox);
    let transcript = path_text(&write_transcript(&sandbox, "n.jsonl", &[boundary_row()]));
    for (session, transcript, project) in [
        ("s-n", transcript.as_str(), PROJECT),
        ("s-n", "", PROJECT),
        ("s-n", transcript.as_str(), ""),
    ] {
        let bash = sandbox.bash(
            "hook_rulebook_in_window \"$1\" '' \"$2\" \"$3\"",
            &[session, transcript, project],
        );
        assert!(
            !bash.status.success(),
            "control: bash on {transcript:?} {project:?}"
        );
        assert!(!rulebook::in_window(
            &root,
            session,
            "",
            support::claude_code(transcript),
            project
        ));
    }
    let marker = rulebook::marker(&root, "s-n", "", support::claude_code(""), PROJECT).unwrap();
    assert!(!marker.exists(), "nothing restored");
}

/// The bash commit and the program's, each into its own copy of the same target.
fn both_commits(
    sandbox: &Sandbox,
    held: Option<&str>,
    handed: &str,
    mode: Mode,
) -> (Option<String>, Option<String>) {
    let source = sandbox.path().join("source");
    std::fs::write(&source, handed).unwrap();
    let word = if mode == Mode::Replace {
        "replace"
    } else {
        "merge"
    };
    let targets = [
        sandbox.path().join(format!("bash-{word}")),
        sandbox.path().join(format!("prog-{word}")),
    ];
    for target in &targets {
        let _ = std::fs::remove_file(target);
        if let Some(held) = held {
            std::fs::write(target, held).unwrap();
        }
    }
    sandbox.bash(
        "hook_commit_rules_versions \"$1\" \"$2\" \"$3\"",
        &[&path_text(&source), &path_text(&targets[0]), word],
    );
    rulebook::commit_versions(&source, &targets[1], mode);
    let read = |p: &PathBuf| std::fs::read_to_string(p).ok();
    (read(&targets[0]), read(&targets[1]))
}

#[test]
fn versions_are_committed_as_the_bash_helper_commits_them() {
    let sandbox = Sandbox::new();
    let held = "conv/a\t1\nconv/b\t2\nbroken-row\nconv/c\t3\textra\n";
    let handed = "conv/b\t5\nconv/d\t1\nconv/b\t6\n";
    for (held, handed, mode, case) in [
        (Some(held), handed, Mode::Merge, "merge into a record"),
        (None, handed, Mode::Merge, "a merge never creates"),
        (Some(held), handed, Mode::Replace, "replace"),
        (None, handed, Mode::Replace, "replace creates"),
        (Some(held), "", Mode::Merge, "nothing handed over"),
        (
            Some(held),
            "",
            Mode::Replace,
            "nothing handed over, replace",
        ),
    ] {
        let (bash, ours) = both_commits(&sandbox, held, handed, mode);
        assert_eq!(ours, bash, "{case}");
    }
    let (_, merged) = both_commits(&sandbox, Some(held), handed, Mode::Merge);
    assert_eq!(
        merged.unwrap(),
        "conv/a\t1\nconv/b\t6\nconv/c\t3\textra\nconv/d\t1\n",
        "control"
    );
}

#[test]
fn one_run_holds_the_claim_and_dropping_it_lets_the_next_in() {
    let sandbox = Sandbox::new();
    let marker = sandbox.path().join("rulebook-p");
    let grace = Duration::from_secs(60);
    let first = match Claim::take(&marker, grace) {
        Taken::Fresh(claim) => claim,
        other => panic!("the first run takes it: {other:?}"),
    };
    assert!(
        matches!(Claim::take(&marker, grace), Taken::Held(_)),
        "a live claim is believed"
    );
    drop(first);
    assert!(
        !sandbox.path().join("rulebook-p.claim").exists(),
        "released on drop"
    );
    assert!(matches!(Claim::take(&marker, grace), Taken::Fresh(_)));
}

#[test]
fn a_claim_older_than_the_grace_is_taken_over_and_refreshed() {
    let sandbox = Sandbox::new();
    let marker = sandbox.path().join("rulebook-s");
    let claim = sandbox.path().join("rulebook-s.claim");
    std::fs::create_dir(&claim).unwrap();
    sandbox.bash("touch -d '5 minutes ago' \"$1\"", &[&path_text(&claim)]);
    let taken = Claim::take(&marker, Duration::from_secs(60));
    let Taken::TakenOver(held, age) = taken else {
        panic!("a stale claim is taken over: {taken:?}");
    };
    assert!(age >= 290, "its age is reported: {age}");
    let fresh = std::fs::metadata(&claim)
        .unwrap()
        .modified()
        .unwrap()
        .elapsed()
        .unwrap();
    assert!(
        fresh < Duration::from_secs(5),
        "refreshed, so the next arrival sees a live claim"
    );
    assert!(matches!(
        Claim::take(&marker, Duration::from_secs(60)),
        Taken::Held(_)
    ));
    drop(held);
}

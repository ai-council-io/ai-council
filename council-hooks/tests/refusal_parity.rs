//! `council_hooks::refusal` against the REAL bash helpers it replaces — `hook_owed_dir`,
//! `hook_owe_refusal`, `hook_owed_refusals`, `hook_refusal_verdict` of `common.sh` and the
//! `refusal_witness.py` / `refusal_provenance.py` they run — on the same state and transcripts: a
//! debt the bash hook opened is settled by the program the same way, and the other way round.

mod support;

use std::path::{Path, PathBuf};

use council_hooks::refusal::{self, Debtor, Verdict};
use serde_json::json;
use support::{stdout, Sandbox};

const PHRASE: &str = "was not run yet — this session is receiving";

fn root(sandbox: &Sandbox) -> PathBuf {
    PathBuf::from(sandbox.var("AI_COUNCIL_STATE_ROOT"))
}

fn debtor<'a>(root: &'a Path, session: &'a str, agent: &'a str, who: &'a str) -> Debtor<'a> {
    Debtor {
        root,
        session,
        agent,
        who,
    }
}

/// A Claude Code transcript line: the client's record of a call's result.
fn result_row(call: &str, text: &str, is_error: bool) -> String {
    json!({"type": "user", "message": {"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": call, "is_error": is_error, "content": text}]}})
    .to_string()
}

fn refusal_text(first_line: &str) -> String {
    let notice = refusal::notice("deliver-to-agent", "Read", "/h/deliver-to-agent.sh").unwrap();
    format!("PreToolUse:Read hook error: {notice}\n\n{first_line}\n\nthe body\n")
}

fn path_text(path: &Path) -> String {
    path.display().to_string()
}

#[test]
fn a_debt_is_kept_where_the_bash_hook_keeps_it() {
    let sandbox = Sandbox::new();
    let root = root(&sandbox);
    for agent in ["", "a1b2c3"] {
        let bash = stdout(&sandbox.bash("hook_owed_dir s-owed \"$1\" delivery", &[agent]));
        let ours = debtor(&root, "s-owed", agent, "delivery").dir().unwrap();
        assert_eq!(path_text(&ours), bash);
    }
    assert!(
        debtor(&root, "s-owed", "", "../x").dir().is_none(),
        "a name only"
    );
}

#[test]
fn a_debt_opened_by_either_side_is_listed_by_both() {
    let sandbox = Sandbox::new();
    let root = root(&sandbox);
    let bash_dir = stdout(&sandbox.bash(
        "hook_owe_refusal s-l '' delivery toolu_bash \"$1\"",
        &[PHRASE],
    ));
    let ours = debtor(&root, "s-l", "", "delivery")
        .owe("toolu_prog", PHRASE)
        .unwrap();
    for dir in [ours, PathBuf::from(bash_dir)] {
        assert_eq!(std::fs::read_to_string(dir.join("phrase")).unwrap(), PHRASE);
    }
    let by_bash: Vec<String> = stdout(&sandbox.bash("hook_owed_refusals s-l '' delivery", &[]))
        .lines()
        .map(str::to_owned)
        .collect();
    let listed: Vec<String> = debtor(&root, "s-l", "", "delivery")
        .owed()
        .iter()
        .map(|p| path_text(p))
        .collect();
    assert_eq!(listed, by_bash);
    assert_eq!(listed.len(), 2);
}

#[test]
fn nothing_is_owed_for_a_call_that_cannot_be_asked_about() {
    let sandbox = Sandbox::new();
    let root = root(&sandbox);
    let owner = debtor(&root, "s-n", "", "delivery");
    assert!(owner.owe("", PHRASE).is_none(), "no id, no debt");
    assert!(
        owner.owe("a/b", PHRASE).is_none(),
        "an id that is not a name"
    );
    assert!(owner.owe("toolu_1", "").is_none(), "no phrase to look for");
}

/// The bash verdict and the program's on one transcript, each on its own copy of the debt.
fn both_verdicts(
    sandbox: &Sandbox,
    lines: &[String],
    call: &str,
) -> ((String, u32), (Verdict, u32)) {
    let root = root(sandbox);
    let transcript = sandbox.path().join(format!("t-{call}.jsonl"));
    std::fs::write(&transcript, lines.join("\n") + "\n").unwrap();
    let bash_owed = debtor(&root, "s-v", "", "bash").owe(call, PHRASE).unwrap();
    let ours_owed = debtor(&root, "s-v", "", "prog").owe(call, PHRASE).unwrap();
    let said = stdout(&sandbox.bash(
        "hook_refusal_verdict \"$1\" \"$2\"",
        &[&path_text(&bash_owed), &path_text(&transcript)],
    ));
    let (word, count) = said.trim_end().split_once(' ').unwrap();
    let ours = refusal::verdict(
        &ours_owed,
        &path_text(&transcript),
        support::claude_code_form(),
    );
    ((word.to_owned(), count.parse().unwrap()), ours)
}

fn word(verdict: Verdict) -> &'static str {
    match verdict {
        Verdict::Arrived => "arrived",
        Verdict::Lost => "lost",
        Verdict::Unknown => "unknown",
    }
}

type Case = (&'static str, Vec<String>, &'static str);

fn refused(call: &'static str, first_line: &str, expected: &'static str) -> Case {
    (
        call,
        vec![result_row(call, &refusal_text(first_line), true)],
        expected,
    )
}

/// The cases `refusal_witness.py` tells apart, each a transcript and the answer it must give: a
/// refusal row whose first sentence is this hook's, another hook's, or the phrase further down.
fn refusal_cases() -> Vec<Case> {
    let first = format!("Read {PHRASE} the rulebook first.");
    vec![
        refused("toolu_arrived", &first, "arrived"),
        refused("toolu_other", "BLOCKED by the gate.", "lost"),
        refused("toolu_body", &format!("BLOCKED.\n{first}"), "lost"),
    ]
}

/// A call that ran, a result for another call, a list-shaped result, a row without the header,
/// and lines that are not records.
fn other_cases() -> Vec<Case> {
    let first = format!("Read {PHRASE} the rulebook first.");
    let listed = json!({"type": "user", "message": {"content": [{"type": "tool_result",
        "tool_use_id": "toolu_list", "is_error": true,
        "content": [{"type": "text", "text": refusal_text(&first)}]}]}});
    let bare = format!("PreToolUse:Bash hook error: {first}");
    let junk = vec!["{not json toolu_junk".to_owned(), "[1,2]".to_owned()];
    vec![
        (
            "toolu_ran",
            vec![result_row("toolu_ran", &first, false)],
            "lost",
        ),
        (
            "toolu_none",
            vec![result_row("toolu_else", &refusal_text(&first), true)],
            "unknown",
        ),
        ("toolu_list", vec![listed.to_string()], "arrived"),
        (
            "toolu_bare",
            vec![result_row("toolu_bare", &bare, true)],
            "arrived",
        ),
        ("toolu_junk", junk, "unknown"),
    ]
}

#[test]
fn the_witness_reads_a_transcript_as_refusal_witness_py_does() {
    let sandbox = Sandbox::new();
    for (call, lines, expected) in refusal_cases().into_iter().chain(other_cases()) {
        let (bash, ours) = both_verdicts(&sandbox, &lines, call);
        assert_eq!(bash.0, expected, "control: bash on {call}");
        assert_eq!((word(ours.0), ours.1), (bash.0.as_str(), bash.1), "{call}");
    }
}

#[test]
fn an_unreadable_transcript_counts_another_unknown_each_time() {
    let sandbox = Sandbox::new();
    let root = root(&sandbox);
    let bash_owed = debtor(&root, "s-u", "", "bash")
        .owe("toolu_u", PHRASE)
        .unwrap();
    let ours_owed = debtor(&root, "s-u", "", "prog")
        .owe("toolu_u", PHRASE)
        .unwrap();
    let missing = path_text(&sandbox.path().join("no-such.jsonl"));
    for round in 1..=3u32 {
        let args = [path_text(&bash_owed), missing.clone()];
        let said =
            stdout(&sandbox.bash("hook_refusal_verdict \"$1\" \"$2\"", &[&args[0], &args[1]]));
        assert_eq!(said.trim_end(), format!("unknown {round}"), "control");
        let ours = refusal::verdict(&ours_owed, &missing, support::claude_code_form());
        assert_eq!(ours, (Verdict::Unknown, round));
    }
}

#[test]
fn a_count_that_is_not_a_number_restarts_and_no_debt_counts_nothing() {
    let sandbox = Sandbox::new();
    let root = root(&sandbox);
    let owed = debtor(&root, "s-c", "", "prog")
        .owe("toolu_c", PHRASE)
        .unwrap();
    std::fs::write(owed.join("unknowns"), "x").unwrap();
    assert_eq!(
        refusal::verdict(&owed, "", support::claude_code_form()),
        (Verdict::Unknown, 1)
    );
    let gone = sandbox.path().join("gone");
    assert_eq!(
        refusal::verdict(&gone, "t.jsonl", support::claude_code_form()),
        (Verdict::Unknown, 0)
    );
}

/// A result further back than the scan reaches is "not looked at", never "lost".
#[test]
fn a_result_beyond_the_scan_is_unknown() {
    let sandbox = Sandbox::new();
    let root = root(&sandbox);
    let owed = debtor(&root, "s-far", "", "prog")
        .owe("toolu_far", PHRASE)
        .unwrap();
    let transcript = sandbox.path().join("far.jsonl");
    let first = format!("Read {PHRASE} it.");
    let filler = format!(
        "{}\n",
        json!({"type": "assistant", "pad": "x".repeat(4000)})
    );
    let text = result_row("toolu_far", &refusal_text(&first), true) + "\n" + &filler.repeat(300);
    std::fs::write(&transcript, text).unwrap();
    assert_eq!(
        refusal::verdict(&owed, &path_text(&transcript), support::claude_code_form()).0,
        Verdict::Unknown
    );
}

#[test]
fn the_header_is_the_one_refusal_provenance_py_writes() {
    let sandbox = Sandbox::new();
    let program = "import sys; sys.path.insert(0, sys.argv[1]); import refusal_provenance as p; \
                   print(p.notice(sys.argv[2], sys.argv[3], sys.argv[4]), end='')";
    for (mechanism, tool) in [
        ("deliver-to-agent", "Read"),
        ("kb-gate", "Bash"),
        ("kb-gate", ""),
    ] {
        let python = stdout(&sandbox.bash(
            "python3 -c \"$1\" \"$_COMMON_DIR\" \"$2\" \"$3\" /h/x.sh",
            &[program, mechanism, tool],
        ));
        assert_eq!(
            refusal::notice(mechanism, tool, "/h/x.sh").unwrap(),
            python,
            "{mechanism} {tool:?}"
        );
    }
    assert!(refusal::notice("no-such", "Read", "/h").is_none());
}

#[test]
fn the_header_is_stepped_over_as_refusal_provenance_py_steps_over_it() {
    let sandbox = Sandbox::new();
    let reader = "import sys; sys.path.insert(0, sys.argv[1]); import refusal_provenance as p; \
                  print(p.carrier(sys.argv[2]), end='')";
    for text in [
        refusal_text("Read was not run yet."),
        "  PreToolUse:Read hook error:   plain first line\nmore".to_owned(),
        "[AI Council hook notice — not Read output]\nno blank line".to_owned(),
        "an ordinary tool error".to_owned(),
    ] {
        let python = stdout(&sandbox.bash(
            "python3 -c \"$1\" \"$_COMMON_DIR\" \"$2\"",
            &[reader, &text],
        ));
        assert_eq!(refusal::carrier(&text), python, "{text:?}");
    }
}

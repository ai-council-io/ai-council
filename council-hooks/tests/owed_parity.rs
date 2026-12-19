//! `council_hooks::owed` against the REAL step 0 of `deliver-to-agent.sh` — `_hook_return_owed`,
//! `_hook_commit_owed` and the loop over `hook_owed_refusals` — read from the commit the script was
//! last whole at (`REFERENCE`), on two identical worlds of debts: one settled by bash, one by the
//! program, and the state they leave compared file by file.

mod support;

use std::collections::BTreeMap;
use std::path::{Path, PathBuf};
use std::process::Command;

use council_hooks::owed::{self, Places};
use council_hooks::refusal::{self, Debtor};
use council_hooks::window;
use serde_json::json;
use support::{stdout, Sandbox};

const REFERENCE: &str = "e51b74dd4d656bf29d3bfb2a6bfe87aaefb0b125";
const PHRASE: &str = "was not run yet — this session is receiving";

/// Step 0 of the bash hook at `REFERENCE`: its two functions and its loop.
fn step_zero() -> String {
    let shown = Command::new("git")
        .args(["-C", env!("CARGO_MANIFEST_DIR"), "show"])
        .arg(format!(
            "{REFERENCE}:scripts/hooks/ai-council-conventions/deliver-to-agent.sh"
        ))
        .output()
        .expect("git runs");
    let script = String::from_utf8(shown.stdout).expect("the script is text");
    let start = script
        .find("_hook_return_owed() {")
        .expect("the return function");
    let looped = script[start..].find("\nfor OWED in ").expect("the loop") + start;
    let end =
        script[looped..].find("\ndone\n").expect("the loop's end") + looped + "\ndone\n".len();
    script[start..end].to_owned()
}

fn result_row(call: &str, text: &str) -> String {
    json!({"type": "user", "message": {"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": call, "is_error": true, "content": text}]}})
    .to_string()
}

/// The reader's transcript: two hand-overs arrived, one lost to another hook, two not recorded.
fn transcript_text() -> String {
    let notice = refusal::notice("deliver-to-agent", "Read", "/h/d.sh").unwrap();
    let ours = format!(
        "PreToolUse:Read hook error: {notice}\n\nRead {PHRASE} 1 deferred item(s) first.\n\nbody"
    );
    let theirs = "PreToolUse:Read hook error: BLOCKED by the knowledge-base gate.";
    [
        result_row("toolu_arrived", &ours),
        result_row("toolu_compacted", &ours),
        result_row("toolu_lost", theirs),
    ]
    .join("\n")
        + "\n"
}

struct World {
    session: String,
    session_dir: PathBuf,
    queue: PathBuf,
    window: PathBuf,
    transcript: String,
}

fn write(path: &Path, text: &str) {
    std::fs::create_dir_all(path.parent().unwrap()).unwrap();
    std::fs::write(path, text).unwrap();
}

fn world(sandbox: &Sandbox, session: &str) -> World {
    let root = PathBuf::from(sandbox.var("AI_COUNCIL_STATE_ROOT"));
    let transcript = sandbox.path().join(format!("{session}.jsonl"));
    std::fs::write(&transcript, transcript_text()).unwrap();
    let transcript = transcript.display().to_string();
    let session_dir = window::agent_dir(&root, session, "").unwrap();
    let window = window::window_dir(&root, session, "", support::claude_code(&transcript)).unwrap();
    let queue = session_dir.join("pending-delivery");
    let world = World {
        session: session.to_owned(),
        session_dir,
        queue,
        window,
        transcript,
    };
    for (call, item) in [
        ("toolu_arrived", "q1"),
        ("toolu_compacted", "q2"),
        ("toolu_lost", "q3"),
        ("toolu_pending", "q4"),
        ("toolu_stale", "q5"),
    ] {
        open_debt(&root, &world, call, item);
    }
    world
}

/// One hand-over, laid out as `deliver-to-agent.sh` lays it out when it prints.
fn open_debt(root: &Path, world: &World, call: &str, item: &str) {
    let debtor = Debtor {
        root,
        session: &world.session,
        agent: "",
        who: "delivery",
    };
    let owed = debtor.owe(call, PHRASE).unwrap();
    lay_material(&owed, &world.session_dir, item);
    let window = if call == "toolu_compacted" {
        world.session_dir.join("window-0-old")
    } else {
        world.window.clone()
    };
    write(&owed.join("window"), &window.display().to_string());
    let marker = world.window.join("rulebook-p");
    write(&owed.join("rulebook"), &marker.display().to_string());
    write(
        &owed.join("rulebook.versions"),
        &format!("conv/a\t3\nconv/{item}\t1\n"),
    );
    if call == "toolu_stale" {
        write(&owed.join("unknowns"), "1");
        std::fs::File::open(owed.join("phrase"))
            .unwrap()
            .set_modified(std::time::SystemTime::UNIX_EPOCH)
            .unwrap();
    }
}

/// The queue item, its ledgers and receipt, and its parked render report.
fn lay_material(owed: &Path, session_dir: &Path, item: &str) {
    let ledgers = owed.join("ledgers");
    write(
        &owed.join("items").join(item),
        &format!("the text of {item}\n"),
    );
    write(
        &ledgers.join(format!(".reg-{item}")),
        "conv/a pending\nconv/b pending\n",
    );
    write(
        &ledgers.join(format!(".kno-{item}")),
        "fqn/a 0123456789abcdef\nfqn/b\n",
    );
    write(&ledgers.join(format!(".rcp-{item}")), "receipt\n");
    write(&owed.join("reports"), &format!("{item}\n"));
    write(
        &session_dir
            .join("render-parked")
            .join(format!("{item}.json")),
        "{\"r\":1}",
    );
}

fn settle_by_bash(sandbox: &Sandbox, world: &World) -> String {
    let script = format!(
        "SESSION_ID=\"$1\"; AGENT_ID=''; WINDOW_TRANSCRIPT=\"$2\"; SESSION_DIR=\"$(hook_session_dir \"$SESSION_ID\")\"; \
         AGENT_DIR=\"$(hook_agent_dir \"$SESSION_ID\" '')\"; QUEUE_DIR=\"$AGENT_DIR/pending-delivery\"; \
         WINDOW_DIR=\"$(hook_window_dir \"$SESSION_ID\" '' \"$WINDOW_TRANSCRIPT\")\"; \
         OWED_UNKNOWN_MAX=2; OWED_PENDING=''; LOST_NOTICE=''\n{}\nprintf 'pending=%s\\nnotice=%s\\n' \"$OWED_PENDING\" \"$LOST_NOTICE\"",
        step_zero()
    );
    stdout(&sandbox.bash(&script, &[&world.session, &world.transcript]))
}

fn settle_by_program(world: &World, root: &Path) -> String {
    let debtor = Debtor {
        root,
        session: &world.session,
        agent: "",
        who: "delivery",
    };
    let places = Places {
        session_dir: &world.session_dir,
        queue: &world.queue,
        window: &world.window,
        transcript: &world.transcript,
        form: support::claude_code_form(),
    };
    let now = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .unwrap()
        .as_secs() as i64;
    let settled = owed::settle_all(&debtor, &places, owed::UNKNOWN_MAX, now);
    let pending = if settled.pending { "1" } else { "" };
    format!(
        "pending={pending}\nnotice={}",
        settled.lost_notice.unwrap_or("")
    )
}

/// Every file under the session, its content with the session's name and the clock taken out.
fn snapshot(world: &World) -> BTreeMap<String, String> {
    let mut files = BTreeMap::new();
    let mut stack = vec![world.session_dir.clone()];
    while let Some(dir) = stack.pop() {
        for entry in std::fs::read_dir(&dir).unwrap().flatten() {
            let path = entry.path();
            if path.is_dir() {
                stack.push(path.clone());
                files.insert(relative(world, &path) + "/", String::new());
                continue;
            }
            let text = std::fs::read_to_string(&path).unwrap_or_default();
            files.insert(
                relative(world, &path),
                clocked(&text.replace(&world.session, "SID")),
            );
        }
    }
    files
}

fn relative(world: &World, path: &Path) -> String {
    path.strip_prefix(&world.session_dir)
        .unwrap()
        .display()
        .to_string()
}

/// Each run of exactly 10 digits read as the clock.
fn clocked(text: &str) -> String {
    let (mut out, mut run) = (String::new(), String::new());
    for c in text.chars().chain(std::iter::once('\0')) {
        if c.is_ascii_digit() {
            run.push(c);
            continue;
        }
        out.push_str(if run.len() == 10 { "NOW" } else { &run });
        run.clear();
        if c != '\0' {
            out.push(c);
        }
    }
    out
}

#[test]
fn debts_are_settled_as_the_bash_hook_settles_them() {
    let sandbox = Sandbox::new();
    let root = PathBuf::from(sandbox.var("AI_COUNCIL_STATE_ROOT"));
    let (bash_world, program_world) = (world(&sandbox, "s-bash"), world(&sandbox, "s-prog"));
    assert_eq!(
        snapshot(&bash_world),
        snapshot(&program_world),
        "control: the same worlds"
    );
    let by_bash = settle_by_bash(&sandbox, &bash_world);
    let by_program = settle_by_program(&program_world, &root);
    assert_eq!(by_program, by_bash.trim_end(), "what is said");
    assert!(
        by_bash.contains("pending=1"),
        "control: one debt is still waiting"
    );
    assert_eq!(
        snapshot(&program_world),
        snapshot(&bash_world),
        "what is left"
    );
}

#[test]
fn an_arrived_hand_over_writes_its_window_s_books() {
    let sandbox = Sandbox::new();
    let root = PathBuf::from(sandbox.var("AI_COUNCIL_STATE_ROOT"));
    let world = world(&sandbox, "s-books");
    settle_by_program(&world, &root);
    let read = |p: PathBuf| std::fs::read_to_string(p).unwrap_or_default();
    let versions = read(world.window.join("rulebook-p.versions"));
    assert_eq!(
        versions, "conv/a\t3\nconv/q1\t1\n",
        "the arrived one's rulebook record"
    );
    let shown = read(world.window.join("knowledge-shown"));
    assert_eq!(
        shown, "fqn/a\nfqn/b\n",
        "only the arrived hand-over's ledger"
    );
    let outbox = world.session_dir.join("render-outbox");
    assert!(outbox.join("q1.json").is_file() && outbox.join("q2.json").is_file());
    for item in ["q3", "q5"] {
        assert!(world.queue.join(item).is_file(), "{item} back in the queue");
        assert!(
            world.queue.join(format!(".reg-{item}")).is_file(),
            "with its ledger"
        );
    }
    assert!(
        !world.queue.join("q4").exists(),
        "the waiting one stays in its debt"
    );
}

/// A confirmed hand-over that carried the rulebook, settled in a window of its own; what it logged
/// about the marker. The debt sits apart from the marker's directory, so a marker that cannot be
/// written fails the marker, not the debt.
fn settle_with_marker(sandbox: &Sandbox, marker: &Path, rulebook: bool) -> Vec<String> {
    let owed = sandbox.path().join(format!(
        "owed-{}",
        marker
            .parent()
            .unwrap()
            .file_name()
            .unwrap()
            .to_string_lossy()
    ));
    let window = sandbox.path().join("window-here");
    write(&owed.join("window"), &window.display().to_string());
    if rulebook {
        write(&owed.join("rulebook"), &marker.display().to_string());
    }
    let places = Places {
        session_dir: sandbox.path(),
        queue: &sandbox.path().join("q"),
        window: &window,
        transcript: "",
        form: support::claude_code_form(),
    };
    let log = owed::commit(&owed, &places, "confirmed", 0, true);
    log.into_iter()
        .filter(|line| line.to_lowercase().contains("marker"))
        .collect()
}

/// A directory the marker cannot be written into, made and opened again around `body`.
fn with_locked(sandbox: &Sandbox, body: impl FnOnce(&Path) -> String) -> String {
    use std::os::unix::fs::PermissionsExt;
    let locked = sandbox.path().join("locked");
    std::fs::create_dir_all(&locked).unwrap();
    std::fs::set_permissions(&locked, std::fs::Permissions::from_mode(0o500)).unwrap();
    let said = body(&locked);
    std::fs::set_permissions(&locked, std::fs::Permissions::from_mode(0o700)).unwrap();
    said
}

/// The marker is the only thing between "the rulebook once" and "the rulebook on every call": a
/// marker that lands says nothing, and a hand-over without the rulebook writes none.
#[test]
fn a_marker_that_lands_is_quiet() {
    let sandbox = Sandbox::new();
    let open = sandbox.path().join("open");
    std::fs::create_dir_all(&open).unwrap();
    assert!(settle_with_marker(&sandbox, &open.join("rulebook-p"), true).is_empty());
    assert!(open.join("rulebook-p").is_file(), "control: it landed");
    let bare = sandbox.path().join("bare");
    std::fs::create_dir_all(&bare).unwrap();
    assert!(settle_with_marker(&sandbox, &bare.join("rulebook-p"), false).is_empty());
    assert!(
        !bare.join("rulebook-p").exists(),
        "a hand-over without the rulebook writes no marker"
    );
}

/// One that cannot be written says so, and what it costs.
#[test]
fn a_missed_marker_is_not_silent() {
    let sandbox = Sandbox::new();
    let said = with_locked(&sandbox, |locked| {
        settle_with_marker(&sandbox, &locked.join("rulebook-p"), true).join("\n")
    });
    assert!(
        said.contains("MARKER NOT WRITTEN"),
        "a failed marker write was swallowed: {said}"
    );
    assert!(
        said.contains("transcript stands in"),
        "the log does not say what bounds the miss: {said}"
    );
    assert!(
        said.contains("every tool call"),
        "the log names the path but not what it costs: {said}"
    );
}

//! `council_hooks::drain` against the REAL steps 2–3 of `deliver-to-agent.sh` — the drain loop, the
//! debt's opening and the heredoc that writes the refusal — read from the commit the script was last
//! whole at (`REFERENCE`): the same queue drained by bash and by the program leaves the same state,
//! and the same hand-over is said in the same words.

mod support;

use std::collections::BTreeMap;
use std::os::unix::fs::PermissionsExt;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};

use council_hooks::drain::{self, Handover};
use council_hooks::refusal::Debtor;
use council_hooks::window;
use serde_json::Value;
use support::{stdout, Sandbox};

const REFERENCE: &str = "e51b74dd4d656bf29d3bfb2a6bfe87aaefb0b125";

fn script() -> String {
    let shown = Command::new("git")
        .args(["-C", env!("CARGO_MANIFEST_DIR"), "show"])
        .arg(format!(
            "{REFERENCE}:scripts/hooks/ai-council-conventions/deliver-to-agent.sh"
        ))
        .output()
        .expect("git runs");
    String::from_utf8(shown.stdout).expect("the script is text")
}

/// From `first` to the column-0 `fi` that closes the block opened by `opener`.
fn block(text: &str, first: &str, opener: &str) -> String {
    let start = text.find(first).expect("the block's start");
    let open = text[start..].find(opener).expect("the block's opener") + start;
    let end = text[open..].find("\nfi\n").expect("the block's end") + open + "\nfi\n".len();
    text[start..end].to_owned()
}

fn heredoc(text: &str) -> String {
    let start =
        text.find("python3 <<'PYEOF'\n").expect("the heredoc") + "python3 <<'PYEOF'\n".len();
    let end = text[start..].find("\nPYEOF\n").expect("its end") + start;
    text[start..end].to_owned()
}

fn write(path: &Path, text: &str) {
    std::fs::create_dir_all(path.parent().unwrap()).unwrap();
    std::fs::write(path, text).unwrap();
}

struct World {
    session: String,
    session_dir: PathBuf,
    queue: PathBuf,
    window: PathBuf,
}

/// A queue with every case the drain tells apart: items with and without ledgers and receipts, an
/// item that cannot be read, a directory, a ledger left in the claim by an earlier run's crash.
fn world(sandbox: &Sandbox, session: &str) -> World {
    let root = PathBuf::from(sandbox.var("AI_COUNCIL_STATE_ROOT"));
    let session_dir = window::agent_dir(&root, session, "").unwrap();
    let window = window::window_dir(&root, session, "", support::claude_code("")).unwrap();
    let queue = session_dir.join("pending-delivery");
    write(&queue.join("a1"), "Rules for a.py\n  [MUST] x\n");
    write(&queue.join("b2"), "Знания о b.py — дом\n");
    write(&queue.join("c3"), "unreadable\n");
    std::fs::set_permissions(queue.join("c3"), std::fs::Permissions::from_mode(0o000)).unwrap();
    std::fs::create_dir_all(queue.join("sub")).unwrap();
    write(&queue.join(".reg-a1"), "conv/a pending\n");
    write(&queue.join(".rcp-a1"), "AI Council: 2 entries about a.py");
    write(&queue.join(".rcp-b2"), "");
    write(&queue.join(".kno-b2"), "fqn/b 0123456789abcdef\n");
    write(&window.join("rulebook-p.versions.new"), "conv/a\t3\n");
    World {
        session: session.to_owned(),
        session_dir,
        queue,
        window,
    }
}

fn bash_drain_and_owe(sandbox: &Sandbox, world: &World) -> String {
    let text = script();
    let drained = block(&text, "QUEUED=0\n", "if [ -d \"$QUEUE_DIR\" ]; then");
    let opened = block(
        &text,
        "OWED_DIR=\"$(hook_owe_refusal",
        "if [ -n \"$OWED_DIR\" ] && [ -d \"$OWED_DIR\" ]; then",
    );
    let set = "SESSION_ID=\"$1\"; AGENT_ID=''; TOOL_USE_ID=toolu_d; DELIVERY_PHRASE='was not run yet — this session is receiving'; \
               AGENT_DIR=\"$(hook_agent_dir \"$SESSION_ID\" '')\"; QUEUE_DIR=\"$AGENT_DIR/pending-delivery\"; WINDOW_DIR=\"$2\"; \
               SCRATCH=$(mktemp); PAYLOAD=$(mktemp); RECEIPTS=$(mktemp); RULES_MARKER=\"$WINDOW_DIR/rulebook-p\"; \
               RULEBOOK_IN_PAYLOAD=1; RULES_VERSIONS=\"$WINDOW_DIR/rulebook-p.versions.new\"";
    let report = "printf 'names=%s\\n' \"$DRAINED_NAMES\"; printf 'payload=%s|\\n' \"$(cat \"$PAYLOAD\"; printf .)\"; \
                  printf 'receipts=%s|\\n' \"$(cat \"$RECEIPTS\"; printf .)\"";
    let full = format!("{set}\n{drained}\n{opened}\n{report}");
    stdout(&sandbox.bash(
        &full,
        &[&world.session, &world.window.display().to_string()],
    ))
}

fn program_drain_and_owe(sandbox: &Sandbox, world: &World) -> String {
    let root = PathBuf::from(sandbox.var("AI_COUNCIL_STATE_ROOT"));
    let claimed = drain::drain(&world.queue).unwrap();
    let names: String = claimed.names.iter().map(|n| format!(" {n}")).collect();
    let said = format!(
        "names={names}\npayload={}.|\nreceipts={}.|\n",
        claimed.payload, claimed.receipts
    );
    let debtor = Debtor {
        root: &root,
        session: &world.session,
        agent: "",
        who: "delivery",
    };
    let owed = debtor.owe("toolu_d", drain::PHRASE).unwrap();
    let marker = world.window.join("rulebook-p");
    let versions = world.window.join("rulebook-p.versions.new");
    claimed.into_debt(
        &owed,
        &world.window,
        Some(drain::RulebookDebt {
            marker: &marker,
            versions: Some(&versions),
            next_page: None,
        }),
    );
    said
}

/// Every file and directory under the session, the session's name taken out of names and contents.
fn snapshot(world: &World) -> BTreeMap<String, String> {
    let mut files = BTreeMap::new();
    let mut stack = vec![world.session_dir.clone()];
    while let Some(dir) = stack.pop() {
        for entry in std::fs::read_dir(&dir).unwrap().flatten() {
            let path = entry.path();
            let name = path
                .strip_prefix(&world.session_dir)
                .unwrap()
                .display()
                .to_string();
            if path.is_dir() {
                stack.push(path);
                files.insert(name + "/", String::new());
            } else {
                let text =
                    std::fs::read_to_string(&path).unwrap_or_else(|_| "<unreadable>".to_owned());
                files.insert(name, text.replace(&world.session, "SID"));
            }
        }
    }
    files
}

#[test]
fn a_queue_is_drained_and_owed_as_the_bash_hook_drains_and_owes_it() {
    let sandbox = Sandbox::new();
    let (bash_world, program_world) = (world(&sandbox, "s-bash"), world(&sandbox, "s-prog"));
    assert_eq!(
        snapshot(&bash_world),
        snapshot(&program_world),
        "control: the same worlds"
    );
    let by_bash = bash_drain_and_owe(&sandbox, &bash_world);
    let by_program = program_drain_and_owe(&sandbox, &program_world);
    assert_eq!(by_program, by_bash, "what was carried");
    assert!(
        by_bash.contains("names= a1 b2\n"),
        "control: two items carried, the unreadable one not"
    );
    let left = snapshot(&program_world);
    assert_eq!(left, snapshot(&bash_world), "what is left");
    assert!(
        left.contains_key("pending-delivery/c3"),
        "the unreadable item stays queued"
    );
    assert!(
        left.contains_key("owed-delivery/toolu_d/ledgers/.rcp-a1"),
        "the receipt travels with its text"
    );
}

#[test]
fn a_claim_dropped_before_its_debt_puts_everything_back() {
    let sandbox = Sandbox::new();
    let world = world(&sandbox, "s-drop");
    let claimed = drain::drain(&world.queue).unwrap();
    assert_eq!(claimed.names, ["a1", "b2"]);
    drop(claimed);
    for item in ["a1", "b2", "c3"] {
        assert!(world.queue.join(item).is_file(), "{item} back in the queue");
    }
    let claims = std::fs::read_dir(&world.queue).unwrap().flatten();
    assert!(claims
        .into_iter()
        .all(|e| !e.file_name().to_string_lossy().starts_with(".claimed-")));
}

/// The heredoc's output for one hand-over, as JSON; `Null` when it printed nothing.
fn by_heredoc(
    sandbox: &Sandbox,
    handover: &Handover,
    lost: &str,
    confirmed: bool,
    receipts: &str,
) -> Value {
    let (payload, receipts_file) = (
        sandbox.path().join("payload"),
        sandbox.path().join("receipts"),
    );
    std::fs::write(&payload, handover.payload).unwrap();
    std::fs::write(&receipts_file, receipts).unwrap();
    let mut child = Command::new("python3")
        .env("PAYLOAD_PATH", &payload)
        .env("TOOL_NAME", handover.tool)
        .env("PARTS", handover.parts)
        .env("RULEBOOK_PROJECT", handover.rulebook_project)
        .env("LOST_NOTICE", lost)
        .env("CONFIRMED", if confirmed { "1" } else { "" })
        .env("RECEIPTS_PATH", &receipts_file)
        .env("HOOK_DIR", support::reference_hook_dir())
        .env("HOOK_SELF", handover.hook_self)
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .spawn()
        .unwrap();
    std::io::Write::write_all(child.stdin.as_mut().unwrap(), heredoc(&script()).as_bytes())
        .unwrap();
    let out = child.wait_with_output().unwrap();
    serde_json::from_slice(&out.stdout).unwrap_or(Value::Null)
}

const LOST: &str =
    "AI Council: the previous delivery was never confirmed in the transcript. Sending it again.";

/// tool, parts, payload, project, lost, confirmed, receipts.
type Said = (
    &'static str,
    &'static str,
    String,
    &'static str,
    &'static str,
    bool,
    &'static str,
);

/// The rulebook, its count with thousands grouped and Cyrillic counted by character.
fn rulebook_hand_over() -> Said {
    let long = format!(
        "Project rules:\n{}\n\n",
        "  [MUST] дом правило\n".repeat(120)
    );
    (
        "Read",
        "the project rulebook in full",
        long,
        "c7b4",
        "",
        true,
        "",
    )
}

/// Items with a correction and receipts, an unnamed tool and parts, a payload of blank lines only.
fn item_hand_overs() -> Vec<Said> {
    let items = "one\n\ntwo\n\n".to_owned();
    vec![
        (
            "Bash",
            "2 deferred item(s)",
            items,
            "",
            LOST,
            false,
            "AI Council: 2 entries\n\n",
        ),
        ("", "", "  x  \n\n".into(), "", "", true, ""),
        (
            "Edit",
            "1 deferred item(s)",
            "\n\n".into(),
            "",
            LOST,
            true,
            "",
        ),
    ]
}

fn compare_said(sandbox: &Sandbox, said: &Said) {
    let (tool, parts, payload, project, lost, confirmed, receipts) = said;
    let handover = Handover {
        tool,
        parts,
        payload,
        rulebook_project: project,
        hook_self: "/h/council-hooks",
    };
    let python = by_heredoc(sandbox, &handover, lost, *confirmed, receipts);
    let Some(reason) = drain::reason(&handover) else {
        assert_eq!(python, Value::Null, "nothing to say for {payload:?}");
        return;
    };
    let lost = Some(*lost).filter(|l| !l.is_empty());
    let operator = drain::operator_line(&handover, lost, *confirmed, receipts);
    let output = &python["hookSpecificOutput"];
    assert_eq!(
        output["permissionDecisionReason"],
        Value::from(reason),
        "{tool} {parts}"
    );
    assert_eq!(
        python["systemMessage"],
        Value::from(operator),
        "{tool} {parts}"
    );
}

#[test]
fn a_hand_over_is_said_in_the_heredoc_s_words() {
    let sandbox = Sandbox::new();
    let mut cases = item_hand_overs();
    cases.push(rulebook_hand_over());
    for said in &cases {
        compare_said(&sandbox, said);
    }
    assert_eq!(
        cases.iter().filter(|c| c.2.trim().is_empty()).count(),
        1,
        "control: one says nothing"
    );
}

/// The race `deliver-to-agent.sh` lost once — `rm -f "$QUEUE_DIR"/*` after the read deleted a file
/// queued between the two — made deterministic: a file queued after the claim is not the drain's,
/// whether the claim then goes into a debt or is dropped.
#[test]
fn a_file_queued_after_the_claim_is_left_for_the_next_drain() {
    let sandbox = Sandbox::new();
    let world = world(&sandbox, "s-late");
    let root = PathBuf::from(sandbox.var("AI_COUNCIL_STATE_ROOT"));
    let claimed = drain::drain(&world.queue).unwrap();
    let latecomer = world.queue.join("zz-latecomer");
    write(&latecomer, "LATE-ITEM");
    let debtor = Debtor {
        root: &root,
        session: &world.session,
        agent: "",
        who: "delivery",
    };
    let owed = debtor.owe("toolu_late", drain::PHRASE).unwrap();
    claimed.into_debt(&owed, &world.window, None);
    assert_eq!(
        std::fs::read_to_string(&latecomer).unwrap(),
        "LATE-ITEM",
        "left for the next drain"
    );
    assert!(
        !world.queue.join("a1").exists(),
        "control: what was claimed went into the debt"
    );
    let again = drain::drain(&world.queue).unwrap();
    assert!(
        again.names.contains(&"zz-latecomer".to_owned()),
        "the next drain carries it"
    );
}

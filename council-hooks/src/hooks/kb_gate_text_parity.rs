//! `kb_gate_text::reason` against the Python it ports: the refusal heredoc of `kb-gate.sh` at the
//! commit below, with the `refusal_provenance.py` beside it, run by `python3` once over every
//! combination of what the text depends on — the tool, the place, the counts the transcript gave,
//! the marker, the pending territory, what the context hook delivered, the addresses — and compared
//! character for character.

use std::fs;
use std::io::Write;
use std::process::{Command, Stdio};

use serde_json::{json, Value};

use super::kb_gate_open::Delivery;
use super::kb_gate_place::Place;
use super::kb_gate_text::{reason, Said};

const REFERENCE: &str = "16a1ad7c";
const HOOK_SELF: &str = "/hooks/kb-gate";
/// The sentences changed since the reference, on purpose. The first named the Python bridge's
/// function that repairs a session, and the bridge is the hook program's own service since HK-3.4.
/// The other two said the person RUNS the waiver: in Codex it is a message the person sends
/// (Codex's window takes no custom slash command), so the text says what waives instead of how it
/// is entered (HK-7.49, part 3).
const SINCE_THE_REFERENCE: &[(&str, &str)] = &[
    (
        "(`mcp-bridge.py::Upstream._reinitialise`)",
        "(`council-hooks mcp-bridge`)",
    ),
    (
        "THEY can run /council-without-kb: it waives this gate for this session only, until a \
         knowledge-base call succeeds again. You cannot run it — the gate reads the user's own \
         command.",
        "THEY waive this gate with /council-without-kb. It waives the gate for this session only, \
         until a knowledge-base call succeeds again. You cannot do it — the gate reads the user's \
         own command.",
    ),
    (
        "if they would rather continue without the base, /council-without-kb.",
        "if they prefer to go on without it, they waive it with /council-without-kb.",
    ),
];

fn show(path: &str) -> String {
    let out = Command::new("git")
        .args(["-C", env!("CARGO_MANIFEST_DIR"), "show"])
        .arg(format!(
            "{REFERENCE}:scripts/hooks/ai-council-conventions/{path}"
        ))
        .output()
        .expect("git runs");
    assert!(out.status.success(), "git show {path} failed");
    String::from_utf8(out.stdout).unwrap()
}

/// The heredoc that builds the refusal.
fn refusal_program() -> String {
    let script = show("kb-gate.sh");
    let at = script
        .find("from refusal_provenance import notice")
        .expect("the refusal heredoc");
    let start = script[..at].rfind("<<'PYEOF'\n").expect("its opening") + "<<'PYEOF'\n".len();
    let end = at + script[at..].find("\nPYEOF").expect("its end");
    script[start..end].to_owned()
}

const PLACES: [(&str, &str); 4] = [
    ("", ""),
    ("services/x", ""),
    ("services/x", "services/x/a.py"),
    ("ui", "ui/ünï.tsx"),
];
/// (transcript read, asked in the window, asked before it).
const COUNTS: [(u8, u8, u8); 7] = [
    (0, 0, 0),
    (1, 0, 0),
    (1, 1, 0),
    (1, 3, 2),
    (1, 0, 2),
    (0, 2, 1),
    (1, 0, 1),
];
/// (window marked, pending left).
const MARKS: [(u8, u8); 3] = [(0, 0), (1, 1), (1, 0)];
const DELIVERIES: [(&str, &str, &str); 8] = [
    ("", "", ""),
    ("inline", "p.py", ""),
    ("queued", "", "12 KB"),
    ("on_its_way", "p.py", ""),
    ("failed", "p.py", "timeout"),
    ("failed", "", ""),
    ("withheld", "", ""),
    ("recent", "p.py", ""),
];
const SENDERS: [(&str, &str, &str); 2] = [
    ("Read", "http to http://h/mcp (registered in x)", "http://h"),
    ("", "", ""),
];

/// Every combination the text reads, as the variables the shell handed the heredoc.
fn combinations() -> Vec<Value> {
    let mut all = Vec::new();
    for (territory, gated) in PLACES {
        for (read, here, before) in COUNTS {
            for (marked, pending) in MARKS {
                for delivery in DELIVERIES {
                    for sender in SENDERS {
                        let mut case = json!({
                            "TERRITORY": territory, "GATED_FILE": gated, "KB_TRANSCRIPT_READ": read.to_string(),
                            "KB_ASKED_IN_WINDOW": here.to_string(), "KB_ASKED_BEFORE": before.to_string(),
                            "KB_WINDOW_MARKED": marked.to_string(), "KB_PENDING_LEFT": pending.to_string(),
                        });
                        extend(&mut case, delivery, sender);
                        all.push(case);
                    }
                }
            }
        }
    }
    all
}

fn extend(
    case: &mut Value,
    (kind, path, detail): (&str, &str, &str),
    (tool, endpoint, api): (&str, &str, &str),
) {
    let more = json!({
        "DELIVERY_KIND": kind, "DELIVERY_PATH": path, "DELIVERY_DETAIL": detail,
        "TOOL_NAME": tool, "MCP_ENDPOINT": endpoint, "HOOKS_API": api,
    });
    for (key, value) in more.as_object().unwrap() {
        case[key] = value.clone();
    }
}

const HARNESS: &str = r#"
import contextlib, io, json, os, sys
code = compile(SOURCE, "refusal", "exec")
for line in sys.stdin:
    for key, value in json.loads(line).items():
        os.environ[key] = value
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        exec(code, {"__name__": "__main__"})
    print(json.dumps(json.loads(out.getvalue())["hookSpecificOutput"]["permissionDecisionReason"]))
"#;

fn reference(cases: &[Value]) -> Vec<String> {
    let dir = std::env::temp_dir().join(format!("kb-gate-text-parity-{}", std::process::id()));
    fs::create_dir_all(&dir).unwrap();
    fs::write(
        dir.join("refusal_provenance.py"),
        show("refusal_provenance.py"),
    )
    .unwrap();
    let out = run_reference(&dir, cases);
    let _ = fs::remove_dir_all(&dir);
    let stderr = String::from_utf8_lossy(&out.stderr);
    assert!(out.status.success(), "the reference failed: {stderr}");
    let lines = String::from_utf8(out.stdout).unwrap();
    lines
        .lines()
        .map(|l| serde_json::from_str::<String>(l).unwrap())
        .map(|text| {
            SINCE_THE_REFERENCE
                .iter()
                .fold(text, |text, (before, after)| text.replace(before, after))
        })
        .collect()
}

fn run_reference(dir: &std::path::Path, cases: &[Value]) -> std::process::Output {
    let program = format!("SOURCE = {:?}\n{HARNESS}", refusal_program());
    let mut child = Command::new("python3")
        .args(["-c", &program])
        .env("HOOK_DIR", dir)
        .env("HOOK_SELF", HOOK_SELF)
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .expect("python3 runs");
    let input: String = cases.iter().map(|c| format!("{c}\n")).collect();
    let mut stdin = child.stdin.take().unwrap();
    let writer = std::thread::spawn(move || stdin.write_all(input.as_bytes()));
    let out = child.wait_with_output().unwrap();
    writer.join().unwrap().unwrap();
    out
}

fn text(case: &Value, key: &str) -> String {
    case[key].as_str().unwrap_or("").to_owned()
}

fn place_of(case: &Value) -> Place {
    let number = |key: &str| text(case, key).parse::<u64>().unwrap_or(0);
    Place {
        territory: text(case, "TERRITORY"),
        gated_file: text(case, "GATED_FILE"),
        transcript: String::new(),
        asked_in_window: number("KB_ASKED_IN_WINDOW"),
        asked_before: number("KB_ASKED_BEFORE"),
        transcript_read: text(case, "KB_TRANSCRIPT_READ") == "1",
    }
}

fn port(case: &Value) -> String {
    let place = place_of(case);
    let delivery = Delivery {
        kind: text(case, "DELIVERY_KIND"),
        item: String::new(),
        path: text(case, "DELIVERY_PATH"),
        detail: text(case, "DELIVERY_DETAIL"),
    };
    let (endpoint, api) = (text(case, "MCP_ENDPOINT"), text(case, "HOOKS_API"));
    let said = Said {
        place: &place,
        delivery: &delivery,
        window_marked: text(case, "KB_WINDOW_MARKED") == "1",
        pending_left: text(case, "KB_PENDING_LEFT") == "1",
        endpoint: &endpoint,
        api: &api,
        help: &crate::gate_reader::of_agent("claude-code").unwrap().help,
    };
    reason(
        &text(case, "TOOL_NAME"),
        &said,
        "mcp__ai-council__",
        HOOK_SELF,
    )
}

#[test]
fn every_refusal_reads_as_the_python_wrote_it() {
    let cases = combinations();
    let want = reference(&cases);
    assert_eq!(want.len(), cases.len(), "the reference answered every case");
    let differ: Vec<String> = cases
        .iter()
        .zip(&want)
        .filter(|(case, want)| port(case) != **want)
        .map(|(case, want)| format!("{case}\n--- reference\n{want}\n--- port\n{}", port(case)))
        .collect();
    assert!(
        differ.is_empty(),
        "{} of {} differ, first:\n{}",
        differ.len(),
        cases.len(),
        differ.first().cloned().unwrap_or_default()
    );
}

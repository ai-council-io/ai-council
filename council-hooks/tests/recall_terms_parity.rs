//! `recall_count` against the engine it ports: the definitions of `recall-trigger.sh`'s embedded
//! Python at bash@e51b74dd (read with `git show`, as `context_parity.rs` reads its reference), run
//! by `python3` on the same transcript lines. Per line both answer the same three things: is it the
//! agent's own words, which identifiers it holds and the key each counts under (or none), and,
//! for a line that is not, the knowledge addresses it carries.
//!
//! The lines are built here, one per rule the engine has, and — with `RECALL_PARITY_CORPUS` naming
//! a directory of transcripts — every line of every `*.jsonl` under it, which is how the port was
//! measured against this machine's real sessions. Without it the corpus half says so and is not
//! run; it never passes on nothing.

use std::io::Write;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};

use council_hooks::recall_count::{branch_words, identifiers, key_of, known_fqns, own_words};
use serde_json::{json, Value};

const REFERENCE: &str = "e51b74dd";
const BRANCH: &str = "feat/delivery-reach";

/// The engine's definitions: its heredoc up to where its settings start to matter.
fn reference_definitions() -> String {
    let crate_dir = env!("CARGO_MANIFEST_DIR");
    let out = Command::new("git")
        .args(["-C", crate_dir, "show"])
        .arg(format!(
            "{REFERENCE}:scripts/hooks/ai-council-conventions/recall-trigger.sh"
        ))
        .output()
        .expect("git runs");
    assert!(
        out.status.success(),
        "git show {REFERENCE} failed: {}",
        String::from_utf8_lossy(&out.stderr)
    );
    let script = String::from_utf8(out.stdout).unwrap();
    let body = script
        .split("<<'PYEOF'")
        .nth(1)
        .and_then(|s| s.split("\nPYEOF").next())
        .expect("the heredoc");
    // Past `KNOWN_FQN`, before the first use of an engine setting; the one state read above it
    // (`read_json(counts_file, {})`) falls back on a file that is not there.
    let cut = body
        .find("\ntry:\n    MET_WINDOW")
        .expect("where the engine starts using its settings");
    body[body.find('\n').unwrap() + 1..cut].to_owned()
}

const HARNESS: &str = r#"
import json, sys
for raw in sys.stdin.buffer:
    raw = raw.rstrip(b"\n")
    try:
        record = json.loads(raw.decode("utf-8", "ignore"))
    except Exception:
        print(json.dumps(["unparsed"])); continue
    if not isinstance(record, dict):
        print(json.dumps(["unparsed"])); continue
    text = own_words(record)
    if not text:
        print(json.dumps(["incoming", [m.group(0) for m in KNOWN_FQN.finditer(raw.decode("utf-8", "ignore"))]])); continue
    keys = []
    for m in IDENT.finditer(text):
        token = m.group(0)
        if is_plural_acronym(token):
            keys.append([token, None]); continue
        key = normalise(token)
        bad = is_furniture(key) or too_short(key) or is_prose_compound(key) or key in BRANCH_WORDS
        keys.append([token, None if bad else key])
    print(json.dumps(["own", keys]))
"#;

/// The reference engine's definitions with the harness after them, ready for lines on stdin.
fn spawn_reference() -> std::process::Child {
    let program = format!("{}\n{HARNESS}", reference_definitions());
    Command::new("python3")
        .args(["-c", &program, "transcript.jsonl"])
        .envs([
            ("RECALL_OFFSET_FILE", "x"),
            ("RECALL_COUNTS_FILE", "x"),
            ("RECALL_SHOWN_FILE", "x"),
        ])
        .env("RECALL_BRANCH", BRANCH)
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .expect("python3 runs")
}

/// The reference's answer for each line, one JSON value per line.
fn reference(lines: &[Vec<u8>]) -> Vec<Value> {
    let mut child = spawn_reference();
    let mut stdin = child.stdin.take().unwrap();
    let input: Vec<u8> = lines
        .iter()
        .flat_map(|l| l.iter().copied().chain([b'\n']))
        .collect();
    let writer = std::thread::spawn(move || stdin.write_all(&input));
    let out = child.wait_with_output().unwrap();
    writer.join().unwrap().unwrap();
    assert!(
        out.status.success(),
        "the reference failed: {}",
        String::from_utf8_lossy(&out.stderr)
    );
    out.stdout
        .split(|b| *b == b'\n')
        .filter(|l| !l.is_empty())
        .map(|l| serde_json::from_slice(l).unwrap())
        .collect()
}

/// UTF-8 with invalid bytes dropped, as `decode("utf-8", "ignore")`.
fn ignoring(raw: &[u8]) -> String {
    raw.utf8_chunks().map(|chunk| chunk.valid()).collect()
}

/// The port's answer for one line, in the reference's shape.
fn port(raw: &[u8], branch: &[String]) -> Value {
    let text = ignoring(raw);
    let Ok(record @ Value::Object(_)) = serde_json::from_str::<Value>(&text) else {
        return json!(["unparsed"]);
    };
    let words = own_words(&record);
    if words.is_empty() {
        return json!(["incoming", known_fqns(&text)]);
    }
    let keys: Vec<Value> = identifiers(&words)
        .into_iter()
        .map(|token| json!([token, key_of(token, branch)]))
        .collect();
    json!(["own", keys])
}

fn compare(lines: &[Vec<u8>]) -> (usize, Vec<String>) {
    let expected = reference(lines);
    assert_eq!(
        expected.len(),
        lines.len(),
        "the reference answered every line"
    );
    let branch = branch_words(BRANCH);
    let differ: Vec<String> = lines
        .iter()
        .zip(&expected)
        .filter_map(|(line, want)| {
            let got = port(line, &branch);
            (got != *want).then(|| {
                format!(
                    "line {:.160}\n  reference {want:.300}\n  port      {got:.300}",
                    ignoring(line)
                )
            })
        })
        .collect();
    (lines.len(), differ)
}

fn said(text: &str, kind: &str) -> Vec<u8> {
    json!({"type": "assistant", "message": {"content": [{"type": kind, kind: text}]}})
        .to_string()
        .into_bytes()
}

fn built_lines() -> Vec<Vec<u8>> {
    let texts = [
        "AM-11.3 AM-6.1 ADR-078-x ADR-078. T-12 AF-1 ADR-078x MAPS_TO NOT_FOUND rag_service graph-service",
        "getOIDCToken OIDCLoginProtocol DefaultKeyManager ABc IDs UUIDs TODOs CLAUDE Fixed GitHub",
        "agent-job-worker one-shot read-only a-b-c-d-e foo-bar-Baz foo_x-bar delivery-reach feat",
        "привет_мир fooБар Бар_foo my_keyБ Жsnake_case getTokenЖ ЖDefaultKeyManager snake_case_x __init__ x_ _x a1B aB1c 1AbC A1B MAX_RETRIES2 ADR-",
        "knowledge/note/9f3bb68ce51b44d8 said in own words does not count as met",
    ];
    let mut lines: Vec<Vec<u8>> = texts.iter().map(|t| said(t, "text")).collect();
    lines.push(said("thinking_counts_too DefaultKeyManager", "thinking"));
    lines.push(json!({"type": "assistant", "message": {"content": [{"type": "thinking", "thinking": ""}, {"type": "thinking", "thinking": ""}]}}).to_string().into_bytes());
    lines.push(json!({"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Bash"}]}}).to_string().into_bytes());
    lines.push(json!({"type": "user", "message": {"content": [{"type": "tool_result", "content": "knowledge/decision/adr-061-x knowledge/note/abc"}]}}).to_string().into_bytes());
    lines.push(b"{\"type\":\"assistant\",\"message\":{\"content\":[{\"type\":\"text\",\"text\":\"bad\xff_byte tool_x\"}]}}".to_vec());
    lines.push(b"not json".to_vec());
    lines.push(b"[1, 2]".to_vec());
    lines
}

#[test]
fn every_rule_answers_as_the_engine_it_ports() {
    let (_, differ) = compare(&built_lines());
    assert!(
        differ.is_empty(),
        "{} line(s) differ:\n{}",
        differ.len(),
        differ.join("\n")
    );
}

fn corpus_lines(root: &Path) -> Vec<Vec<u8>> {
    let mut files: Vec<PathBuf> = Vec::new();
    let mut stack = vec![root.to_path_buf()];
    while let Some(dir) = stack.pop() {
        for entry in std::fs::read_dir(&dir).into_iter().flatten().flatten() {
            let path = entry.path();
            if path.is_dir() {
                stack.push(path);
            } else if path.extension().is_some_and(|e| e == "jsonl") {
                files.push(path);
            }
        }
    }
    files.sort();
    files
        .iter()
        .flat_map(|f| {
            std::fs::read(f)
                .unwrap_or_default()
                .split(|b| *b == b'\n')
                .filter(|l| !l.is_empty())
                .map(<[u8]>::to_vec)
                .collect::<Vec<_>>()
        })
        .collect()
}

#[test]
fn a_real_corpus_answers_as_the_engine_it_ports() {
    let Some(root) = std::env::var_os("RECALL_PARITY_CORPUS") else {
        eprintln!("RECALL_PARITY_CORPUS is not set: the port is NOT compared with real transcripts on this run");
        return;
    };
    let lines = corpus_lines(Path::new(&root));
    assert!(
        !lines.is_empty(),
        "the corpus at {root:?} holds no transcript line"
    );
    let (total, differ) = compare(&lines);
    eprintln!("corpus: {total} lines, {} different", differ.len());
    assert!(
        differ.is_empty(),
        "{} of {total} line(s) differ, first:\n{}",
        differ.len(),
        differ
            .iter()
            .take(5)
            .cloned()
            .collect::<Vec<_>>()
            .join("\n")
    );
}

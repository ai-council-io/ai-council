//! `kb_waiver` and `agent_tools` against the Python they port — `kb_gate_waiver.py` and
//! `agent_tools.py` at the commit below, read with `git show` and run by `python3` as `kb-gate.sh`
//! ran them. The waiver answers waived or not (the script's exit 0 against anything else); the
//! tools verdict is its two printed fields.
//!
//! The transcripts are the cases in `tests/fixtures/kb_gate/`, one per rule, and — with `KB_PARITY_CORPUS` naming a directory
//! of transcripts — every one of them, and each subagent transcript under `KB_PARITY_AGENTS`.
//! Without them the corpus halves say so.

use std::fs;
use std::path::{Path, PathBuf};
use std::process::Command;

use council_hooks::agent_tools::{verdict, Subagent};
use council_hooks::env::Env;
use council_hooks::kb_waiver::waived;
use serde_json::Value;

const REFERENCE: &str = "16a1ad7c";
const KB_TOOLS: &str = "list_knowledge|get_knowledge|brief_me_on|list_conventions|ask_question";

fn script(name: &str) -> String {
    let out = Command::new("git")
        .args(["-C", env!("CARGO_MANIFEST_DIR"), "show"])
        .arg(format!(
            "{REFERENCE}:scripts/hooks/ai-council-conventions/{name}"
        ))
        .output()
        .expect("git runs");
    assert!(out.status.success(), "git show {REFERENCE}:{name} failed");
    String::from_utf8(out.stdout).unwrap()
}

fn scratch(name: &str) -> PathBuf {
    static NEXT: std::sync::atomic::AtomicUsize = std::sync::atomic::AtomicUsize::new(0);
    let n = NEXT.fetch_add(1, std::sync::atomic::Ordering::SeqCst);
    let dir = std::env::temp_dir().join(format!(
        "kb-helpers-parity-{}-{n}-{name}",
        std::process::id()
    ));
    let _ = fs::remove_dir_all(&dir);
    fs::create_dir_all(&dir).unwrap();
    dir
}

fn lines(records: &[Value]) -> String {
    records.iter().map(|r| format!("{r}\n")).collect()
}

/// The cases of a fixture file under `tests/fixtures/kb_gate/` — built by hand, one per rule.
fn cases(name: &str) -> Vec<Value> {
    let path = Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("tests/fixtures/kb_gate")
        .join(name);
    serde_json::from_str(&fs::read_to_string(&path).unwrap()).expect("the cases parse")
}

fn records(case: &Value) -> Vec<Value> {
    case["records"].as_array().cloned().unwrap_or_default()
}

fn reference_waived(source: &str, transcript: &Path) -> bool {
    let out = Command::new("python3")
        .args(["-c", source])
        .arg(transcript)
        .arg(KB_TOOLS)
        .output()
        .expect("python3 runs");
    out.status.code() == Some(0)
}

fn port_waived(transcript: &Path) -> bool {
    let tools: Vec<&str> = KB_TOOLS.split('|').collect();
    waived(transcript, &tools)
}

#[test]
fn every_waiver_case_answers_as_the_python_it_ports() {
    let source = script("kb_gate_waiver.py");
    let dir = scratch("waiver");
    let mut differ = Vec::new();
    for case in cases("waiver_cases.json") {
        let (name, path) = (case["name"].as_str().unwrap_or(""), dir.join("t.jsonl"));
        fs::write(&path, lines(&records(&case))).unwrap();
        let (want, got) = (reference_waived(&source, &path), port_waived(&path));
        if want != got {
            differ.push(format!("{name}: reference {want}, port {got}"));
        }
    }
    let _ = fs::remove_dir_all(&dir);
    assert!(
        differ.is_empty(),
        "{} case(s) differ:\n{}",
        differ.len(),
        differ.join("\n")
    );
}

/// The transcripts of a corpus directory: its files, and the files one level inside its folders.
fn corpus_files(var: &str) -> Option<Vec<PathBuf>> {
    let root = std::env::var_os(var)?;
    let mut files = Vec::new();
    for entry in fs::read_dir(&root).into_iter().flatten().flatten() {
        let path = entry.path();
        if path.is_dir() {
            files.extend(
                fs::read_dir(&path)
                    .into_iter()
                    .flatten()
                    .flatten()
                    .map(|e| e.path())
                    .filter(|p| p.is_file()),
            );
        } else {
            files.push(path);
        }
    }
    files.sort();
    Some(files)
}

#[test]
fn a_real_corpus_is_waived_as_the_python_waives_it() {
    let Some(files) = corpus_files("KB_PARITY_CORPUS") else {
        eprintln!("KB_PARITY_CORPUS is not set: the waiver is NOT compared on real transcripts on this run");
        return;
    };
    let source = script("kb_gate_waiver.py");
    let differ: Vec<String> = files
        .iter()
        .filter(|f| reference_waived(&source, f) != port_waived(f))
        .map(|f| format!("{f:?}"))
        .collect();
    eprintln!(
        "waiver corpus: {} transcripts, {} different",
        files.len(),
        differ.len()
    );
    assert!(
        differ.is_empty(),
        "{} differ:\n{}",
        differ.len(),
        differ.join("\n")
    );
}

// ---------------------------------------------------------------------------------------------
// agent_tools
// ---------------------------------------------------------------------------------------------

fn reference_tools(source: &str, root: &Path, transcript: &str, agent_type: &str) -> String {
    let out = Command::new("python3")
        .args([
            "-c",
            source,
            transcript,
            agent_type,
            &root.join("work/proj").to_string_lossy(),
            KB_TOOLS,
        ])
        .env_clear()
        .env("PATH", std::env::var("PATH").unwrap_or_default())
        .env("HOME", root.join("home"))
        .current_dir(root)
        .output()
        .expect("python3 runs");
    String::from_utf8(out.stdout)
        .unwrap()
        .trim_end_matches('\n')
        .to_owned()
}

fn port_tools(root: &Path, transcript: &str, agent_type: &str) -> String {
    let home = root.join("home").to_string_lossy().into_owned();
    let env = Env::from_pairs([("HOME", home.as_str())]);
    let project = root.join("work/proj").to_string_lossy().into_owned();
    let agent = Subagent {
        env: &env,
        transcript,
        agent_type,
        project_dir: &project,
        cwd: root,
    };
    let (answer, why) = verdict(&agent, KB_TOOLS);
    format!("{answer}\x1f{why}")
}

/// A case's definitions under the root and its transcript beside them; no records, no transcript.
fn lay_out(root: &Path, case: &Value) -> String {
    fs::create_dir_all(root.join("home")).unwrap();
    fs::create_dir_all(root.join("work/proj")).unwrap();
    for pair in case["files"].as_array().into_iter().flatten() {
        let file = root.join(pair[0].as_str().unwrap());
        fs::create_dir_all(file.parent().unwrap()).unwrap();
        fs::write(file, pair[1].as_str().unwrap()).unwrap();
    }
    if records(case).is_empty() {
        return String::new();
    }
    let transcript = root.join("agent.jsonl");
    fs::write(&transcript, lines(&records(case))).unwrap();
    transcript.to_string_lossy().into_owned()
}

#[test]
fn every_tools_case_answers_as_the_python_it_ports() {
    let source = script("agent_tools.py");
    let mut differ = Vec::new();
    for case in cases("tools_cases.json") {
        let root = scratch("tools");
        let transcript = lay_out(&root, &case);
        let agent_type = case["agent_type"].as_str().unwrap_or("");
        let want = reference_tools(&source, &root, &transcript, agent_type);
        let got = port_tools(&root, &transcript, agent_type);
        if want != got {
            differ.push(format!(
                "{}\n  reference {want:?}\n  port      {got:?}",
                case["name"]
            ));
        }
        let _ = fs::remove_dir_all(&root);
    }
    assert!(
        differ.is_empty(),
        "{} case(s) differ:\n{}",
        differ.len(),
        differ.join("\n")
    );
}

/// Each subagent transcript, read with no agent type (its definition unknown) from an empty home.
fn subagents_differing(files: &[PathBuf]) -> Vec<String> {
    let source = script("agent_tools.py");
    let root = scratch("agents");
    fs::create_dir_all(root.join("home")).unwrap();
    fs::create_dir_all(root.join("work/proj")).unwrap();
    let mut differ = Vec::new();
    for file in files {
        let path = file.to_string_lossy();
        let want = reference_tools(&source, &root, &path, "");
        let got = port_tools(&root, &path, "");
        if want != got {
            differ.push(format!("{path}\n  reference {want:?}\n  port      {got:?}"));
        }
    }
    let _ = fs::remove_dir_all(&root);
    differ
}

#[test]
fn real_subagent_transcripts_answer_as_the_python_does() {
    let Some(files) = corpus_files("KB_PARITY_AGENTS") else {
        eprintln!("KB_PARITY_AGENTS is not set: the tools verdict is NOT compared on real subagents on this run");
        return;
    };
    let differ = subagents_differing(&files);
    eprintln!(
        "agents corpus: {} transcripts, {} different",
        files.len(),
        differ.len()
    );
    assert!(
        differ.is_empty(),
        "{} differ, first:\n{}",
        differ.len(),
        differ
            .iter()
            .take(5)
            .cloned()
            .collect::<Vec<_>>()
            .join("\n")
    );
}

//! `recall_state::read` against the engine it ports: the whole embedded Python of
//! `recall-trigger.sh` at bash@e51b74dd (read with `git show`), run by `python3` over the same
//! transcript as it grows, each side with a state directory of its own. Between steps the shell's
//! part is played identically on both sides — the first candidate shown, the second tried at the
//! current turn — so the files the engine reads back hold the same facts.
//!
//! Each step compares the engine's three lines: candidates `key:uses:spelling`, the entries met
//! inside the window, the current turn. The steps walk every road the state has: growth, a term
//! shown and one stepped aside, meetings and their window, a compaction boundary, a new code
//! version, a file replaced by a larger one (only the anchor sees it), one that shrank, and a
//! key the agent spelled two ways.

use std::fs::{self, OpenOptions};
use std::io::Write;
use std::path::Path;
use std::process::Command;

use council_hooks::adapters::claude_transcripts::CLAUDE_CODE;
use council_hooks::recall_count::{branch_words, own_words};
use council_hooks::recall_state::{read, Files, Reading, Settings};
use serde_json::json;

const REFERENCE: &str = "e51b74dd";
const PROJECT: &str = "p-1";
const BRANCH: &str = "feat/delivery-reach";
const THRESHOLD: u64 = 3;
const MET_WINDOW: i64 = 4;

fn engine() -> String {
    let out = Command::new("git")
        .args(["-C", env!("CARGO_MANIFEST_DIR"), "show"])
        .arg(format!(
            "{REFERENCE}:scripts/hooks/ai-council-conventions/recall-trigger.sh"
        ))
        .output()
        .expect("git runs");
    assert!(out.status.success(), "git show {REFERENCE} failed");
    let script = String::from_utf8(out.stdout).unwrap();
    let body = script
        .split("<<'PYEOF'")
        .nth(1)
        .and_then(|s| s.split("\nPYEOF").next())
        .expect("the heredoc");
    body[body.find('\n').unwrap() + 1..].to_owned()
}

/// The reference's three lines for one step.
fn reference(engine: &str, transcript: &Path, dir: &Path, version: &str) -> Vec<String> {
    reference_run(engine, transcript, dir, (version, THRESHOLD, MET_WINDOW))
}

fn reference_with(
    engine: &str,
    transcript: &Path,
    dir: &Path,
    threshold: u64,
    window: i64,
) -> Vec<String> {
    reference_run(engine, transcript, dir, ("v", threshold, window))
}

fn reference_run(
    engine: &str,
    transcript: &Path,
    dir: &Path,
    (version, threshold, window): (&str, u64, i64),
) -> Vec<String> {
    let files = Files::of(dir, PROJECT);
    let out = Command::new("python3")
        .args(["-c", engine])
        .arg(transcript)
        .env("RECALL_OFFSET_FILE", &files.offset)
        .env("RECALL_COUNTS_FILE", &files.counts)
        .env("RECALL_SHOWN_FILE", &files.shown)
        .env("RECALL_MET_FILE", &files.met)
        .env("RECALL_TRIED_FILE", &files.tried)
        .env("RECALL_POS_FILE", &files.pos)
        .env("RECALL_THRESHOLD", threshold.to_string())
        .env("RECALL_MET_WINDOW", window.to_string())
        .env("RECALL_CODE_VERSION", version)
        .env("RECALL_BRANCH", BRANCH)
        .output()
        .expect("python3 runs");
    assert!(
        out.status.success(),
        "the reference failed: {}",
        String::from_utf8_lossy(&out.stderr)
    );
    String::from_utf8(out.stdout)
        .unwrap()
        .lines()
        .map(str::to_owned)
        .collect()
}

fn lines_of(reading: &Reading) -> Vec<String> {
    let candidates: Vec<String> = reading
        .candidates
        .iter()
        .map(|c| format!("{}:{}:{}", c.key, c.uses, c.spelling))
        .collect();
    vec![
        candidates.join("\t"),
        reading.recent.join("\t"),
        reading.turn.to_string(),
    ]
}

fn port(transcript: &Path, dir: &Path, version: &str) -> Vec<String> {
    let settings = claude_code_settings(THRESHOLD, MET_WINDOW, version);
    lines_of(&read(transcript, &Files::of(dir, PROJECT), &settings).expect("the transcript reads"))
}

/// The engine's settings on Claude Code's record, the form the reference engine reads.
fn claude_code_settings(threshold: u64, met_window: i64, version: &str) -> Settings {
    Settings {
        threshold,
        met_window,
        version: version.to_owned(),
        branch: branch_words(BRANCH),
        compaction: CLAUDE_CODE.compaction,
        own_words,
    }
}

/// What the shell does after its queries: the first candidate shown, the second tried.
fn play_the_shell(answer: &[String], dir: &Path) {
    let files = Files::of(dir, PROJECT);
    let pairs: Vec<&str> = answer[0].split('\t').filter(|p| !p.is_empty()).collect();
    let append = |path: &Path, text: String| {
        OpenOptions::new()
            .create(true)
            .append(true)
            .open(path)
            .unwrap()
            .write_all(text.as_bytes())
            .unwrap();
    };
    if let Some(first) = pairs.first() {
        append(
            &files.shown,
            format!("{}\n", first.split(':').next().unwrap()),
        );
    }
    if let Some(second) = pairs.get(1) {
        let mut parts = second.split(':');
        let (key, uses) = (parts.next().unwrap(), parts.next().unwrap());
        append(&files.tried, format!("{key}\t{}\t{uses}\n", answer[2]));
    }
}

fn said(text: &str) -> String {
    json!({"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}})
        .to_string()
        + "\n"
}

fn heard(text: &str) -> String {
    json!({"type": "user", "message": {"content": [{"type": "tool_result", "content": text}]}})
        .to_string()
        + "\n"
}

const BOUNDARY: &str = "{\"type\":\"system\",\"subtype\":\"compact_boundary\",\"content\":\"Conversation compacted\"}\n";

/// The steps: `said` (the agent's words), `heard` (handed to it), `boundary` (a compaction, then
/// the summary heard), `whole` (the file replaced by the words), each text repeated, and the code
/// version of the run.
const STEPS: &[(&str, &str, usize, &str)] = &[
    (
        "said",
        "delivery_reach pattern_bindings DefaultKeyManager AM-6.1 provisional_until",
        3,
        "v1",
    ),
    ("said", "pattern_bindings rebind_knowledge", 1, "v1"),
    (
        "said",
        "rebind_knowledge rebind_knowledge DefaultKeyManager",
        1,
        "v1",
    ),
    (
        "heard",
        "knowledge/note/9f3bb68ce51b44d8 and knowledge/decision/adr-061-x",
        1,
        "v1",
    ),
    ("said", "hook_events hook_events hook_events", 1, "v1"),
    (
        "said",
        "buildIndex BuildIndex BuildIndex BuildIndex BuildIndex BuildIndex",
        1,
        "v1",
    ),
    ("said", "", 0, "v1"),
    ("said", "session_started", 5, "v1"),
    ("boundary", "summary names knowledge/note/abcdef12", 1, "v1"),
    (
        "said",
        "pattern_bindings pattern_bindings pattern_bindings provisional_until",
        1,
        "v1",
    ),
    ("said", "delivery_reach rebind_knowledge", 1, "v2"),
    (
        "whole",
        "other_subject other_subject other_subject other_subject",
        40,
        "v2",
    ),
    ("whole", "tiny_term tiny_term tiny_term", 1, "v2"),
    ("said", "tiny_term", 1, ""),
];

/// A step's text, `!`-prefixed when it replaces the file.
fn step_text(kind: &str, text: &str, times: usize) -> String {
    match kind {
        "said" => said(text).repeat(times),
        "heard" => heard(text).repeat(times),
        "boundary" => BOUNDARY.to_owned() + &heard(text),
        _ => format!("!{}", said(text).repeat(times)),
    }
}

fn steps() -> Vec<(String, &'static str)> {
    STEPS
        .iter()
        .map(|(kind, text, times, version)| (step_text(kind, text, *times), *version))
        .collect()
}

#[test]
fn the_state_answers_as_the_engine_it_ports_on_every_step() {
    let engine = engine();
    let root = tempfile_dir();
    let (transcript, ours, theirs) = (
        root.join("t.jsonl"),
        root.join("port"),
        root.join("reference"),
    );
    fs::create_dir_all(&ours).unwrap();
    fs::create_dir_all(&theirs).unwrap();
    fs::write(&transcript, "").unwrap();
    for (n, (text, version)) in steps().into_iter().enumerate() {
        match text.strip_prefix('!') {
            Some(whole) => fs::write(&transcript, whole).unwrap(),
            None => OpenOptions::new()
                .append(true)
                .open(&transcript)
                .unwrap()
                .write_all(text.as_bytes())
                .unwrap(),
        }
        let want = reference(&engine, &transcript, &theirs, version);
        let got = port(&transcript, &ours, version);
        assert_eq!(
            got, want,
            "step {n} (version {version:?}): the port's three lines differ from the engine's"
        );
        play_the_shell(&want, &theirs);
        play_the_shell(&got, &ours);
    }
}

/// A directory of this call's own: the tests run side by side in one process.
fn tempfile_dir() -> std::path::PathBuf {
    static NEXT: std::sync::atomic::AtomicUsize = std::sync::atomic::AtomicUsize::new(0);
    let n = NEXT.fetch_add(1, std::sync::atomic::Ordering::SeqCst);
    let dir = std::env::temp_dir().join(format!("recall-state-parity-{}-{n}", std::process::id()));
    let _ = fs::remove_dir_all(&dir);
    fs::create_dir_all(&dir).unwrap();
    dir
}

/// Each transcript of `RECALL_PARITY_CORPUS`, appended in five parts as a session grows, with the
/// hook's own threshold and window (5 and 50): the three lines must agree after every part.
#[test]
fn a_real_corpus_grows_as_the_engine_reads_it() {
    let Some(root) = std::env::var_os("RECALL_PARITY_CORPUS") else {
        eprintln!("RECALL_PARITY_CORPUS is not set: the state is NOT compared on real transcripts on this run");
        return;
    };
    let engine = engine();
    let mut files: Vec<_> = fs::read_dir(&root)
        .unwrap()
        .flatten()
        .map(|e| e.path())
        .collect();
    files.sort();
    assert!(
        !files.is_empty(),
        "the corpus at {root:?} holds no transcript"
    );
    let mut steps = 0;
    for file in &files {
        steps += grow(&engine, &fs::read(file).unwrap(), file);
    }
    eprintln!(
        "corpus: {} transcripts, {steps} steps, all alike",
        files.len()
    );
}

fn grow(engine: &str, bytes: &[u8], name: &Path) -> usize {
    let root = tempfile_dir().join(name.file_name().unwrap());
    let (transcript, ours, theirs) = (
        root.join("t.jsonl"),
        root.join("port"),
        root.join("reference"),
    );
    fs::create_dir_all(&ours).unwrap();
    fs::create_dir_all(&theirs).unwrap();
    let lines: Vec<&[u8]> = bytes.split_inclusive(|b| *b == b'\n').collect();
    let part = lines.len().div_ceil(5).max(1);
    let mut file = fs::File::create(&transcript).unwrap();
    for (n, chunk) in lines.chunks(part).enumerate() {
        file.write_all(&chunk.concat()).unwrap();
        file.flush().unwrap();
        let want = reference_with(engine, &transcript, &theirs, 5, 50);
        let settings = claude_code_settings(5, 50, "v");
        let got = lines_of(&read(&transcript, &Files::of(&ours, PROJECT), &settings).unwrap());
        assert_eq!(
            got, want,
            "{name:?} part {n}: the port's three lines differ from the engine's"
        );
        play_the_shell(&want, &theirs);
        play_the_shell(&got, &ours);
    }
    lines.chunks(part).count()
}

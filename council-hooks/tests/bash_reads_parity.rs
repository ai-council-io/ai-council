//! `bash_reads::reads` against the decision it ports: `_bash_reads`, the Python embedded in
//! `kb-gate.sh` at the commit below (read with `git show`), run by `python3` on the same commands.
//! Per command both answer the same: not a read of the project (the reference's exit 1), or the
//! operand lines it prints (`+<operand>` or `*`). Git classification deliberately diverges
//! from the Python reference and is covered by `kb_gate_from_a_subdirectory`.
//!
//! The commands are built here, one per rule, and — with `KB_PARITY_CORPUS` naming a directory of
//! transcripts — the Bash commands outside the Git classifier. Without it the corpus half says so.

use std::io::Write;
use std::path::Path;
use std::process::{Command, Stdio};

use council_hooks::bash_reads::reads;
use serde_json::{json, Value};

const REFERENCE: &str = "16a1ad7c";
const PROJECT: &str = "/w/proj";

fn reference_source() -> String {
    let out = Command::new("git")
        .args(["-C", env!("CARGO_MANIFEST_DIR"), "show"])
        .arg(format!(
            "{REFERENCE}:scripts/hooks/ai-council-conventions/kb-gate.sh"
        ))
        .output()
        .expect("git runs");
    assert!(out.status.success(), "git show {REFERENCE} failed");
    let script = String::from_utf8(out.stdout).unwrap();
    let from = script.find("_bash_reads() {").expect("the function");
    let body = script[from..]
        .split("<<'PYEOF'")
        .nth(1)
        .and_then(|s| s.split("\nPYEOF").next())
        .expect("its heredoc");
    body[body.find('\n').unwrap() + 1..].to_owned()
}

/// Runs the reference once per command: compiled once, executed in fresh globals each time.
const HARNESS: &str = r#"
import contextlib, io, json, os, sys
code = compile(SOURCE, "bash_reads", "exec")
for line in sys.stdin:
    command = json.loads(line)
    sys.argv = ["x", json.dumps({"tool_input": {"command": command}})]
    out = io.StringIO()
    status = 0
    with contextlib.redirect_stdout(out):
        try:
            exec(code, {"__name__": "__main__"})
        except SystemExit as stop:
            status = stop.code or 0
    print(json.dumps(None if status == 1 else out.getvalue().rstrip("\n").split("\n")))
"#;

fn reference(commands: &[String]) -> Vec<Value> {
    let program = format!("SOURCE = {:?}\n{HARNESS}", reference_source());
    let mut child = Command::new("python3")
        .args(["-c", &program])
        .env("PROJECT_DIR", PROJECT)
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .expect("python3 runs");
    let mut stdin = child.stdin.take().unwrap();
    let input: String = commands
        .iter()
        .map(|c| format!("{}\n", Value::from(c.as_str())))
        .collect();
    let writer = std::thread::spawn(move || stdin.write_all(input.as_bytes()));
    let out = child.wait_with_output().unwrap();
    writer.join().unwrap().unwrap();
    assert!(
        out.status.success(),
        "the reference failed: {}",
        String::from_utf8_lossy(&out.stderr)
    );
    String::from_utf8(out.stdout)
        .unwrap()
        .lines()
        .map(|l| serde_json::from_str(l).unwrap())
        .collect()
}

fn differing(commands: &[String]) -> Vec<String> {
    let expected = reference(commands);
    assert_eq!(
        expected.len(),
        commands.len(),
        "the reference answered every command"
    );
    commands
        .iter()
        .zip(&expected)
        .filter_map(|(command, want)| {
            // The reference PRINTS its operands one a line, so an operand holding a newline (an escaped
            // line break) reaches its reader as two lines, and `$(…)` drops the trailing ones;
            // compared the way that reader sees it.
            let got = json!(reads(command, PROJECT).map(|lines| lines
                .join("\n")
                .trim_end_matches('\n')
                .split('\n')
                .map(str::to_owned)
                .collect::<Vec<_>>()));
            (got != *want)
                .then(|| format!("{command:.200?}\n  reference {want}\n  port      {got}"))
        })
        .collect()
}

const BUILT: &[&str] = &[
    "grep -rn foo services/",
    "cd svc\ngrep -rn foo .",
    "pytest | tail -5",
    "docker logs x --tail 20 | grep -i 'expired session'",
    "wc -c < \"$S/notes.md\"",
    "for f in *.py; do cat $f; done",
    "for f in /tmp/*.log; do cat $f; done",
    "grep -rn foo",
    "sudo timeout 30 cat /w/proj/a.py",
    "cat /etc/hosts",
    "tail -n 100 log.txt",
    "find . -name '*.py'",
    "find /tmp -delete",
    "tree",
    "sed -n 1,80p x.py",
    "awk '{print $1}'",
    "grep -n \"a\\|b\" svc/x.py",
    "echo 'unbalanced ; grep x y",
    "cat ~/notes",
    "xargs -0 grep foo",
    "ls -la && cat README.md || head -5 x",
    "python3 -c \"print(open('x').read())\"",
    "env A=1 grep foo src/",
    "cat \"a b.py\" 'c d.py'",
    "grep x \\\n  src/a.py",
    "rg -n 'q' /w/proj",
    "rg -n 'q' /w/projectx",
];

#[test]
fn every_rule_answers_as_the_decision_it_ports() {
    let commands: Vec<String> = BUILT.iter().map(|c| (*c).to_owned()).collect();
    let differ = differing(&commands);
    assert!(
        differ.is_empty(),
        "{} command(s) differ:\n{}",
        differ.len(),
        differ.join("\n")
    );
}

/// Bash commands under `root` that still use the ported classification rules.
fn corpus(root: &Path) -> Vec<String> {
    let mut commands = Vec::new();
    for entry in std::fs::read_dir(root).into_iter().flatten().flatten() {
        let text = std::fs::read(entry.path()).unwrap_or_default();
        for line in text.split(|b| *b == b'\n') {
            let Ok(record) = serde_json::from_slice::<Value>(line) else {
                continue;
            };
            let Some(blocks) = record.pointer("/message/content").and_then(Value::as_array) else {
                continue;
            };
            for block in blocks {
                if block.get("type") == Some(&json!("tool_use"))
                    && block.get("name") == Some(&json!("Bash"))
                {
                    if let Some(command) = block.pointer("/input/command").and_then(Value::as_str) {
                        commands.push(command.to_owned());
                    }
                }
            }
        }
    }
    let git = regex_lite::Regex::new(r"\bgit\s").unwrap();
    commands.retain(|command| !git.is_match(command));
    commands
}

#[test]
fn a_real_corpus_answers_as_the_decision_it_ports() {
    let Some(root) = std::env::var_os("KB_PARITY_CORPUS") else {
        eprintln!(
            "KB_PARITY_CORPUS is not set: the port is NOT compared with real commands on this run"
        );
        return;
    };
    let commands = corpus(Path::new(&root));
    assert!(
        !commands.is_empty(),
        "no Bash command in the corpus at {root:?}"
    );
    let differ = differing(&commands);
    eprintln!(
        "corpus: {} commands, {} different",
        commands.len(),
        differ.len()
    );
    assert!(
        differ.is_empty(),
        "{} of {} differ, first:\n{}",
        differ.len(),
        commands.len(),
        differ
            .iter()
            .take(5)
            .cloned()
            .collect::<Vec<_>>()
            .join("\n")
    );
}

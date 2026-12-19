//! A sandbox in which the bash hook libraries and the program run side by side, sharing nothing
//! with live sessions: an empty environment, HOME of its own, and every `AI_COUNCIL_*` place
//! whose default is machine-wide pointed inside the sandbox.
//!
//! The places are READ from the bash hooks' sources at `BASH_REFERENCE` (`${AI_COUNCIL_X:-/tmp/…}`),
//! as `tests/hook_invocation_gate.py` reads them; the program keeps its state in the same places
//! (`places.rs`, held to them by `tests/unit/test_council_hooks`).

#![allow(dead_code)]

pub mod council;
pub mod renderer;

use std::collections::BTreeSet;
use std::fs;
use std::io::Write;
use std::path::{Path, PathBuf};
use std::process::{Command, Output, Stdio};

use council_hooks::env::Env;
use regex::Regex;

pub fn report_edit(sandbox: &Sandbox, dir: &Path, session: &str, path: &str) {
    let payload = serde_json::json!({
        "hook_event_name": "PostToolUse", "session_id": session, "cwd": dir,
        "tool_name": "Edit", "tool_input": {"file_path": dir.join(path)}
    });
    let out = sandbox.hook(
        &["--agent", "claude-code", "agent-telemetry"],
        &payload.to_string(),
    );
    assert!(out.status.success());
}

pub fn hook_dir() -> PathBuf {
    Path::new(env!("CARGO_MANIFEST_DIR")).join("../scripts/hooks/ai-council-conventions")
}

/// The commit whose hook package is the bash reference of every comparison here: the last one that
/// holds the whole bash layer (`common.sh`, `portable.sh`, `hook_log.sh` and the Python helpers
/// they run). The tree stops holding them as HK-3.5 removes them; a comparison read off the tree
/// would then fail on a program that is right.
pub const BASH_REFERENCE: &str = "16a1ad7caa244fa586a8cbc257c2224eb671dd5b";

/// The hook package at `BASH_REFERENCE`, unpacked once into cargo's scratch directory. Only in a
/// git checkout or a clone (`git archive` reads the commit), not in a copy made with rsync. The
/// directory lands by rename, so a run beside this one sees the whole package or none.
pub fn reference_hook_dir() -> &'static Path {
    static DIR: std::sync::OnceLock<PathBuf> = std::sync::OnceLock::new();
    DIR.get_or_init(|| {
        let root = Path::new(env!("CARGO_TARGET_TMPDIR")).join("bash-reference");
        let package = root.join(BASH_REFERENCE);
        if !package.join("common.sh").is_file() {
            unpack_reference(&root, &package);
        }
        package
    })
}

fn unpack_reference(root: &Path, package: &Path) {
    let part = root.join(format!("{BASH_REFERENCE}.{}", std::process::id()));
    let _ = fs::remove_dir_all(&part);
    fs::create_dir_all(&part).unwrap();
    untar(&reference_archive(), &part);
    // Another run may have put the package in place meanwhile; its copy is the same commit.
    if fs::rename(&part, package).is_err() {
        let _ = fs::remove_dir_all(&part);
    }
    assert!(
        package.join("common.sh").is_file(),
        "no reference package at {package:?}"
    );
}

/// The hook package at `BASH_REFERENCE` as a tar, asked of git from the repository's root: run in
/// a subdirectory, `git archive` packs only that subdirectory.
fn reference_archive() -> Vec<u8> {
    let archive = Command::new("git")
        .arg("-C")
        .arg(Path::new(env!("CARGO_MANIFEST_DIR")).join(".."))
        .args([
            "archive",
            "--format=tar",
            &format!("{BASH_REFERENCE}:scripts/hooks/ai-council-conventions"),
        ])
        .output()
        .unwrap();
    assert!(
        archive.status.success(),
        "git archive {BASH_REFERENCE} (a checkout or a clone is needed, not a copy): {}",
        String::from_utf8_lossy(&archive.stderr)
    );
    archive.stdout
}

fn untar(archive: &[u8], into: &Path) {
    let mut tar = Command::new("tar")
        .arg("-x")
        .arg("-C")
        .arg(into)
        .stdin(Stdio::piped())
        .spawn()
        .unwrap();
    tar.stdin.take().unwrap().write_all(archive).unwrap();
    assert!(
        tar.wait().unwrap().success(),
        "tar could not unpack the reference"
    );
}

/// Every override whose default is a place under /tmp, read from every hook script.
fn machine_wide_overrides() -> BTreeSet<String> {
    let pattern = Regex::new(r"\$\{(AI_COUNCIL_[A-Z0-9_]+):-/tmp/").unwrap();
    let mut names = BTreeSet::new();
    for dir in [reference_hook_dir().to_path_buf()] {
        for entry in fs::read_dir(&dir).unwrap() {
            let path = entry.unwrap().path();
            if path.extension().is_some_and(|ext| ext == "sh") {
                let text = fs::read_to_string(&path).unwrap();
                names.extend(pattern.captures_iter(&text).map(|c| c[1].to_owned()));
            }
        }
    }
    assert!(
        names.contains("AI_COUNCIL_STATE_ROOT"),
        "the scan found no state root: {names:?}"
    );
    names
}

pub struct Sandbox {
    dir: tempfile::TempDir,
    vars: Vec<(String, String)>,
}

impl Sandbox {
    pub fn new() -> Self {
        let dir = tempfile::tempdir().unwrap();
        let home = dir.path().join("home");
        fs::create_dir_all(&home).unwrap();
        let mut vars = vec![
            ("HOME".to_owned(), home.display().to_string()),
            ("PATH".to_owned(), std::env::var("PATH").unwrap_or_default()),
            ("LANG".to_owned(), "C.UTF-8".to_owned()),
        ];
        for name in machine_wide_overrides() {
            let place = dir.path().join(name.to_lowercase());
            vars.push((name, place.display().to_string()));
        }
        Self { dir, vars }
    }

    pub fn path(&self) -> &Path {
        self.dir.path()
    }

    pub fn var(&self, name: &str) -> String {
        let found = self.vars.iter().find(|(key, _)| key == name);
        found.map(|(_, value)| value.clone()).unwrap_or_default()
    }

    pub fn vars(&self) -> &[(String, String)] {
        &self.vars
    }

    pub fn set(&mut self, name: &str, value: &str) {
        self.vars.retain(|(key, _)| key != name);
        self.vars.push((name.to_owned(), value.to_owned()));
    }

    pub fn env(&self) -> Env {
        Env::from_pairs(self.vars.iter().map(|(k, v)| (k.as_str(), v.as_str())))
    }

    /// `script` after the hook libraries at `BASH_REFERENCE` are sourced as a hook sources them —
    /// `hook_log.sh`, then `common.sh`; `args` become `$1`, `$2`, …. A library that fails to load
    /// fails the call.
    pub fn bash(&self, script: &str, args: &[&str]) -> Output {
        self.bash_from(reference_hook_dir(), script, args)
    }

    /// `bash`, with the hook libraries sourced from `libraries` — for a test whose reference is the
    /// bash of another commit than `BASH_REFERENCE`.
    pub fn bash_from(&self, libraries: &Path, script: &str, args: &[&str]) -> Output {
        let library = |name: &str| libraries.join(name).display().to_string();
        let full = format!(
            "source {:?} >/dev/null 2>&1 && source {:?} >/dev/null 2>&1 || exit 97; {script}",
            library("hook_log.sh"),
            library("common.sh")
        );
        let mut command = Command::new("bash");
        command.arg("-c").arg(full).arg("parity").args(args);
        self.run(command)
    }

    pub fn program(&self, args: &[&str]) -> Output {
        let mut command = Command::new(env!("CARGO_BIN_EXE_council-hooks"));
        command.args(args);
        self.run(command)
    }

    /// The program run as a hook: `stdin` is the payload, as Claude Code hands it over.
    pub fn hook(&self, args: &[&str], stdin: &str) -> Output {
        self.hook_at(Path::new(env!("CARGO_BIN_EXE_council-hooks")), args, stdin)
    }

    /// `hook`, of a copy of the program at `binary` — where an install puts it, for a hook that reads
    /// what lies beside the program (its `config.json`, its scripts).
    #[allow(dead_code)]
    pub fn hook_at(&self, binary: &Path, args: &[&str], stdin: &str) -> Output {
        let mut command = Command::new(binary);
        command
            .args(args)
            .env_clear()
            .envs(self.vars.iter().map(|(k, v)| (k, v)))
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped());
        let mut child = spawn_settled(&mut command);
        // A hook with nothing to do may exit before it reads its payload, as the bash
        // update-notice.sh did on its common path; the write then meets a closed pipe. That is
        // the hook's right, not a failure of the run — any other write error is one.
        if let Err(error) = child.stdin.take().unwrap().write_all(stdin.as_bytes()) {
            assert_eq!(error.kind(), std::io::ErrorKind::BrokenPipe, "{error}");
        }
        child.wait_with_output().unwrap()
    }

    fn run(&self, mut command: Command) -> Output {
        command
            .env_clear()
            .envs(self.vars.iter().map(|(k, v)| (k, v)));
        command.output().unwrap()
    }
}

pub fn stdout(output: &Output) -> String {
    String::from_utf8_lossy(&output.stdout).into_owned()
}

/// `text` as an executable file at `path` — a stand-in another process will run.
///
/// Written by a child `sh`, never by this process: a test binary runs its tests on threads, and a
/// thread that forks while this process holds a file open for writing hands that descriptor to its
/// child until the child execs. Another process that runs the file in that moment is refused with
/// ETXTBSY ("Text file busy"); a file this process never opened for writing has nothing to hand on.
/// `tests/executables.rs` holds every test to this.
pub fn write_executable(path: &Path, text: &str) {
    write_by_child(path, Stdio::piped(), Some(text.as_bytes()));
}

/// The program under test, copied to `path` the way `write_executable` writes — where an install
/// puts it, for a test that has another process (the installer, an agent) run that copy.
pub fn copy_program(path: &Path) {
    copy_executable(Path::new(env!("CARGO_BIN_EXE_council-hooks")), path);
}

/// Another program copied to `path` the way `write_executable` writes: a stand-in that must be a file
/// of its own under that name, where a link would be resolved to the original by the kernel.
pub fn copy_executable(from: &Path, path: &Path) {
    let program = fs::File::open(from).unwrap();
    write_by_child(path, Stdio::from(program), None);
}

#[cfg(unix)]
fn write_by_child(path: &Path, input: Stdio, text: Option<&[u8]>) {
    let mut child = Command::new("sh")
        .args(["-c", "cat > \"$1\" && chmod 755 \"$1\"", "sh"])
        .arg(path)
        .stdin(input)
        .spawn()
        .unwrap();
    if let Some(text) = text {
        child.stdin.take().unwrap().write_all(text).unwrap();
    }
    let status = child.wait().unwrap();
    assert!(
        status.success(),
        "writing {} failed: {status}",
        path.display()
    );
}

/// No ETXTBSY to avoid where a written program may be run: write it here.
#[cfg(not(unix))]
fn write_by_child(path: &Path, _input: Stdio, text: Option<&[u8]>) {
    match text {
        Some(text) => fs::write(path, text).unwrap(),
        None => {
            fs::copy(env!("CARGO_BIN_EXE_council-hooks"), path).unwrap();
        }
    }
}

/// `command.spawn()`, again while the binary is busy: a copy a test just wrote can be held open for
/// writing by another test thread's fork until that child execs (ETXTBSY), for a moment.
pub fn spawn_settled(command: &mut Command) -> std::process::Child {
    let deadline = std::time::Instant::now() + std::time::Duration::from_secs(5);
    loop {
        match command.spawn() {
            Err(error)
                if error.raw_os_error() == Some(26) && std::time::Instant::now() < deadline =>
            {
                std::thread::sleep(std::time::Duration::from_millis(20));
            }
            spawned => return spawned.unwrap(),
        }
    }
}

/// A transcript read as Claude Code's — the shape every bash parity of the window was taken on.
pub fn claude_code(path: &str) -> council_hooks::window::Transcript<'_> {
    council_hooks::window::Transcript {
        path,
        mark: Some(council_hooks::adapters::claude_transcripts::CLAUDE_CODE.compaction),
    }
}

/// How Claude Code writes its transcript.
pub fn claude_code_form() -> Option<&'static council_hooks::transcript::Form> {
    Some(&council_hooks::adapters::claude_transcripts::CLAUDE_CODE)
}

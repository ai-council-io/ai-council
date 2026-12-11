//! `council-hooks local-review-material`: the material for a local pre-commit review (source I5),
//! measured with git on the developer's machine. A service subcommand, not a hook: the agent runs it
//! in its checkout and sends the two halves to `review_local_changes`, whose schema names this
//! command. Council never sees this tree, so the completeness of the path list is a property of THIS
//! collector (review design, block B1, row I5: `knowledge/decision/dc54b694d6ab49f395b2d4c40fcff5f1`).
//!
//! It prints the patch, a line `===NUMSTAT===`, then the numstat — both measured from the SAME base at
//! the SAME moment, because `accept_material` checks one against the other. The base is `HEAD`, named,
//! never a bare `git diff`, which would hide staged work (decision 3a:
//! `knowledge/decision/ecb8e19d4d2647658500325e170492aa`). `git diff HEAD` cannot see an untracked
//! file, so the untracked half is enumerated once, read-only (no `git add -N`: a review stages
//! nothing), bounded by a count and a size taken with `stat` before anything is read, and appended to
//! both halves (`knowledge/decision/5bd065664cb84f9ca3f465c7f848b72c`). Over a bound it REFUSES: a
//! review shown part of a change it believes is whole is the failure all of this guards against.
//!
//! The output is byte for byte what `local-review-material.sh` printed, its refusals the same words.
//! Where bash went on past a git that failed — an untracked file git could not read was taken for an
//! empty one and dropped, a failed `git diff HEAD` became an empty patch — this refuses, naming it.
//!
//! What it does not do: prove the material describes the whole tree (Council checks integrity, not
//! provenance), or keep a git that runs past `GIT_LIMIT` — that is a refusal too. On Windows
//! `--no-index` against `/dev/null` is git's own spelling and has not been run there.

use std::ffi::OsStr;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::time::Duration;

use crate::child::{self, Captured};
use crate::env::Env;

/// How long one git call may take. The agent's shell bounds the whole command; this keeps a hung git
/// from outliving it in silence.
const GIT_LIMIT: Duration = Duration::from_secs(120);

/// The caps, overridable by the environment: the count and the total size of the untracked half.
const FILES_CAP: (&str, u64) = ("AI_COUNCIL_REVIEW_MAX_UNTRACKED_FILES", 500);
const BYTES_CAP: (&str, u64) = ("AI_COUNCIL_REVIEW_MAX_UNTRACKED_BYTES", 4_194_304);

// One line per git call, so the test that holds decision 3a can read each call whole.
#[rustfmt::skip]
const TRACKED_PATCH: &[&str] = &["diff", "--no-color", "--no-ext-diff", "-M", "HEAD"];
#[rustfmt::skip]
const TRACKED_NUMSTAT: &[&str] = &["diff", "--numstat", "--no-color", "--no-ext-diff", "-M", "HEAD"];
#[rustfmt::skip]
const NEW_FILE_PATCH: &[&str] = &["diff", "--no-color", "--no-ext-diff", "--no-index", "--", "/dev/null"];
#[rustfmt::skip]
const NEW_FILE_NUMSTAT: &[&str] = &["diff", "--numstat", "--no-color", "--no-ext-diff", "--no-index", "--", "/dev/null"];

const PREFIX: &str = "local-review-material:";

/// The two halves as they grow: the tracked delta first, then each untracked file.
#[derive(Default)]
struct Material {
    patch: Vec<u8>,
    numstat: Vec<u8>,
}

pub fn run(env: &Env, _args: &[String]) -> i32 {
    let cwd = std::env::current_dir().unwrap_or_default();
    match collect(env, &cwd) {
        Ok(material) => {
            let mut out = material.patch;
            out.extend_from_slice(b"\n===NUMSTAT===\n");
            out.extend_from_slice(&material.numstat);
            write_stdout(&out)
        }
        Err(refusal) => {
            eprintln!("{refusal}");
            1
        }
    }
}

fn write_stdout(bytes: &[u8]) -> i32 {
    use std::io::Write;
    let mut stdout = std::io::stdout().lock();
    match stdout.write_all(bytes).and_then(|()| stdout.flush()) {
        Ok(()) => 0,
        Err(_) => 1,
    }
}

fn collect(env: &Env, cwd: &Path) -> Result<Material, String> {
    let top = repository_root(cwd)?;
    let mut material = Material {
        patch: tracked(&top, TRACKED_PATCH)?,
        numstat: tracked(&top, TRACKED_NUMSTAT)?,
    };
    let untracked = untracked(&top)?;
    let files_cap = cap(env, FILES_CAP)?;
    let bytes_cap = cap(env, BYTES_CAP)?;
    let count = untracked.len() as u64;
    if count > files_cap {
        return Err(too_many_files(count, files_cap));
    }
    let bytes: u64 = untracked.iter().map(|path| size(&top, path)).sum();
    if bytes > bytes_cap {
        return Err(too_many_bytes(bytes, bytes_cap));
    }
    if count * 4 >= files_cap * 3 || bytes * 4 >= bytes_cap * 3 {
        eprintln!(
            "{PREFIX} untracked budget {count}/{files_cap} files, {bytes}/{bytes_cap} bytes — still \
             carried, but close to the point where this refuses."
        );
    }
    for path in &untracked {
        append_new_file(&top, path, &mut material)?;
    }
    Ok(material)
}

/// The root of the repository `cwd` is in, refusing — in git's own words — where git will not read
/// it, and where there is no HEAD to measure against. From the root, because `ls-files --others` is
/// limited to the directory it runs in while `git diff` names paths from the root.
fn repository_root(cwd: &Path) -> Result<PathBuf, String> {
    git_reads(cwd)?;
    if !answered(git(cwd, &["rev-parse", "--verify", "-q", "HEAD"])) {
        return Err(format!(
            "{PREFIX} repository has no commits, so there is no HEAD to measure against"
        ));
    }
    let top = git(cwd, &["rev-parse", "--show-toplevel"])
        .filter(|answer| answer.code == 0)
        .map(|answer| trimmed(&answer.stdout))
        .unwrap_or_default();
    if top.is_empty() {
        return Err(format!(
            "{PREFIX} could not reach the repository root, so the untracked half cannot be enumerated"
        ));
    }
    Ok(PathBuf::from(os_str(&top)))
}

/// Whether git reads the tree at `cwd`; when it does not, git's own words, because `rev-parse` fails
/// for more than one reason — `detected dubious ownership` is a sound repository, not "not a
/// repository" — and a refusal that names the wrong cause sends the reader to the wrong repair.
fn git_reads(cwd: &Path) -> Result<(), String> {
    let said = match git(cwd, &["rev-parse", "--git-dir"]) {
        Some(answer) if answer.code == 0 => return Ok(()),
        Some(answer) => trimmed(&answer.stderr),
        None => Vec::new(),
    };
    let said = if said.is_empty() {
        "not inside a git repository".to_owned()
    } else {
        String::from_utf8_lossy(&said).into_owned()
    };
    Err(format!("{PREFIX} git will not read this tree — {said}"))
}

/// The tracked half against HEAD; a git that fails here is a refusal, not an empty delta.
fn tracked(top: &Path, args: &[&str]) -> Result<Vec<u8>, String> {
    match git(top, args) {
        Some(answer) if answer.code == 0 => Ok(trimmed(&answer.stdout)),
        _ => Err(format!(
            "{PREFIX} git {} failed, so the tracked half could not be measured",
            args.join(" ")
        )),
    }
}

/// The untracked files, NUL-separated as git writes them: the one separator a name cannot contain.
fn untracked(top: &Path) -> Result<Vec<Vec<u8>>, String> {
    match git(top, &["ls-files", "--others", "--exclude-standard", "-z"]) {
        Some(answer) if answer.code == 0 => Ok(answer
            .stdout
            .split(|byte| *byte == 0)
            .filter(|path| !path.is_empty())
            .map(<[u8]>::to_vec)
            .collect()),
        _ => Err(format!(
            "{PREFIX} git ls-files failed, so the untracked half could not be measured"
        )),
    }
}

/// A cap from the environment, its default when unset or empty; a value that is not a number is
/// named rather than read as some number.
fn cap(env: &Env, (name, default): (&str, u64)) -> Result<u64, String> {
    match env.get(name) {
        None => Ok(default),
        Some(value) => value.trim().parse().map_err(|_| {
            format!("{PREFIX} {name}={value:?} is not a whole number of the units it caps.")
        }),
    }
}

fn too_many_files(count: u64, cap: u64) -> String {
    format!(
        "{PREFIX} {count} untracked files, over the {cap} this review carries.\n  A review of part \
         of a change, presented as the whole, is worse than no review — so this refuses.\n  Usually \
         a build or package cache inside the tree: add it to .gitignore. Raise \
         {} if the count is real.",
        FILES_CAP.0
    )
}

fn too_many_bytes(bytes: u64, cap: u64) -> String {
    format!(
        "{PREFIX} untracked files total {bytes} bytes, over the {cap} this review carries.\n  \
         Measured with stat, before reading any of them — refusing rather than carrying a change \
         the reviewer would see only part of.\n  Raise {} if the size is real.",
        BYTES_CAP.0
    )
}

/// The size `stat` gives without following a link, 0 when it gives none — as `hook_file_size`.
fn size(top: &Path, path: &[u8]) -> u64 {
    std::fs::symlink_metadata(top.join(os_str(path))).map_or(0, |meta| meta.len())
}

/// One untracked file rendered as an addition against `/dev/null`, appended to both halves.
fn append_new_file(top: &Path, path: &[u8], material: &mut Material) -> Result<(), String> {
    let entry = new_file(top, NEW_FILE_PATCH, path)?;
    let numstat = new_file(top, NEW_FILE_NUMSTAT, path)?;
    if entry.is_empty() && numstat.is_empty() {
        return Ok(());
    }
    let name = String::from_utf8_lossy(path);
    if entry.is_empty() || numstat.is_empty() {
        return Err(format!(
            "{PREFIX} untracked file {name} measured inconsistently, refusing rather than emit half of it"
        ));
    }
    append_line(&mut material.patch, &entry);
    append_line(&mut material.numstat, &numstat_row(&numstat, path));
    Ok(())
}

/// git's answer for one new file. `--no-index` exits 1 when the sides differ — the normal case —
/// and 0 when they do not; anything else (128: git could not read the file) is a refusal, where
/// bash had taken the silence for an empty file and dropped it.
fn new_file(top: &Path, args: &[&str], path: &[u8]) -> Result<Vec<u8>, String> {
    let mut all: Vec<&OsStr> = args.iter().map(OsStr::new).collect();
    all.push(os_str(path));
    match git(top, &all) {
        Some(answer) if answer.code == 0 || answer.code == 1 => Ok(trimmed(&answer.stdout)),
        _ => Err(format!(
            "{PREFIX} git could not read the untracked file {}, refusing rather than leave it out of \
             the material",
            String::from_utf8_lossy(path)
        )),
    }
}

/// `<added>\t<removed>\t<path>`: only the counts are git's. For a `--no-index` pair git names the
/// path `/dev/null => <path>`, which is not what the patch header carries, and `_numstat_files` reads
/// the last field verbatim — so the path is the one enumerated.
fn numstat_row(numstat: &[u8], path: &[u8]) -> Vec<u8> {
    let (added, rest) = split_tab(numstat);
    let (removed, _) = split_tab(rest);
    let mut row = Vec::with_capacity(added.len() + removed.len() + path.len() + 2);
    row.extend_from_slice(added);
    row.push(b'\t');
    row.extend_from_slice(removed);
    row.push(b'\t');
    row.extend_from_slice(path);
    row
}

/// What stands before the first tab and what follows it; all of it and nothing without a tab.
fn split_tab(bytes: &[u8]) -> (&[u8], &[u8]) {
    match bytes.iter().position(|byte| *byte == b'\t') {
        Some(at) => (&bytes[..at], &bytes[at + 1..]),
        None => (bytes, &[]),
    }
}

/// `${HALF:+$HALF$'\n'}$line`: a newline between, none before the first.
fn append_line(half: &mut Vec<u8>, line: &[u8]) {
    if !half.is_empty() {
        half.push(b'\n');
    }
    half.extend_from_slice(line);
}

/// The output without its trailing newlines, as `$( … )` hands it over.
fn trimmed(bytes: &[u8]) -> Vec<u8> {
    let end = bytes
        .iter()
        .rposition(|byte| *byte != b'\n')
        .map_or(0, |at| at + 1);
    bytes[..end].to_vec()
}

fn answered(answer: Option<Captured>) -> bool {
    answer.is_some_and(|answer| answer.code == 0)
}

/// `git -c safe.directory=* -C <dir> …` (`hook_git`), no stdin, inside `GIT_LIMIT`.
fn git<S: AsRef<OsStr>>(dir: &Path, args: &[S]) -> Option<Captured> {
    let mut command = Command::new("git");
    command
        .args(["-c", "safe.directory=*", "-C"])
        .arg(dir)
        .args(args)
        .stdin(Stdio::null());
    child::capture_within(&mut command, GIT_LIMIT)
}

#[cfg(unix)]
fn os_str(bytes: &[u8]) -> &OsStr {
    use std::os::unix::ffi::OsStrExt;
    OsStr::from_bytes(bytes)
}

/// Windows names are UTF-16, and git writes them as UTF-8; a name that is not UTF-8 cannot occur.
#[cfg(not(unix))]
fn os_str(bytes: &[u8]) -> &OsStr {
    OsStr::new(std::str::from_utf8(bytes).unwrap_or_default())
}

//! Where a file outside the session's directory stands in the project, decided by what git knows on
//! this machine — `file_facts` of `scripts/hooks/ai-council-conventions/repo_identity.py`, which
//! `tests/placement.rs` holds this to.
//!
//! A file belongs to the session's repository on the first of: the same git common directory (a
//! linked worktree), the same remote identity (another clone), a root commit in common when no
//! address can decide (one of the two has no remote of its own, or only a path on disk). Otherwise it
//! is placed only when its remote is one of the project's repositories, by that repository's name.
//!
//! When git cannot be asked at all — not on the PATH, or it does not finish — the facts say that in
//! `why` (`git::NOT_RUN`, `git::UNFINISHED`) and place nothing: "in no git tree" would be a claim
//! nobody could check.
//!
//! What it does not do: tell one repository behind two host names, or a mirror, from two — the file
//! is then not placed; see the module of `repo_identity.py` for the rest of what git cannot say. Once
//! git has answered where the file's tree is, a later question about it (its remote, its common
//! directory, its root commits) that gets no answer reads as "none".

use std::fs;
use std::path::{Component, Path, PathBuf};
use std::time::{Duration, SystemTime};

use serde_json::Value;

use crate::budget::Budget;
use crate::config::Config;
use crate::env::Env;
use crate::git::{self, Answer};
use crate::http::Http;
use crate::places::Places;
use crate::project::Project;
use crate::state;

/// How long the project's repositories, read from Council, are trusted.
pub const REPOSITORIES_FOR: Duration = Duration::from_secs(10 * 60);

/// What the machine a file lies on can say about it; nothing here decides for a project.
#[derive(Debug, Default, PartialEq, Eq)]
pub struct Facts {
    /// The file's path from its repository's root ("" when it is in no tree).
    pub repo_path: String,
    /// How it is the session's repository: `worktree`, `remote`, `history`, `directory`, or "".
    pub same: String,
    /// The identity of the file's repository's `origin`.
    pub remote: String,
    /// Why nothing can be said, when nothing can.
    pub why: String,
}

/// What is known about `file`, as seen from a session in `session_dir`.
pub fn file_facts(file: &Path, session_dir: &Path) -> Facts {
    let (dir, rest) = nearest_directory(file);
    let prefix = match git::ask(&dir, &["rev-parse", "--show-prefix"]) {
        Answer::Said(prefix) => prefix,
        Answer::Refused(_) => return outside_any_tree(file, session_dir),
        unasked => return nothing_known(&unasked),
    };
    let known = remote(&dir);
    let same = how_it_is_the_session_s(&dir, session_dir, &known, &remote(session_dir));
    let why = if same.is_empty() && known.is_empty() {
        "it is in another repository, with no remote to compare and no history in common"
    } else {
        ""
    };
    Facts {
        repo_path: format!("{}{rest}", prefix.trim_end_matches('\n')),
        same: same.to_owned(),
        remote: known,
        why: why.to_owned(),
    }
}

/// Facts that say only why git could not be asked.
fn nothing_known(answer: &Answer) -> Facts {
    Facts {
        why: answer.unasked().unwrap_or_default().to_owned(),
        ..Facts::default()
    }
}

fn outside_any_tree(file: &Path, session_dir: &Path) -> Facts {
    let session_in_no_tree = match git::ask(session_dir, &["rev-parse", "--git-dir"]) {
        Answer::Said(_) => false,
        Answer::Refused(_) => true,
        unasked => return nothing_known(&unasked),
    };
    let inside = if session_in_no_tree {
        below(file, session_dir)
    } else {
        String::new()
    };
    if inside.is_empty() {
        return Facts {
            why: "it is in no git tree".to_owned(),
            ..Facts::default()
        };
    }
    Facts {
        repo_path: inside,
        same: "directory".to_owned(),
        ..Facts::default()
    }
}

fn how_it_is_the_session_s(dir: &Path, session_dir: &Path, known: &str, own: &str) -> &'static str {
    let common = common_directory(dir);
    if !common.as_os_str().is_empty() && common == common_directory(session_dir) {
        return "worktree";
    }
    if !known.is_empty() && known == own {
        return "remote";
    }
    let address_decides = !known.is_empty()
        && !own.is_empty()
        && !known.starts_with("path:")
        && !own.starts_with("path:");
    let shared = root_commits(dir)
        .iter()
        .any(|c| root_commits(session_dir).contains(c));
    if !address_decides && shared {
        return "history";
    }
    ""
}

/// The deepest directory of `file` that exists, and the rest of the path below it: a file about to
/// be created may sit in directories that do not exist yet.
fn nearest_directory(file: &Path) -> (PathBuf, String) {
    let mut rest = file
        .file_name()
        .map(|n| n.to_string_lossy().into_owned())
        .unwrap_or_default();
    let mut dir = file.parent().map(Path::to_path_buf).unwrap_or_default();
    while dir.parent().is_some() && !dir.is_dir() {
        let name = dir
            .file_name()
            .map(|n| n.to_string_lossy().into_owned())
            .unwrap_or_default();
        rest = format!("{name}/{rest}");
        dir = dir.parent().map(Path::to_path_buf).unwrap_or_default();
    }
    if dir.as_os_str().is_empty() {
        dir = PathBuf::from("/");
    }
    (dir, rest)
}

fn common_directory(dir: &Path) -> PathBuf {
    match git::run(dir, &["rev-parse", "--git-common-dir"]) {
        Some(common) => real(&dir.join(common.trim_end_matches('\n'))),
        None => PathBuf::new(),
    }
}

fn remote(dir: &Path) -> String {
    let address = git::run(dir, &["config", "--get", "remote.origin.url"]).unwrap_or_default();
    git::identity(address.trim_end_matches('\n'))
}

fn root_commits(dir: &Path) -> Vec<String> {
    let out = git::run(dir, &["rev-list", "--max-parents=0", "HEAD"]).unwrap_or_default();
    out.split_whitespace().map(str::to_owned).collect()
}

/// `file` from `dir`, both with links resolved, or "" when it is not below it.
fn below(file: &Path, dir: &Path) -> String {
    real(file)
        .strip_prefix(real(dir))
        .ok()
        .map(|rest| rest.to_string_lossy().into_owned())
        .unwrap_or_default()
}

/// `os.path.realpath`: links resolved as far as the path exists, the rest kept as written.
fn real(path: &Path) -> PathBuf {
    let mut existing = path.to_path_buf();
    let mut tail = Vec::new();
    while !existing.exists() {
        let Some(name) = existing.file_name().map(|n| n.to_os_string()) else {
            break;
        };
        tail.push(name);
        existing.pop();
    }
    let mut out = fs::canonicalize(&existing).unwrap_or(existing);
    for name in tail.iter().rev() {
        out.push(name);
    }
    out.components()
        .filter(|c| !matches!(c, Component::CurDir))
        .collect()
}

/// `(identity, name)` of each repository of a project's JSON that can be compared and named, or
/// `None` when the body is no answer about repositories at all (an error page is not a project with
/// none).
pub fn repositories(body: &str) -> Option<Vec<(String, String)>> {
    by_identity(body, Column::Name.field())
}

/// `(identity, default branch)` of each repository of a project's JSON whose default branch Council
/// names — Council's own, which need not be what the clone's `origin/HEAD` points at.
pub fn default_branches(body: &str) -> Option<Vec<(String, String)>> {
    by_identity(body, Column::DefaultBranch.field())
}

/// `(identity, row[field])` of each repository with an identity and a plain, non-empty `field`.
fn by_identity(body: &str, field: &str) -> Option<Vec<(String, String)>> {
    let doc: Value = serde_json::from_str(body).ok()?;
    let rows = doc.get("repositories")?.as_array()?;
    let named = rows.iter().filter_map(|row| {
        let value = row.get(field).and_then(Value::as_str).unwrap_or("");
        let url = row
            .get("canonical_url")
            .and_then(Value::as_str)
            .unwrap_or("");
        let known = if value.is_empty() {
            String::new()
        } else {
            git::identity(url)
        };
        let plain = !value.contains(['\t', '\n']);
        (!known.is_empty() && plain).then(|| (known, value.to_owned()))
    });
    Some(named.collect())
}

/// The rows of `cache`, when written less than `REPOSITORIES_FOR` ago.
pub fn cached(cache: &Path) -> Option<Vec<(String, String)>> {
    let age = fs::metadata(cache).ok()?.modified().ok()?;
    if SystemTime::now().duration_since(age).ok()? >= REPOSITORIES_FOR {
        return None;
    }
    let text = fs::read_to_string(cache).ok()?;
    let rows = text.lines().filter_map(|line| line.split_once('\t'));
    Some(rows.map(|(k, n)| (k.to_owned(), n.to_owned())).collect())
}

/// Writes `rows` to `cache` — `<identity><TAB><value>` per line — through a
/// rename, so a reader never sees half a file.
pub fn keep(cache: &Path, rows: &[(String, String)]) {
    let text: String = rows.iter().map(|(k, n)| format!("{k}\t{n}\n")).collect();
    let partial = cache.with_extension(format!("{}", std::process::id()));
    if fs::write(&partial, text).is_ok() && fs::rename(&partial, cache).is_err() {
        let _ = fs::remove_file(&partial);
    }
}

/// What placing a hook's file in its project needs: the session's directory, the project, and
/// how long asking Council for the project's repositories may take.
pub struct Asked<'a> {
    pub env: &'a Env,
    pub config: &'a Config,
    pub dir: &'a Path,
    pub project: &'a Project,
    pub allowance: Duration,
}

/// `${file#"$dir"/}` for a file in the session's directory, a relative path as it is, else the
/// file's placement by git — or why it is not the project's.
pub fn project_path(asked: &Asked, file: &str) -> Result<String, String> {
    let inside = Path::new(file).strip_prefix(asked.dir).ok();
    if let Some(rel) = inside.filter(|rel| !rel.as_os_str().is_empty()) {
        return Ok(crate::path_text::forward(&rel.to_string_lossy()));
    }
    if !crate::path_text::is_absolute(file) {
        return Ok(file.to_owned());
    }
    let facts = file_facts(Path::new(file), asked.dir);
    place(&facts, asked.project.repo_prefix.as_deref(), || {
        project_repositories(asked)
    })
}

/// The project's repositories, cached ten minutes.
pub fn project_repositories(asked: &Asked) -> Option<Vec<(String, String)>> {
    project_column(asked, Column::Name)
}

/// The default branch Council keeps for each of the project's repositories, cached ten minutes.
pub fn project_default_branches(asked: &Asked) -> Option<Vec<(String, String)>> {
    project_column(asked, Column::DefaultBranch)
}

/// Where the default branches of project `id`'s repositories are cached under the shared project
/// state `projects` — named here for `council-hooks place`, never spelled by a reader.
pub fn default_branches_cache(projects: &Path, id: &str) -> PathBuf {
    Column::DefaultBranch.cache(projects, id)
}

/// One column of what Council says about the project's repositories, each kept in a cache of its
/// own: `cache-repositories-<id>` keeps the shape every older program reads (`<identity><TAB><name>`),
/// so a column is added beside it, never inside it.
#[derive(Clone, Copy)]
enum Column {
    Name,
    DefaultBranch,
}

impl Column {
    const ALL: [Self; 2] = [Self::Name, Self::DefaultBranch];

    fn field(self) -> &'static str {
        match self {
            Self::Name => "name",
            Self::DefaultBranch => "default_branch",
        }
    }

    fn cache(self, projects: &Path, project: &str) -> PathBuf {
        let kind = match self {
            Self::Name => "repositories",
            Self::DefaultBranch => "default-branches",
        };
        projects.join(format!("cache-{kind}-{project}"))
    }
}

/// `wanted` from its cache, else from one question to Council that refills every column's cache.
fn project_column(asked: &Asked, wanted: Column) -> Option<Vec<(String, String)>> {
    let root = Places::resolve(asked.env).state_root;
    let projects = state::ensure_project_state_dir(&root).ok()?;
    let id = asked.project.id.as_str();
    if let Some(rows) = cached(&wanted.cache(&projects, id)) {
        return Some(rows);
    }
    asked.config.token.as_ref()?;
    let url = format!("{}/api/v1/projects/{id}", asked.config.api_url);
    let budget = Budget::from_start(std::time::Instant::now(), asked.allowance, asked.env);
    let answer = Http::new(asked.config).get(&url, &budget).ok()?;
    if answer.status != 200 {
        return None;
    }
    for column in Column::ALL {
        if let Some(rows) = by_identity(&answer.body, column.field()) {
            keep(&column.cache(&projects, id), &rows);
        }
    }
    by_identity(&answer.body, wanted.field())
}

/// The path to ask about for a file that `facts` describe: from the repository's root for the
/// session's own repository (behind the project's repository prefix), by the repository's name for
/// another of the project's — or why it is not the project's.
pub fn place(
    facts: &Facts,
    prefix: Option<&str>,
    repos: impl FnOnce() -> Option<Vec<(String, String)>>,
) -> Result<String, String> {
    if !facts.same.is_empty() {
        let lead = prefix.map(|p| format!("{p}/")).unwrap_or_default();
        return Ok(format!("{lead}{}", facts.repo_path));
    }
    if !facts.why.is_empty() || facts.remote.is_empty() {
        let why = if facts.why.is_empty() {
            "git could not be asked about it"
        } else {
            &facts.why
        };
        return Err(why.to_owned());
    }
    let repos = repos().ok_or_else(|| "the project's repositories could not be read".to_owned())?;
    repos
        .iter()
        .find(|(known, _)| *known == facts.remote)
        .map(|(_, name)| format!("{name}/{}", facts.repo_path))
        .ok_or_else(|| "it is in another repository, not one of this project's".to_owned())
}

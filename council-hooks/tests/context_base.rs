//! The reader's base on the context hook's render: `council-hooks --agent claude-code context`
//! measures `merge-base(HEAD, <Council's default branch>)` in the file's own git tree — real
//! repositories, a clone with an `origin` — and sends it as `base`, against a stand-in Council
//! that names the project's repositories and records what it was asked.

mod support;

use std::fs;
use std::path::{Path, PathBuf};
use std::process::Command;

use serde_json::{json, Value};
use support::council::{Asked, Council};
use support::Sandbox;

fn git(at: &Path, args: &[&str]) -> String {
    let done = Command::new("git")
        .args(["-c", "user.name=t", "-c", "user.email=t@t", "-C"])
        .arg(at)
        .args(args)
        .env_remove("GIT_DIR")
        .env_remove("GIT_WORK_TREE")
        .env_remove("GIT_INDEX_FILE")
        .output()
        .unwrap();
    assert!(done.status.success(), "git {args:?} in {at:?}: {done:?}");
    String::from_utf8_lossy(&done.stdout).trim().to_owned()
}

fn commit(at: &Path, file: &str) -> String {
    fs::write(at.join(file), file).unwrap();
    git(at, &["add", "."]);
    git(at, &["commit", "-q", "-m", file]);
    git(at, &["rev-parse", "HEAD"])
}

/// Where the repositories stand: `upstream` (its `main` is git's own default) and `proj`, a clone
/// whose branch `feat` was cut from `origin/<cut_from>` and carries one commit of its own; `main`
/// moved on upstream afterwards and was fetched.
struct Trees {
    upstream: PathBuf,
    proj: PathBuf,
    /// The commit `main` and `develop` share.
    shared: String,
    /// `develop`'s own commit.
    develop: String,
    /// `main`'s commit after the clone was cut.
    main_after: String,
    head: String,
}

/// `upstream` with `main` (git's own default) and `develop` cut from it: the shared commit and
/// `develop`'s own.
fn upstream(root: &Path) -> (PathBuf, String, String) {
    let upstream = root.join("upstream");
    fs::create_dir_all(&upstream).unwrap();
    git(&upstream, &["init", "-q", "-b", "main"]);
    let shared = commit(&upstream, "shared.txt");
    git(&upstream, &["checkout", "-q", "-b", "develop"]);
    let develop = commit(&upstream, "develop.txt");
    git(&upstream, &["checkout", "-q", "main"]);
    (upstream, shared, develop)
}

fn trees(root: &Path, cut_from: &str) -> Trees {
    let (upstream, shared, develop) = upstream(root);
    let proj = root.join("proj");
    let address = upstream.display().to_string();
    git(root, &["clone", "-q", &address, "proj"]);
    let start = format!("origin/{cut_from}");
    git(&proj, &["checkout", "-q", "-b", "feat", &start]);
    fs::create_dir_all(proj.join("src")).unwrap();
    let head = commit(&proj, "src/a.py");
    let main_after = commit(&upstream, "later.txt");
    git(&proj, &["fetch", "-q", "origin"]);
    Trees {
        upstream,
        proj,
        shared,
        develop,
        main_after,
        head,
    }
}

fn render() -> String {
    json!({"text": "Rule A.", "convention_keys": ["k1"], "knowledge_shown": [],
           "receipt": "Council: 1 rule", "report": {"r": 1}})
    .to_string()
}

/// Council's answer about project `p-1`: one repository at `address`, its default `default`.
fn project(address: &str, default: &str) -> String {
    json!({"id": "p-1", "repositories": [
        {"name": "proj", "canonical_url": address, "default_branch": default}]})
    .to_string()
}

struct World {
    sandbox: Sandbox,
    council: Council,
    trees: Trees,
}

fn world(cut_from: &str, project_json: impl FnOnce(&Trees) -> String) -> World {
    let mut sandbox = Sandbox::new();
    let trees = trees(sandbox.path(), cut_from);
    let answer = project_json(&trees);
    let render = render();
    let (council, url) = Council::serve(&[
        ("GET /api/v1/projects/p-1 ", &answer),
        ("POST /mcp/hooks/file-context", &render),
    ]);
    sandbox.set("AI_COUNCIL_URL", &url);
    sandbox.set("AI_COUNCIL_MCP_URL", &format!("{url}/mcp"));
    sandbox.set("AI_COUNCIL_API_TOKEN", "aic_test");
    sandbox.set("AI_COUNCIL_RETRIES", "0");
    sandbox.set("CLAUDE_PROJECT_DIR", &trees.proj.display().to_string());
    let cache = council_hooks::project::resolution_file(&state_root(&sandbox), &trees.proj, "proj");
    fs::create_dir_all(cache.parent().unwrap()).unwrap();
    fs::write(cache, "p-1\n").unwrap();
    World {
        sandbox,
        council,
        trees,
    }
}

fn state_root(sandbox: &Sandbox) -> PathBuf {
    PathBuf::from(sandbox.var("AI_COUNCIL_STATE_ROOT"))
}

/// Claude Code's recorded Read of `file` (below the project), as call `call`.
fn read(world: &World, file: &str, call: &str) {
    let recorded =
        Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/payloads/claude-code/before-read.json");
    let mut payload: Value = serde_json::from_str(&fs::read_to_string(recorded).unwrap()).unwrap();
    let proj = &world.trees.proj;
    payload["tool_input"]["file_path"] = Value::from(proj.join(file).display().to_string());
    payload["cwd"] = Value::from(proj.display().to_string());
    payload["tool_use_id"] = Value::from(call);
    payload["transcript_path"] =
        Value::from(world.sandbox.path().join("t.jsonl").display().to_string());
    payload["session_id"] = Value::from("s-base");
    world
        .sandbox
        .hook(&["--agent", "claude-code", "context"], &payload.to_string());
}

fn asked(world: &World, prefix: &str) -> Vec<Asked> {
    let all = world.council.asked().into_iter();
    all.filter(|a| a.line.starts_with(prefix)).collect()
}

/// The `base` each render request carried, in order ("" for one sent empty).
fn bases(world: &World) -> Vec<String> {
    asked(world, "POST /mcp/hooks/file-context")
        .iter()
        .map(|a| {
            let query = a.line.split_whitespace().nth(1).unwrap_or("");
            let found = query
                .split(['?', '&'])
                .find_map(|p| p.strip_prefix("base="));
            found
                .expect("every render request names a base, empty or not")
                .to_owned()
        })
        .collect()
}

#[test]
fn the_base_is_where_the_branch_left_council_s_default() {
    let world = world("main", |t| {
        project(&t.upstream.display().to_string(), "main")
    });
    read(&world, "src/a.py", "toolu_1");
    let trees = &world.trees;
    assert_eq!(bases(&world), [trees.shared.clone()]);
    assert_ne!(trees.shared, trees.head, "control: HEAD is not the base");
    assert_ne!(trees.shared, trees.main_after, "control: nor origin's tip");
}

#[test]
fn the_default_is_council_s_not_the_one_git_points_at() {
    let world = world("develop", |t| {
        project(&t.upstream.display().to_string(), "develop")
    });
    read(&world, "src/a.py", "toolu_1");
    assert_eq!(bases(&world), [world.trees.develop.clone()]);
    let own = git(&world.trees.proj, &["merge-base", "HEAD", "origin/HEAD"]);
    assert_eq!(
        own, world.trees.shared,
        "control: git's own default gives another base"
    );
}

#[test]
fn without_origin_s_copy_of_the_default_the_local_branch_is_asked() {
    let world = world("develop", |t| {
        project(&t.upstream.display().to_string(), "develop")
    });
    let proj = &world.trees.proj;
    git(proj, &["branch", "-q", "develop", &world.trees.shared]);
    git(proj, &["update-ref", "-d", "refs/remotes/origin/develop"]);
    read(&world, "src/a.py", "toolu_1");
    assert_eq!(bases(&world), [world.trees.shared.clone()]);
}

#[test]
fn origin_s_copy_of_the_default_is_asked_before_the_local_branch() {
    let world = world("develop", |t| {
        project(&t.upstream.display().to_string(), "develop")
    });
    git(
        &world.trees.proj,
        &["branch", "-q", "develop", &world.trees.shared],
    );
    read(&world, "src/a.py", "toolu_1");
    assert_eq!(bases(&world), [world.trees.develop.clone()]);
}

#[test]
fn a_default_with_no_history_in_common_gives_no_base() {
    let world = world("main", |t| {
        project(&t.upstream.display().to_string(), "develop")
    });
    let upstream = &world.trees.upstream;
    git(upstream, &["checkout", "-q", "--orphan", "lone"]);
    git(upstream, &["rm", "-rq", "--cached", "."]);
    commit(upstream, "lone.txt");
    git(upstream, &["branch", "-qf", "develop", "lone"]);
    git(upstream, &["checkout", "-qf", "main"]);
    let proj = &world.trees.proj;
    git(
        proj,
        &[
            "fetch",
            "-q",
            "--force",
            "origin",
            "+develop:refs/remotes/origin/develop",
        ],
    );
    git(proj, &["branch", "-q", "develop", &world.trees.shared]);
    read(&world, "src/a.py", "toolu_1");
    assert_eq!(bases(&world), [String::new()]);
}

#[test]
fn a_tree_whose_origin_is_none_of_the_project_s_sends_no_base_and_is_still_rendered() {
    let world = world("main", |_| {
        project("https://example.org/other/repo.git", "main")
    });
    read(&world, "src/a.py", "toolu_1");
    assert_eq!(bases(&world), [String::new()]);
}

#[test]
fn a_tree_without_an_origin_does_not_ask_council_for_its_default() {
    let world = world("main", |t| {
        project(&t.upstream.display().to_string(), "main")
    });
    git(&world.trees.proj, &["remote", "remove", "origin"]);
    read(&world, "src/a.py", "toolu_1");
    assert_eq!(bases(&world), [String::new()]);
    assert!(asked(&world, "GET /api/v1/projects/").is_empty());
}

#[test]
fn council_is_asked_once_and_the_repositories_cache_keeps_its_shape() {
    let world = world("main", |t| {
        project(&t.upstream.display().to_string(), "main")
    });
    let proj = &world.trees.proj;
    fs::write(proj.join("src/b.py"), "b = 1\n").unwrap();
    read(&world, "src/a.py", "toolu_1");
    read(&world, "src/b.py", "toolu_2");
    let shared = world.trees.shared.clone();
    assert_eq!(bases(&world), [shared.clone(), shared]);
    assert_eq!(asked(&world, "GET /api/v1/projects/p-1 ").len(), 1);
    let projects = state_root(&world.sandbox).join("_projects");
    let names = fs::read_to_string(projects.join("cache-repositories-p-1")).unwrap();
    let rows: Vec<&str> = names.lines().collect();
    assert_eq!(rows.len(), 1, "{names:?}");
    assert_eq!(
        rows[0].matches('\t').count(),
        1,
        "<identity><TAB><name>: {names:?}"
    );
    assert!(rows[0].ends_with("\tproj"), "{names:?}");
}

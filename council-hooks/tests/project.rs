//! Which project a directory is, found by the program and by the real `common.sh`
//! (`hook_resolve_project`) on the same machine: the same cache file, the same question to
//! mcp-server, the same answer kept. Both read the hooks' own `config.json` (its `projects` is
//! empty); the config's override is held by the program's own test below.

mod support;

use std::fs;
use std::io::{Read, Write};
use std::net::TcpListener;
use std::path::{Path, PathBuf};
use std::process::Command;
use std::sync::{Arc, Mutex};
use std::thread;
use std::time::{Duration, SystemTime};

use council_hooks::budget::Budget;
use council_hooks::config::Config;
use council_hooks::http::Http;
use council_hooks::log::HookLog;
use council_hooks::project::{self, Ask, Project};
use support::{hook_dir, stdout, Sandbox};

/// mcp-server's project lookup: answers `status` and `body` to every request, and writes down each
/// request's target (`/mcp/hooks/project?…`).
struct Lookup {
    url: String,
    asked: Arc<Mutex<Vec<String>>>,
}

fn lookup(status: u16, body: &'static str) -> Lookup {
    let listener = TcpListener::bind("127.0.0.1:0").unwrap();
    let url = format!("http://{}/mcp", listener.local_addr().unwrap());
    let asked = Arc::new(Mutex::new(Vec::new()));
    let seen = Arc::clone(&asked);
    thread::spawn(move || {
        for mut stream in listener.incoming().flatten() {
            let mut buffer = [0_u8; 4096];
            let read = stream.read(&mut buffer).unwrap_or(0);
            let head = String::from_utf8_lossy(&buffer[..read]).into_owned();
            let target = head.split_whitespace().nth(1).unwrap_or("").to_owned();
            seen.lock().unwrap().push(target);
            let reply = format!(
                "HTTP/1.1 {status} X\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}",
                body.len()
            );
            let _ = stream.write_all(reply.as_bytes());
        }
    });
    Lookup { url, asked }
}

fn checkout(sandbox: &Sandbox, name: &str, origin: Option<&str>) -> PathBuf {
    let dir = sandbox.path().join("work").join(name);
    fs::create_dir_all(&dir).unwrap();
    let git = |args: &[&str]| {
        assert!(Command::new("git")
            .arg("-C")
            .arg(&dir)
            .args(args)
            .status()
            .unwrap()
            .success())
    };
    git(&["init", "-q"]);
    if let Some(address) = origin {
        git(&["remote", "add", "origin", address]);
    }
    dir
}

fn program(sandbox: &Sandbox, dir: &Path) -> Option<Project> {
    let env = sandbox.env();
    let config = Config::load(&env, &hook_dir().join("config.json"));
    let log = HookLog::start("project-parity", &env);
    let state_root = PathBuf::from(sandbox.var("AI_COUNCIL_STATE_ROOT"));
    let http = Http::new(&config);
    let ask = Ask {
        env: &env,
        config: &config,
        state_root: &state_root,
        http: &http,
        budget: &Budget::unbounded(),
        log: &log,
    };
    project::resolve(&ask, dir)
}

fn bash(sandbox: &Sandbox, dir: &Path) -> String {
    let script = "hook_resolve_project \"$1\"; printf '%s|%s' \"$AI_COUNCIL_PROJECT_ID\" \"${AI_COUNCIL_REPO_PREFIX:-}\"";
    stdout(&sandbox.bash(script, &[dir.to_str().unwrap()]))
}

fn spelt(found: Option<Project>) -> String {
    found.map_or("|".to_owned(), |p| {
        format!("{}|{}", p.id, p.repo_prefix.unwrap_or_default())
    })
}

fn sandbox_for(server: &Lookup) -> Sandbox {
    let mut sandbox = Sandbox::new();
    sandbox.set("AI_COUNCIL_MCP_URL", &server.url);
    sandbox.set("AI_COUNCIL_API_TOKEN", "aic_parity");
    sandbox
}

fn cache_of(sandbox: &Sandbox, dir: &Path, name: &str) -> PathBuf {
    project::resolution_file(Path::new(&sandbox.var("AI_COUNCIL_STATE_ROOT")), dir, name)
}

#[test]
fn a_directory_with_a_remote_is_asked_about_and_kept_as_bash_keeps_it() {
    let server = lookup(
        200,
        r#"{"project_id": "p-1234", "repository": "ai-council", "matched_by": "remote"}"#,
    );
    let sandbox = sandbox_for(&server);
    let dir = checkout(
        &sandbox,
        "my.project",
        Some("git@github.com:Owner/Repo.git"),
    );
    assert_eq!(bash(&sandbox, &dir), "p-1234|ai-council");
    let cache = cache_of(&sandbox, &dir, "my.project");
    assert_eq!(
        fs::read_to_string(&cache).unwrap(),
        "p-1234 ai-council",
        "bash's cache is where the program looks"
    );
    fs::remove_file(&cache).unwrap();
    assert_eq!(spelt(program(&sandbox, &dir)), "p-1234|ai-council");
    assert_eq!(fs::read_to_string(&cache).unwrap(), "p-1234 ai-council");
    let asked = server.asked.lock().unwrap().clone();
    assert_eq!(asked.len(), 2, "{asked:?}");
    assert_eq!(asked[0], asked[1], "the program asks what bash asks");
    assert!(
        asked[0].starts_with("/mcp/hooks/project?name=my.project&remote=") && asked[0].len() > 50,
        "{asked:?}"
    );
}

#[test]
fn a_named_project_sends_no_remote_and_both_ask_alike() {
    let server = lookup(200, r#"{"project_id": "p-9", "repository": null}"#);
    let mut sandbox = sandbox_for(&server);
    sandbox.set("AI_COUNCIL_PROJECT_NAME", "team/one & two é");
    let dir = checkout(&sandbox, "task-1", Some("https://github.com/o/r"));
    assert_eq!(bash(&sandbox, &dir), "p-9|");
    fs::remove_file(cache_of(&sandbox, &dir, "team/one & two é")).unwrap();
    assert_eq!(spelt(program(&sandbox, &dir)), "p-9|");
    let asked = server.asked.lock().unwrap().clone();
    assert_eq!(asked, vec![asked[0].clone(), asked[0].clone()]);
    assert_eq!(
        asked[0],
        "/mcp/hooks/project?name=team/one%20%26%20two%20%C3%A9&remote="
    );
}

#[test]
fn a_fresh_cache_is_the_answer_and_a_stale_one_is_asked_again() {
    let server = lookup(200, r#"{"project_id": "p-new"}"#);
    let sandbox = sandbox_for(&server);
    let dir = checkout(&sandbox, "cached", None);
    let cache = cache_of(&sandbox, &dir, "cached");
    fs::create_dir_all(cache.parent().unwrap()).unwrap();
    fs::write(&cache, "p-old repo").unwrap();
    assert_eq!(spelt(program(&sandbox, &dir)), "p-old|repo");
    assert!(
        server.asked.lock().unwrap().is_empty(),
        "a fresh cache was asked about"
    );
    let old = SystemTime::now() - Duration::from_secs(11 * 60);
    fs::File::options()
        .write(true)
        .open(&cache)
        .unwrap()
        .set_modified(old)
        .unwrap();
    assert_eq!(spelt(program(&sandbox, &dir)), "p-new|");
    assert_eq!(server.asked.lock().unwrap().len(), 1);
}

#[test]
fn a_refusal_or_an_answer_without_an_id_is_no_project_for_both() {
    for (status, body) in [
        (404, r#"{"error": "no project"}"#),
        (401, r#"{"code": "no_visible_project_match"}"#),
        (200, r#"{"project_id": "bad id!"}"#),
    ] {
        let server = lookup(status, body);
        let sandbox = sandbox_for(&server);
        let dir = checkout(&sandbox, "nowhere", None);
        assert_eq!(bash(&sandbox, &dir), "|", "bash, {status} {body}");
        assert_eq!(
            spelt(program(&sandbox, &dir)),
            "|",
            "program, {status} {body}"
        );
        assert!(
            !cache_of(&sandbox, &dir, "nowhere").exists(),
            "a refusal was cached"
        );
        assert_eq!(spelt(program(&sandbox, &dir)), "|");
        assert_eq!(server.asked.lock().unwrap().len(), 3, "the program retries");
    }
}

#[test]
fn without_a_token_nothing_is_asked() {
    let server = lookup(200, r#"{"project_id": "p-1"}"#);
    let mut sandbox = sandbox_for(&server);
    sandbox.set("AI_COUNCIL_API_TOKEN", "");
    let dir = checkout(&sandbox, "tokenless", None);
    assert_eq!(spelt(program(&sandbox, &dir)), "|");
    assert!(server.asked.lock().unwrap().is_empty());
}

#[test]
fn the_cache_file_is_the_one_common_sh_names() {
    let sandbox = Sandbox::new();
    let long = format!("/{}", "deep/".repeat(60));
    // Between the threshold (200) and twice it: only the threshold itself decides this one.
    let middling = format!("/{}", "d/".repeat(120));
    for (dir, name) in [
        ("/home/u/my.project", "my.project"),
        ("/x/y", "team/with slash"),
        (long.as_str(), "deep"),
        (middling.as_str(), "middling"),
        ("/дом/код", "код"),
    ] {
        let bash =
            stdout(&sandbox.bash("hook_project_resolution_file \"$1\" \"$2\"", &[dir, name]));
        let program = project::resolution_file(
            Path::new(&sandbox.var("AI_COUNCIL_STATE_ROOT")),
            Path::new(dir),
            name,
        );
        assert_eq!(
            program.display().to_string(),
            bash.trim_end(),
            "{dir} {name}"
        );
    }
}

#[test]
fn the_config_names_the_project_before_anything_is_asked() {
    let server = lookup(200, r#"{"project_id": "p-asked"}"#);
    let sandbox = sandbox_for(&server);
    let file = sandbox.path().join("config.json");
    fs::write(&file, r#"{"projects": {"my.project": "p-from-config"}}"#).unwrap();
    let env = sandbox.env();
    let config = Config::load(&env, &file);
    let log = HookLog::start("project-parity", &env);
    let state_root = PathBuf::from(sandbox.var("AI_COUNCIL_STATE_ROOT"));
    let http = Http::new(&config);
    let ask = Ask {
        env: &env,
        config: &config,
        state_root: &state_root,
        http: &http,
        budget: &Budget::unbounded(),
        log: &log,
    };
    let dir = checkout(&sandbox, "my.project", None);
    assert_eq!(spelt(project::resolve(&ask, &dir)), "p-from-config|");
    assert!(server.asked.lock().unwrap().is_empty());
}

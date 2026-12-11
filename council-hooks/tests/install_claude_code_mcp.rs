//! `council-hooks install claude-code mcp --mcp-url <url>`: the `ai-council` server at Claude Code's
//! user scope — through the program's own session bridge when a probe of it reaches Council, the
//! direct HTTP form otherwise — and the `.mcp.json` copies that would shadow it. Every case reads
//! the user config back: the CLI's exit code was once taken for a registration it never wrote.

mod support;

use std::fs;
use std::path::{Path, PathBuf};
use std::process::{Command, Output};

use serde_json::{json, Value};

use support::council::Council;
use support::{stdout, Sandbox};

const INITIALIZED: &str = r#"{"jsonrpc":"2.0","id":0,"result":{"protocolVersion":"2025-11-25"}}"#;
const NOBODY: &str = "http://127.0.0.1:9/mcp";

struct World {
    sandbox: Sandbox,
    bin: PathBuf,
}

impl World {
    /// A sandbox with the program where an install puts it, a key, and no `claude` on PATH.
    fn new() -> Self {
        let mut sandbox = Sandbox::new();
        let bin = sandbox.path().join("bin");
        fs::create_dir_all(&bin).unwrap();
        sandbox.set("PATH", &format!("{}:/usr/bin:/bin", bin.display()));
        sandbox.set("AI_COUNCIL_API_TOKEN", "aic_test");
        let outcomes = sandbox.path().join("outcomes.tsv");
        sandbox.set("AC_LEVEL_OUTCOMES", &outcomes.display().to_string());
        let world = Self { sandbox, bin };
        let program = world.program();
        fs::create_dir_all(program.parent().unwrap()).unwrap();
        support::copy_program(&program);
        world
    }

    fn home(&self) -> PathBuf {
        PathBuf::from(self.sandbox.var("HOME"))
    }

    fn program(&self) -> PathBuf {
        self.home()
            .join(".claude/hooks/ai-council-bin/council-hooks")
    }

    fn user_config(&self) -> PathBuf {
        self.home().join(".claude.json")
    }

    /// A `claude` on PATH that writes its arguments down and answers `body`.
    fn fake_claude(&self, body: &str) -> PathBuf {
        let log = self.sandbox.path().join("claude-args.log");
        let path = self.bin.join("claude");
        let script = format!(
            "#!/bin/sh\nprintf '%s\\n' \"$*\" >> '{}'\n{body}\nexit 0\n",
            log.display()
        );
        support::write_executable(&path, &script);
        log
    }

    fn run_in(&self, cwd: &Path, url: &str, extra: &[&str]) -> Output {
        let mut args = vec!["install", "claude-code", "mcp", "--mcp-url", url];
        args.extend(extra);
        Command::new(env!("CARGO_BIN_EXE_council-hooks"))
            .args(&args)
            .current_dir(cwd)
            .env_clear()
            .envs(self.sandbox.vars().iter().map(|(k, v)| (k, v)))
            .output()
            .unwrap()
    }

    fn ok_in(&self, cwd: &Path, url: &str) -> (String, String) {
        let out = self.run_in(cwd, url, &[]);
        let (said, err) = (
            stdout(&out),
            String::from_utf8_lossy(&out.stderr).into_owned(),
        );
        assert_eq!(out.status.code(), Some(0), "{said}{err}");
        (said, err)
    }

    fn ok(&self, url: &str) -> (String, String) {
        self.ok_in(&self.home(), url)
    }

    fn server(&self) -> Value {
        let doc: Value =
            serde_json::from_str(&fs::read_to_string(self.user_config()).unwrap()).unwrap();
        doc["mcpServers"]["ai-council"].clone()
    }

    fn outcomes(&self) -> String {
        fs::read_to_string(self.sandbox.var("AC_LEVEL_OUTCOMES")).unwrap_or_default()
    }
}

fn council() -> (Council, String) {
    let (council, url) = Council::serve(&[("POST /mcp", INITIALIZED)]);
    (council, format!("{url}/mcp"))
}

fn write_json(path: &Path, doc: &Value) -> Vec<u8> {
    fs::create_dir_all(path.parent().unwrap()).unwrap();
    fs::write(
        path,
        format!("{}\n", serde_json::to_string_pretty(doc).unwrap()),
    )
    .unwrap();
    fs::read(path).unwrap()
}

fn old_installer_copy(url: &str) -> Value {
    json!({"mcpServers": {"ai-council": {
        "type": "http", "url": url,
        "headers": {"Authorization": "Bearer ${AI_COUNCIL_API_TOKEN}"},
    }}})
}

fn backups(dir: &Path) -> Vec<PathBuf> {
    let mut found: Vec<PathBuf> = fs::read_dir(dir)
        .unwrap()
        .flatten()
        .map(|entry| entry.path())
        .filter(|path| {
            path.file_name().is_some_and(|name| {
                name.to_string_lossy()
                    .starts_with(".mcp.json.ai-council-backup-")
            })
        })
        .collect();
    found.sort();
    found
}

fn git(dir: &Path, args: &[&str]) {
    let done = Command::new("git")
        .args(["-c", "user.email=t@example.com", "-c", "user.name=t", "-C"])
        .arg(dir)
        .args(args)
        .env_remove("GIT_DIR")
        .env_remove("GIT_WORK_TREE")
        .output()
        .unwrap();
    assert!(
        done.status.success(),
        "{}",
        String::from_utf8_lossy(&done.stderr)
    );
}

#[test]
fn a_bridge_that_reaches_council_is_registered_as_the_stdio_child() {
    let world = World::new();
    let (council, url) = council();

    let (said, _) = world.ok(&url);

    let server = world.server();
    assert_eq!(server["type"], "stdio", "{server}");
    assert_eq!(server["command"], world.program().display().to_string());
    assert_eq!(server["args"], json!(["mcp-bridge"]));
    assert_eq!(server["env"]["AI_COUNCIL_MCP_URL"], url);
    assert_eq!(server["env"]["AI_COUNCIL_MCP_TOKEN"], "Bearer aic_test");
    assert!(
        said.contains("registered at USER scope via the session bridge"),
        "{said}"
    );
    assert!(
        council
            .asked()
            .iter()
            .any(|asked| asked.line.starts_with("POST /mcp") && asked.auth == "Bearer aic_test"),
        "the probe never reached Council with the key: {:?}",
        council.asked()
    );
    assert_eq!(
        world.outcomes(),
        format!("claude-code\tmcp\tok\t{}\n", world.user_config().display())
    );
}

#[cfg(unix)]
#[test]
fn a_bridge_that_cannot_be_started_is_named_apart_from_one_that_ran_out_of_time() {
    use std::os::unix::fs::PermissionsExt;
    let world = World::new();
    fs::set_permissions(world.program(), fs::Permissions::from_mode(0o644)).unwrap();
    let (_council, url) = council();

    let (_, err) = world.ok(&url);

    assert_eq!(world.server()["type"], "http", "{err}");
    assert!(
        err.contains("the bridge could not be started") && err.contains("os error 13"),
        "the probe must say why the program did not run, not guess at a timeout:\n{err}"
    );
    assert!(!err.contains("within 30 s"), "{err}");
    the_level_is_installed_but_said_to_work_partly(&world.outcomes(), "os error 13");
}

#[test]
fn a_probe_that_fails_registers_the_http_form_and_says_what_is_lost() {
    let world = World::new();

    let (said, err) = world.ok(NOBODY);

    let server = world.server();
    assert_eq!(
        server["type"], "http",
        "a probe that failed left a stdio registration: {server}"
    );
    assert_eq!(server["url"], NOBODY);
    assert!(err.contains("MCP bridge probe failed"), "{err}");
    assert!(
        format!("{said}{err}").contains("UNATTRIBUTED"),
        "{said}{err}"
    );
    the_level_is_installed_but_said_to_work_partly(&world.outcomes(), "Nothing answered at ");
}

/// One `partly` line for Claude Code's MCP: what does not work, why in the person's terms (or the
/// check's own words where Council has none), and what to do, in one sentence.
fn the_level_is_installed_but_said_to_work_partly(outcomes: &str, cause: &str) {
    let lines: Vec<&str> = outcomes.lines().collect();
    assert_eq!(lines.len(), 1, "{outcomes}");
    let fields: Vec<&str> = lines[0].splitn(4, '\t').collect();
    assert_eq!(
        fields[..3],
        ["claude-code", "mcp", "partly"],
        "an unattributed MCP was recorded as working fully: {outcomes}"
    );
    let what = fields[3];
    assert!(what.contains("not tied to the session"), "{what}");
    assert!(what.contains(cause), "the probe's cause is lost: {what}");
    assert!(what.contains("Profile → API Keys"), "no action: {what}");
}

#[test]
fn the_http_escape_hatch_declares_the_session_and_a_person_s_run() {
    let mut world = World::new();
    world.sandbox.set("AI_COUNCIL_MCP_TRANSPORT", "http");
    let (council, url) = council();

    world.ok(&url);

    let server = world.server();
    assert_eq!(server["type"], "http");
    assert_eq!(server["url"], url);
    let headers = &server["headers"];
    assert_eq!(headers["Authorization"], "Bearer aic_test");
    assert_eq!(
        headers["X-AI-Council-Session-ID"],
        "${CLAUDE_CODE_SESSION_ID:-}"
    );
    assert_eq!(headers["X-AI-Council-Run-Kind"], "interactive");
    assert!(
        council.asked().is_empty(),
        "the escape hatch still probed the bridge"
    );
    assert_eq!(
        world.outcomes(),
        format!("claude-code\tmcp\tok\t{}\n", world.user_config().display()),
        "the person's own choice of the HTTP form is not a problem of the computer"
    );
}

#[test]
fn the_key_is_read_from_claude_code_s_settings_when_the_run_has_none() {
    let mut world = World::new();
    world.sandbox.set("AI_COUNCIL_API_TOKEN", "");
    write_json(
        &world.home().join(".claude/settings.json"),
        &json!({"env": {"AI_COUNCIL_API_TOKEN": "aic_from_settings"}}),
    );

    world.ok(NOBODY);

    assert_eq!(
        world.server()["headers"]["Authorization"],
        "Bearer aic_from_settings"
    );
}

#[test]
fn without_a_key_the_placeholder_is_registered_and_said() {
    let mut world = World::new();
    world.sandbox.set("AI_COUNCIL_API_TOKEN", "");

    let (_, err) = world.ok(NOBODY);

    assert_eq!(
        world.server()["headers"]["Authorization"],
        "Bearer ${AI_COUNCIL_API_TOKEN}"
    );
    assert!(
        err.contains("no AI_COUNCIL_API_TOKEN available to embed"),
        "{err}"
    );
}

#[test]
fn the_cli_is_asked_first_with_the_name_before_its_variables() {
    let world = World::new();
    let log = world.fake_claude("");
    let (_council, url) = council();

    world.ok(&url);

    let asked = fs::read_to_string(log).unwrap();
    let program = world.program().display().to_string();
    assert!(
        asked.contains("mcp remove --scope user ai-council"),
        "{asked}"
    );
    assert!(
        asked.contains(&format!(
            "mcp add --scope user ai-council -e AI_COUNCIL_MCP_URL={url} -e AI_COUNCIL_MCP_TOKEN=Bearer aic_test -- {program} mcp-bridge"
        )),
        "`--env` is variadic: a name after it is read as another variable\n{asked}"
    );
}

#[test]
fn a_cli_that_claims_a_registration_it_did_not_write_is_caught_and_the_file_is_written() {
    let world = World::new();
    world.fake_claude(
        r#"[ "$1 $2" = "mcp add" ] && echo "Added stdio MCP server ai-council to user config""#,
    );
    let (_council, url) = council();

    let (said, err) = world.ok(&url);

    assert!(err.contains("reported success, but"), "{err}");
    assert_eq!(world.server()["type"], "stdio", "{err}");
    assert!(said.contains("via the session bridge"), "{said}");
}

#[test]
fn a_cli_registration_that_landed_is_left_to_the_cli() {
    let world = World::new();
    let config = world.user_config();
    let program = world.program().display().to_string();
    world.fake_claude(&format!(
        r#"[ "$1 $2" = "mcp add" ] && printf '%s' '{{"mcpServers":{{"ai-council":{{"type":"stdio","command":"{program}","args":["mcp-bridge"],"by":"cli"}}}}}}' > '{}'"#,
        config.display()
    ));
    let (_council, url) = council();

    let (_, err) = world.ok(&url);

    assert!(!err.contains("falling back"), "{err}");
    assert_eq!(
        world.server()["by"],
        "cli",
        "the direct edit overwrote what the CLI wrote"
    );
}

#[test]
fn the_direct_edit_keeps_the_rest_of_the_user_config_in_its_order() {
    let world = World::new();
    write_json(
        &world.user_config(),
        &json!({"numStartups": 3, "mcpServers": {"other": {"command": "x"}}, "zeta": "kept — ü"}),
    );

    world.ok(NOBODY);

    let text = fs::read_to_string(world.user_config()).unwrap();
    let doc: Value = serde_json::from_str(&text).unwrap();
    let keys: Vec<&String> = doc.as_object().unwrap().keys().collect();
    assert_eq!(keys, ["numStartups", "mcpServers", "zeta"], "{text}");
    assert_eq!(doc["zeta"], "kept — ü");
    assert_eq!(doc["mcpServers"]["other"], json!({"command": "x"}));
    assert_eq!(doc["mcpServers"]["ai-council"]["type"], "http");
}

#[test]
fn a_user_config_that_cannot_be_written_is_refused_and_its_shadow_stays() {
    let world = World::new();
    fs::create_dir_all(world.user_config()).unwrap();
    let session = world.home().join("work/project");
    fs::create_dir_all(&session).unwrap();
    let stale = write_json(&world.home().join(".mcp.json"), &old_installer_copy(NOBODY));

    let out = world.run_in(&session, NOBODY, &[]);
    let err = String::from_utf8_lossy(&out.stderr);

    assert_eq!(out.status.code(), Some(0), "{err}");
    assert!(err.contains("failed to register"), "{err}");
    assert_eq!(fs::read(world.home().join(".mcp.json")).unwrap(), stale);
    assert!(backups(&world.home()).is_empty());
    assert!(err.contains("did not succeed"), "{err}");
    assert!(
        world.outcomes().starts_with("claude-code\tmcp\trefused\t"),
        "{}",
        world.outcomes()
    );
}

/// From home down: the old installer's own file; the same Council (a trailing slash is the same
/// address) beside another server; the same Council, to be committed; another Council; the bridge
/// itself; no ai-council at all.
fn cases(url: &str) -> [Value; 6] {
    let mut beside = old_installer_copy(&format!("{url}/"));
    beside["mcpServers"]["playwright"] = json!({"command": "npx", "args": ["@playwright/mcp"]});
    let bridge = json!({"mcpServers": {"ai-council": {
        "command": "/opt/hooks/ai-council-bin/council-hooks", "args": ["mcp-bridge"],
    }}});
    [
        old_installer_copy(url),
        beside,
        old_installer_copy(url),
        old_installer_copy("http://localhost:8090/mcp"),
        bridge,
        json!({"mcpServers": {"other": {"command": "x"}}}),
    ]
}

/// The copies a session six directories deep sits under, each a case of the rule, and the bytes of
/// each as planted.
struct Planted {
    home: PathBuf,
    work: PathBuf,
    team: PathBuf,
    project: PathBuf,
    sub: PathBuf,
    session: PathBuf,
    bytes: Vec<Vec<u8>>,
}

impl Planted {
    fn new(home: &Path, url: &str) -> Self {
        let work = home.join("work");
        let team = work.join("team");
        let project = team.join("project");
        let sub = project.join("sub");
        let session = sub.join("deeper");
        fs::create_dir_all(&session).unwrap();
        let dirs = [home, &work, &team, &project, &sub, &session];
        let bytes = dirs
            .iter()
            .zip(cases(url))
            .map(|(dir, doc)| write_json(&dir.join(".mcp.json"), &doc))
            .collect();
        git(&team, &["init", "-q"]);
        git(&team, &["add", ".mcp.json"]);
        git(&team, &["commit", "-q", "-m", "mcp"]);
        Self {
            home: home.to_path_buf(),
            work,
            team,
            project,
            sub,
            session,
            bytes,
        }
    }

    fn assert_ours_cleared(&self, said: &str, err: &str) {
        assert!(
            !self.home.join(".mcp.json").exists(),
            "the old installer's copy in home survived\n{err}"
        );
        let [home_backup] = backups(&self.home).try_into().unwrap();
        assert_eq!(
            fs::read(home_backup).unwrap(),
            self.bytes[0],
            "the backup is the file as it was"
        );
        let after: Value =
            serde_json::from_str(&fs::read_to_string(self.work.join(".mcp.json")).unwrap())
                .unwrap();
        let left: Vec<&String> = after["mcpServers"].as_object().unwrap().keys().collect();
        assert_eq!(left, ["playwright"], "only OUR entry may go");
        let [work_backup] = backups(&self.work).try_into().unwrap();
        assert_eq!(fs::read(work_backup).unwrap(), self.bytes[1]);
        for fixed in [self.home.join(".mcp.json"), self.work.join(".mcp.json")] {
            assert!(
                said.contains(&format!("[fixed] {}", fixed.display())),
                "{said}"
            );
        }
    }

    fn assert_the_rest_left(&self, said: &str, err: &str) {
        let (team, project) = (self.team.join(".mcp.json"), self.project.join(".mcp.json"));
        assert_eq!(
            fs::read(&team).unwrap(),
            self.bytes[2],
            "a committed file was edited"
        );
        assert_eq!(
            fs::read(&project).unwrap(),
            self.bytes[3],
            "another Council's entry was edited"
        );
        assert!(backups(&self.team).is_empty() && backups(&self.project).is_empty());
        assert!(
            err.contains(&team.display().to_string()) && err.contains("git tracks it"),
            "{err}"
        );
        assert!(
            err.contains(&project.display().to_string()) && err.contains("localhost:8090"),
            "{err}"
        );
        for (dir, bytes) in [(&self.sub, &self.bytes[4]), (&self.session, &self.bytes[5])] {
            let quiet = dir.join(".mcp.json");
            assert_eq!(&fs::read(&quiet).unwrap(), bytes);
            let shown = quiet.display().to_string();
            assert!(
                !said.contains(&shown) && !err.contains(&shown),
                "{shown} is not a shadowing copy"
            );
        }
    }
}

#[test]
fn stale_copies_above_the_session_are_cleared_and_every_other_one_is_reported() {
    let world = World::new();
    let (_council, url) = council();
    let planted = Planted::new(&world.home(), &url);

    let (said, err) = world.ok_in(&planted.session, &url);

    assert_eq!(
        world.server()["type"],
        "stdio",
        "control: the bridge went in first"
    );
    planted.assert_ours_cleared(&said, &err);
    planted.assert_the_rest_left(&said, &err);
}

#[cfg(unix)]
#[test]
fn a_shadow_that_is_a_link_is_reported_and_its_target_left_alone() {
    let world = World::new();
    let target = world.sandbox.path().join("elsewhere.json");
    let original = write_json(&target, &old_installer_copy(NOBODY));
    std::os::unix::fs::symlink(&target, world.home().join(".mcp.json")).unwrap();

    let (_, err) = world.ok(NOBODY);

    assert!(err.contains("it is a symlink"), "{err}");
    assert_eq!(fs::read(&target).unwrap(), original);
}

#[test]
fn a_checkout_install_walks_from_the_checkout_too() {
    let world = World::new();
    let scripts = world.sandbox.path().join("checkout/scripts");
    fs::create_dir_all(&scripts).unwrap();
    let in_checkout = scripts.parent().unwrap().join(".mcp.json");
    write_json(&in_checkout, &old_installer_copy(NOBODY));
    let elsewhere = world.sandbox.path().join("cwd");
    fs::create_dir_all(&elsewhere).unwrap();

    let link = scripts.display().to_string();
    let out = world.run_in(&elsewhere, NOBODY, &["--link", &link]);

    assert_eq!(
        out.status.code(),
        Some(0),
        "{}",
        String::from_utf8_lossy(&out.stderr)
    );
    assert!(
        !in_checkout.exists(),
        "the checkout's stale copy was not found"
    );
}

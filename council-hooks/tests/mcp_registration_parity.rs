//! `mcp_registration` against the Python it ports: `_mcp_registration` embedded in `kb-gate.sh` at
//! the commit below (read with `git show`), run by `python3` on the same files and environment.
//! Each scenario writes its own home, config directory and project tree; both sides answer either
//! "not registered" (the reference's exit 1) or `<sentence>\x1f<api address>`. The address rules
//! are compared on their own over a list of URLs, against the reference's own `address`.

use std::fs;
use std::path::{Path, PathBuf};
use std::process::Command;

use council_hooks::env::Env;
use council_hooks::mcp_registration::{address, claude_code};
use serde_json::json;
use std::io::Write;

const REFERENCE: &str = "16a1ad7c";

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
    let from = script.find("_mcp_registration() {").expect("the function");
    let body = script[from..]
        .split("<<'PYEOF'")
        .nth(1)
        .and_then(|s| s.split("\nPYEOF").next())
        .expect("its heredoc");
    body[body.find('\n').unwrap() + 1..].to_owned()
}

fn scratch(name: &str) -> PathBuf {
    static NEXT: std::sync::atomic::AtomicUsize = std::sync::atomic::AtomicUsize::new(0);
    let n = NEXT.fetch_add(1, std::sync::atomic::Ordering::SeqCst);
    let dir =
        std::env::temp_dir().join(format!("mcp-reg-parity-{}-{n}-{name}", std::process::id()));
    let _ = fs::remove_dir_all(&dir);
    fs::create_dir_all(&dir).unwrap();
    dir
}

/// One scenario: its name, the files written under its root, the variables, and the project
/// directory as the hook is handed it (relative to the root unless it starts with `/`, `@` or `.`).
/// `@` anywhere stands for the scenario's root.
type Scenario = (
    &'static str,
    &'static [(&'static str, &'static str)],
    &'static [(&'static str, &'static str)],
    &'static str,
);

const SCENARIOS: &[Scenario] = &[
    (r#"nothing"#, &[], &[], r#"work/proj"#),
    (
        r#"user"#,
        &[(
            r#"home/.claude.json"#,
            r#"{"mcpServers":{"ai-council":{"type":"http","url":"http://u:secret@Council.example:8090/mcp?token=x"}}}"#,
        )],
        &[],
        r#"work/proj"#,
    ),
    (
        r#"local beats user"#,
        &[(
            r#"home/.claude.json"#,
            r#"{"projects":{"@/work/proj":{"mcpServers":{"ai-council":{"type":"http","url":"http://local:2/mcp"}}}},"mcpServers":{"ai-council":{"type":"http","url":"http://user-scope:1/mcp"}}}"#,
        )],
        &[],
        r#"work/proj"#,
    ),
    (
        r#"local, trailing slash"#,
        &[(
            r#"home/.claude.json"#,
            r#"{"projects":{"@/work/proj":{"mcpServers":{"ai-council":{"type":"http","url":"http://local:2/mcp"}}}},"mcpServers":{"ai-council":{"type":"http","url":"http://user-scope:1/mcp"}}}"#,
        )],
        &[],
        r#"@/work/proj/"#,
    ),
    (
        r#"local, dot segments"#,
        &[(
            r#"home/.claude.json"#,
            r#"{"projects":{"@/work/proj":{"mcpServers":{"ai-council":{"type":"http","url":"http://local:2/mcp"}}}},"mcpServers":{"ai-council":{"type":"http","url":"http://user-scope:1/mcp"}}}"#,
        )],
        &[],
        r#"@/work/x/../proj/."#,
    ),
    (
        r#"parent .mcp.json beats user"#,
        &[
            (
                r#"home/.claude.json"#,
                r#"{"mcpServers":{"ai-council":{"type":"http","url":"http://user:1/"}}}"#,
            ),
            (
                r#"work/.mcp.json"#,
                r#"{"mcpServers":{"ai-council":{"type":"http","url":"https://above/mcp"}}}"#,
            ),
        ],
        &[],
        r#"work/proj"#,
    ),
    (
        r#"nearest .mcp.json"#,
        &[
            (
                r#"work/.mcp.json"#,
                r#"{"mcpServers":{"ai-council":{"type":"http","url":"https://above/"}}}"#,
            ),
            (
                r#"work/proj/.mcp.json"#,
                r#"{"mcpServers":{"ai-council":{"type":"http","url":"https://here/"}}}"#,
            ),
        ],
        &[],
        r#"work/proj"#,
    ),
    (
        r#"config dir"#,
        &[
            (
                r#"cfg/.claude.json"#,
                r#"{"mcpServers":{"ai-council":{"type":"http","url":"http://cfg:3/"}}}"#,
            ),
            (
                r#"home/.claude.json"#,
                r#"{"mcpServers":{"ai-council":{"type":"http","url":"http://home:4/"}}}"#,
            ),
        ],
        &[(r#"CLAUDE_CONFIG_DIR"#, r#"@/cfg"#)],
        r#"work/proj"#,
    ),
    (
        r#"config dir, empty"#,
        &[(
            r#"home/.claude.json"#,
            r#"{"mcpServers":{"ai-council":{"type":"http","url":"http://home:4/"}}}"#,
        )],
        &[(r#"CLAUDE_CONFIG_DIR"#, r#""#)],
        r#"work/proj"#,
    ),
    (
        r#"config dir with slash"#,
        &[(
            r#"cfg/.claude.json"#,
            r#"{"mcpServers":{"ai-council":{"type":"http","url":"http://cfg:3/"}}}"#,
        )],
        &[(r#"CLAUDE_CONFIG_DIR"#, r#"@/cfg/"#)],
        r#"work/proj"#,
    ),
    (
        r#"bridge with url"#,
        &[(
            r#"home/.claude.json"#,
            r#"{"mcpServers":{"ai-council":{"command":"python3","args":["/x/mcp-bridge.py"],"env":{"AI_COUNCIL_MCP_URL":"http://t:9@b:8090/mcp?k=1"}}}}"#,
        )],
        &[],
        r#"work/proj"#,
    ),
    (
        r#"bridge as command"#,
        &[(
            r#"home/.claude.json"#,
            r#"{"mcpServers":{"ai-council":{"command":"/x/mcp-bridge.py"}}}"#,
        )],
        &[],
        r#"work/proj"#,
    ),
    (
        r#"bridge, env not object"#,
        &[(
            r#"home/.claude.json"#,
            r#"{"mcpServers":{"ai-council":{"command":"/x/mcp-bridge.py","env":["x"]}}}"#,
        )],
        &[],
        r#"work/proj"#,
    ),
    (
        r#"stdio command"#,
        &[(
            r#"home/.claude.json"#,
            r#"{"mcpServers":{"ai-council":{"command":"/usr/bin/node","args":["server.js"]}}}"#,
        )],
        &[],
        r#"work/proj"#,
    ),
    (
        r#"stdio, no command"#,
        &[(
            r#"home/.claude.json"#,
            r#"{"mcpServers":{"ai-council":{"type":"stdio"}}}"#,
        )],
        &[],
        r#"work/proj"#,
    ),
    (
        r#"sse type"#,
        &[(
            r#"home/.claude.json"#,
            r#"{"mcpServers":{"ai-council":{"type":"sse","url":"http://s/sse"}}}"#,
        )],
        &[],
        r#"work/proj"#,
    ),
    (
        r#"url not a url"#,
        &[(
            r#"home/.claude.json"#,
            r#"{"mcpServers":{"ai-council":{"url":"council please"}}}"#,
        )],
        &[],
        r#"work/proj"#,
    ),
    (
        r#"url ipv4 in brackets"#,
        &[(
            r#"home/.claude.json"#,
            r#"{"mcpServers":{"ai-council":{"type":"http","url":"http://[1.2.3.4]:1/"}}}"#,
        )],
        &[],
        r#"work/proj"#,
    ),
    (
        r#"url ipv6"#,
        &[(
            r#"home/.claude.json"#,
            r#"{"mcpServers":{"ai-council":{"type":"http","url":"http://[::1]:8090/mcp"}}}"#,
        )],
        &[],
        r#"work/proj"#,
    ),
    (
        r#"url bad port"#,
        &[(
            r#"home/.claude.json"#,
            r#"{"mcpServers":{"ai-council":{"type":"http","url":"http://h:99999/"}}}"#,
        )],
        &[],
        r#"work/proj"#,
    ),
    (
        r#"entry a string"#,
        &[(
            r#"home/.claude.json"#,
            r#"{"mcpServers":{"ai-council":"ai-council"}}"#,
        )],
        &[],
        r#"work/proj"#,
    ),
    (
        r#"entry null"#,
        &[
            (
                r#"work/proj/.mcp.json"#,
                r#"{"mcpServers":{"ai-council":null}}"#,
            ),
            (
                r#"home/.claude.json"#,
                r#"{"mcpServers":{"ai-council":{"type":"http","url":"http://user/"}}}"#,
            ),
        ],
        &[],
        r#"work/proj"#,
    ),
    (
        r#"servers not object"#,
        &[(r#"home/.claude.json"#, r#"{"mcpServers":["ai-council"]}"#)],
        &[],
        r#"work/proj"#,
    ),
    (
        r#"broken json"#,
        &[
            (r#"home/.claude.json"#, r#"{not json"#),
            (
                r#"work/.mcp.json"#,
                r#"{"mcpServers":{"ai-council":{"type":"http","url":"http://above/"}}}"#,
            ),
        ],
        &[],
        r#"work/proj"#,
    ),
    (
        r#"projects not object"#,
        &[(
            r#"home/.claude.json"#,
            r#"{"projects":[1],"mcpServers":{"ai-council":{"url":"http://u/"}}}"#,
        )],
        &[],
        r#"work/proj"#,
    ),
    (
        r#"other server only"#,
        &[(
            r#"home/.claude.json"#,
            r#"{"mcpServers":{"serena":{"url":"http://s/"}}}"#,
        )],
        &[],
        r#"work/proj"#,
    ),
    (
        r#"api address"#,
        &[(
            r#"home/.claude.json"#,
            r#"{"mcpServers":{"ai-council":{"type":"http","url":"http://c/"}}}"#,
        )],
        &[(
            r#"AI_COUNCIL_URL"#,
            r#"https://k:v@Api.Example:443/base?x=1"#,
        )],
        r#"work/proj"#,
    ),
    (
        r#"api not a url"#,
        &[(
            r#"home/.claude.json"#,
            r#"{"mcpServers":{"ai-council":{"type":"http","url":"http://c/"}}}"#,
        )],
        &[(r#"AI_COUNCIL_URL"#, r#"localhost:8000"#)],
        r#"work/proj"#,
    ),
    (
        r#"relative project"#,
        &[(
            r#"home/.claude.json"#,
            r#"{"projects":{"@":{"mcpServers":{"ai-council":{"type":"http","url":"http://cwd/"}}}},"mcpServers":{"ai-council":{"type":"http","url":"http://user-scope:1/mcp"}}}"#,
        )],
        &[],
        r#"."#,
    ),
];

fn at(root: &Path, text: &str) -> String {
    text.replace('@', &root.to_string_lossy())
}

/// The scenario's variables, with `HOME` at the root's `home/` unless it names its own.
fn vars(root: &Path, scenario: &Scenario) -> Vec<(&'static str, String)> {
    let mut out: Vec<(&'static str, String)> =
        scenario.2.iter().map(|(k, v)| (*k, at(root, v))).collect();
    if !out.iter().any(|(k, _)| *k == "HOME") {
        out.push(("HOME", at(root, "@/home")));
    }
    out
}

fn project_arg(root: &Path, project: &str) -> String {
    if project.starts_with(['/', '@', '.']) {
        at(root, project)
    } else {
        root.join(project).to_string_lossy().into_owned()
    }
}

fn reference(source: &str, root: &Path, scenario: &Scenario) -> Option<String> {
    let mut command = Command::new("python3");
    command
        .args(["-c", source])
        .arg(project_arg(root, scenario.3))
        .current_dir(root);
    command
        .env_clear()
        .env("PATH", std::env::var("PATH").unwrap_or_default());
    command.envs(vars(root, scenario));
    let out = command.output().expect("python3 runs");
    let code = out.status.code();
    let stderr = String::from_utf8_lossy(&out.stderr);
    assert!(
        matches!(code, Some(0 | 1)),
        "{}: the reference failed: {stderr}",
        scenario.0
    );
    (code == Some(0)).then(|| {
        String::from_utf8(out.stdout)
            .unwrap()
            .trim_end_matches('\n')
            .to_owned()
    })
}

fn port(root: &Path, scenario: &Scenario) -> Option<String> {
    let vars = vars(root, scenario);
    let env = Env::from_pairs(vars.iter().map(|(k, v)| (*k, v.as_str())));
    let said = claude_code(&env, &project_arg(root, scenario.3), root)?;
    let api = address(env.get("AI_COUNCIL_URL").unwrap_or(""));
    Some(format!("{said}\x1f{api}"))
}

/// The scenario's tree under a fresh root.
fn lay_out(scenario: &Scenario) -> PathBuf {
    let dir = scratch("one");
    fs::create_dir_all(dir.join("home")).unwrap();
    fs::create_dir_all(dir.join("work/proj")).unwrap();
    for (path, text) in scenario.1 {
        let file = dir.join(path);
        fs::create_dir_all(file.parent().unwrap()).unwrap();
        fs::write(file, at(&dir, text)).unwrap();
    }
    dir
}

#[test]
fn every_scenario_answers_as_the_python_it_ports() {
    let source = reference_source();
    let mut differ = Vec::new();
    for scenario in SCENARIOS {
        let dir = lay_out(scenario);
        let (want, got) = (reference(&source, &dir, scenario), port(&dir, scenario));
        if want != got {
            differ.push(format!(
                "{}\n  reference {want:?}\n  port      {got:?}",
                scenario.0
            ));
        }
        let _ = fs::remove_dir_all(&dir);
    }
    assert!(
        differ.is_empty(),
        "{} scenario(s) differ:\n{}",
        differ.len(),
        differ.join("\n")
    );
}

const URLS: &[&str] = &[
    "http://localhost:8090/mcp",
    "HTTPS://Example.COM/Path",
    "http://u:p@h:080/x?q#f",
    "http://h:0/p",
    "http://h:/p",
    "http://h:65535/",
    "http://h:65536/",
    "http://h:-1/",
    "http://h:x/",
    "http://h:٣/",
    "http://[::1]/",
    "http://[::1]:1/a",
    "http://[1.2.3.4]/",
    "http://[v1.x]/",
    "http://[v.x]/",
    "http://[fe80::1%25eth0]/",
    "http://[fe80::1%]/",
    "http://a[::1]/",
    "http://[::1]x/",
    "http://[::1/",
    "http://::1]/",
    "http://u@[::1]:5/",
    "mcp://h",
    "localhost:8090",
    "//h/p",
    "h/p",
    "",
    "   ",
    " http://h/ ",
    "http://h\t/p\n",
    "1http://h/",
    "ht+tp://h/",
    "ht_tp://h/",
    "http:/h",
    "http:h",
    "http://",
    "http:///p",
    "http://H%41st/",
    "http://ÄÖ.example/",
    "http://h:8090",
    "file:///etc/hosts",
    "http://@h/",
    "http://u@/",
];

/// The reference's own `address`, run on every URL of the list.
fn reference_addresses() -> Vec<String> {
    let source = reference_source();
    let from = source.find("def address(url):").expect("address");
    let to = from
        + source[from..]
            .find("\n\n\ndef ")
            .expect("the next function");
    let program = format!(
        "import json, sys\nfrom urllib.parse import urlsplit\n{}\nfor u in json.load(sys.stdin):\n    print(json.dumps(address(u)))\n",
        &source[from..to]
    );
    let mut child = Command::new("python3")
        .args(["-c", &program])
        .stdin(std::process::Stdio::piped())
        .stdout(std::process::Stdio::piped())
        .spawn()
        .expect("python3 runs");
    child
        .stdin
        .take()
        .unwrap()
        .write_all(json!(URLS).to_string().as_bytes())
        .unwrap();
    let out = child.wait_with_output().unwrap();
    let lines = String::from_utf8(out.stdout).unwrap();
    lines
        .lines()
        .map(|l| serde_json::from_str(l).unwrap())
        .collect()
}

#[test]
fn every_address_is_rebuilt_as_the_python_rebuilds_it() {
    let want = reference_addresses();
    assert_eq!(want.len(), URLS.len(), "the reference answered every URL");
    let differ: Vec<String> = URLS
        .iter()
        .zip(&want)
        .filter(|(url, want)| address(url) != **want)
        .map(|(url, want)| format!("{url:?}: reference {want:?}, port {:?}", address(url)))
        .collect();
    assert!(
        differ.is_empty(),
        "{} address(es) differ:\n{}",
        differ.len(),
        differ.join("\n")
    );
}

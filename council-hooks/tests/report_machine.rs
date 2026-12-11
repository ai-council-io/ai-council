//! `council-hooks report-machine`: one PUT to `<Council>/api/v1/profile/machines/<id>` saying what
//! this computer's hooks install left (HK-7.4, HK-D11). It took over from `report-machine.sh`
//! (HK-3.5), so the computer is reported without python3.

mod support;

use std::fs;
use std::path::PathBuf;

use serde_json::{json, Value};
use support::council::Council;
use support::Sandbox;

fn hooks_root(sandbox: &Sandbox) -> PathBuf {
    let root = PathBuf::from(sandbox.var("HOME")).join(".claude/hooks");
    fs::create_dir_all(&root).unwrap();
    root
}

fn an_install(sandbox: &Sandbox) -> PathBuf {
    let root = hooks_root(sandbox);
    fs::write(
        root.join(".ai-council-hooks-state.json"),
        r#"{"mode":"download","program":"linux-x86_64","version":"abc123",
            "built_at":"2026-12-10T20:27:00Z","working_copy":"","program_stale":false}"#,
    )
    .unwrap();
    fs::write(
        root.join(".self-update-status"),
        "last_run=2026-11-25T10:00:00Z verdict=update-failed\n",
    )
    .unwrap();
    fs::write(
        root.join(".ai-council-install-report.json"),
        r#"{"agents":[{"id":"codex","name":"Codex","installed":["mcp"],"missing":[],"not_checked_live":[]}]}"#,
    )
    .unwrap();
    root
}

fn stderr(out: &std::process::Output) -> String {
    String::from_utf8_lossy(&out.stderr).into_owned()
}

#[test]
fn the_report_carries_what_the_install_left_under_the_person_s_key() {
    let (council, url) = Council::serve(&[]);
    let mut sandbox = Sandbox::new();
    let root = an_install(&sandbox);
    sandbox.set("AI_COUNCIL_URL", &format!("{url}/"));
    sandbox.set("AI_COUNCIL_API_TOKEN", "aic_person");
    let out = sandbox.program(&["report-machine"]);
    assert_eq!(out.status.code(), Some(0), "{}", stderr(&out));
    assert!(
        stderr(&out).starts_with("[ok] Council knows this computer ("),
        "{}",
        stderr(&out)
    );
    let asked = council.asked();
    assert_eq!(asked.len(), 1, "{asked:?}");
    let id = fs::read_to_string(root.join(".ai-council-machine-id")).unwrap();
    let id = id.trim();
    assert_eq!(id.len(), 36, "{id}");
    assert_eq!(
        asked[0].line,
        format!("PUT /api/v1/profile/machines/{id} HTTP/1.1")
    );
    assert_eq!(asked[0].auth, "Bearer aic_person");
    body_carries_the_install(&serde_json::from_str(&asked[0].body).unwrap());
}

fn body_carries_the_install(body: &Value) {
    assert_eq!(body["program"], "linux-x86_64");
    assert_eq!(body["council_version"], "abc123");
    // Which build of the program computed these numbers, and when (HK-7.50): "4 of 8" is only as
    // good as the build that wrote it.
    assert_eq!(body["built_at"], "2026-12-10T20:27:00Z");
    assert_eq!(
        body["working_copy"], "",
        "an archive install names no checkout"
    );
    assert_eq!(body["program_stale"], false);
    assert_eq!(
        body["self_update"],
        "last_run=2026-11-25T10:00:00Z verdict=update-failed"
    );
    assert_eq!(
        body["agents"],
        json!([{"id":"codex","name":"Codex","installed":["mcp"],"missing":[],"not_checked_live":[]}])
    );
    let problems = body["problems"].as_array().unwrap();
    assert_eq!(problems.len(), 1, "{problems:?}");
    assert!(problems[0]
        .as_str()
        .unwrap()
        .starts_with("the hooks did not update themselves (update-failed"));
    let platform = body["platform"].as_str().unwrap();
    assert!(platform.contains(' ') && !platform.is_empty(), "{platform}");
    assert!(!body["os_name"].as_str().unwrap().is_empty());
}

#[test]
fn the_computer_keeps_its_id_from_one_report_to_the_next() {
    let (council, url) = Council::serve(&[]);
    let mut sandbox = Sandbox::new();
    an_install(&sandbox);
    sandbox.set("AI_COUNCIL_URL", &url);
    sandbox.set("AI_COUNCIL_API_TOKEN", "aic_person");
    assert_eq!(sandbox.program(&["report-machine"]).status.code(), Some(0));
    assert_eq!(sandbox.program(&["report-machine"]).status.code(), Some(0));
    let lines: Vec<String> = council.asked().into_iter().map(|a| a.line).collect();
    assert_eq!(lines.len(), 2);
    assert_eq!(lines[0], lines[1]);
}

#[test]
fn without_the_environment_the_key_and_address_come_from_claude_code_s_settings() {
    let (council, url) = Council::serve(&[]);
    let sandbox = Sandbox::new();
    an_install(&sandbox);
    let settings = PathBuf::from(sandbox.var("HOME")).join(".claude/settings.json");
    fs::write(
        &settings,
        json!({"env": {"AI_COUNCIL_URL": url, "AI_COUNCIL_API_TOKEN": "aic_settings"}}).to_string(),
    )
    .unwrap();
    let out = sandbox.program(&["report-machine"]);
    assert_eq!(out.status.code(), Some(0), "{}", stderr(&out));
    assert_eq!(council.asked()[0].auth, "Bearer aic_settings");
}

#[test]
fn without_a_key_nothing_is_sent_and_it_says_why() {
    let (council, url) = Council::serve(&[]);
    let mut sandbox = Sandbox::new();
    an_install(&sandbox);
    sandbox.set("AI_COUNCIL_URL", &url);
    let out = sandbox.program(&["report-machine"]);
    assert_eq!(out.status.code(), Some(1));
    assert_eq!(
        stderr(&out).trim(),
        "[warn] Council was not told about this computer: no API key (AI_COUNCIL_API_TOKEN)"
    );
    assert!(council.asked().is_empty());
}

#[test]
fn a_council_that_does_not_answer_is_named() {
    let mut sandbox = Sandbox::new();
    an_install(&sandbox);
    sandbox.set("AI_COUNCIL_URL", "http://127.0.0.1:9");
    sandbox.set("AI_COUNCIL_API_TOKEN", "aic_person");
    let out = sandbox.program(&["report-machine"]);
    assert_eq!(out.status.code(), Some(1));
    assert!(
        stderr(&out).starts_with(
            "[warn] Council was not told about this computer: http://127.0.0.1:9 did not answer ("
        ),
        "{}",
        stderr(&out)
    );
}

/// `reg query` of `HKLM\SOFTWARE\Microsoft\Windows NT\CurrentVersion` as Windows Server 2022 printed
/// it (VM `win2022-scan`, 2026-11-30): every value of the key, empty ones included, then its
/// subkeys (cut to three). The values naming that one machine — product id and key, owner, install
/// time, build GUID — are replaced, keeping their type.
const WINDOWS_SERVER_2022: &str = include_str!("payloads/windows/reg-query-current-version.txt");

#[test]
fn windows_is_named_by_its_registry_with_its_version_and_build() {
    use council_hooks::report_machine::windows_name;
    assert_eq!(
        windows_name(WINDOWS_SERVER_2022).as_deref(),
        Some("Windows Server 2022 Standard Evaluation 21H2 (build 20348)")
    );
    let eleven = "    ProductName    REG_SZ    Windows 10 Pro\n    CurrentBuild    REG_SZ    22631\n    DisplayVersion    REG_SZ    23H2\n";
    assert_eq!(
        windows_name(eleven).as_deref(),
        Some("Windows 11 Pro 23H2 (build 22631)"),
        "Windows 11 calls itself Windows 10 in its registry; the build tells"
    );
    assert_eq!(
        windows_name("ERROR: The system was unable to find the specified registry key"),
        None
    );
}

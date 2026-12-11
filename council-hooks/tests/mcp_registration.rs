//! How `mcp_registration` names the registration the installer writes since HK-3.4: the hook
//! program's own stdio bridge, `<hooks>/ai-council-bin/council-hooks mcp-bridge`. The Python it
//! was ported from (`mcp_registration_parity.rs`) predates that form and called it "a stdio
//! command", which tells the reader of a refusal nothing about where the bridge forwards.

use std::fs;
use std::path::{Path, PathBuf};

use council_hooks::env::Env;
use council_hooks::mcp_registration::claude_code;

fn home_with(name: &str, registration: &str) -> PathBuf {
    let root = std::env::temp_dir().join(format!("mcp-reg-{}-{name}", std::process::id()));
    let _ = fs::remove_dir_all(&root);
    fs::create_dir_all(root.join("home")).unwrap();
    fs::create_dir_all(root.join("work")).unwrap();
    fs::write(
        root.join("home/.claude.json"),
        format!(r#"{{"mcpServers":{{"ai-council":{registration}}}}}"#),
    )
    .unwrap();
    root
}

fn said(root: &Path) -> String {
    let home = root.join("home").to_string_lossy().into_owned();
    let env = Env::from_pairs([("HOME", home.as_str())]);
    let work = root.join("work").to_string_lossy().into_owned();
    claude_code(&env, &work, root).expect("registered")
}

#[test]
fn the_program_s_bridge_is_named_with_where_it_forwards() {
    let root = home_with(
        "program",
        r#"{"type":"stdio","command":"/h/.claude/hooks/ai-council-bin/council-hooks","args":["mcp-bridge"],
            "env":{"AI_COUNCIL_MCP_URL":"http://key@council:8090/mcp?token=1","AI_COUNCIL_MCP_TOKEN":"Bearer x"}}"#,
    );
    let sentence = said(&root);
    assert!(
        sentence.starts_with(
            "the stdio bridge (council-hooks mcp-bridge), which forwards to http://council:8090/mcp"
        ),
        "{sentence}"
    );
    assert!(
        !sentence.contains("key@") && !sentence.contains("token=1"),
        "{sentence}"
    );
    let _ = fs::remove_dir_all(&root);
}

#[test]
fn the_program_s_bridge_without_an_address_says_it_forwards_nowhere() {
    let root = home_with(
        "nowhere",
        r#"{"command":"C:\\Users\\p\\.claude\\hooks\\ai-council-bin\\council-hooks.exe","args":["mcp-bridge"]}"#,
    );
    let sentence = said(&root);
    assert!(
        sentence.starts_with(
            "the stdio bridge (council-hooks mcp-bridge), whose registration names no address"
        ),
        "{sentence}"
    );
    let _ = fs::remove_dir_all(&root);
}

#[test]
fn a_hook_of_the_program_registered_as_a_server_is_not_the_bridge() {
    // Control: the program's name alone does not make a registration the bridge.
    let root = home_with(
        "hook",
        r#"{"command":"/h/.claude/hooks/ai-council-bin/council-hooks","args":["--agent","claude-code","kb-gate"]}"#,
    );
    assert!(
        said(&root).starts_with("a stdio command, council-hooks"),
        "{}",
        said(&root)
    );
    let _ = fs::remove_dir_all(&root);
}

#[test]
fn the_program_s_bridge_that_keeps_the_install_current_is_still_the_bridge() {
    // Written for an agent Council puts no hooks into (HK-D21): the flag does not make it another server.
    let root = home_with(
        "updating",
        r#"{"command":"/h/.claude/hooks/ai-council-bin/council-hooks","args":["mcp-bridge","--self-update"],
            "env":{"AI_COUNCIL_MCP_URL":"http://council:8090/mcp"}}"#,
    );
    let sentence = said(&root);
    assert!(
        sentence.starts_with(
            "the stdio bridge (council-hooks mcp-bridge), which forwards to http://council:8090/mcp"
        ),
        "{sentence}"
    );
    let _ = fs::remove_dir_all(&root);
}

/// Codex's registration since HK-7.43: the bridge, written by the installer as Council's TOML table
/// in `config.toml` — read back by the gate as the bridge, with where it forwards.
#[test]
fn codex_s_bridge_table_is_named_as_the_bridge() {
    let root = std::env::temp_dir().join(format!("mcp-reg-{}-codex", std::process::id()));
    let _ = fs::remove_dir_all(&root);
    fs::create_dir_all(root.join("home/.codex")).unwrap();
    fs::write(
        root.join("home/.codex/config.toml"),
        "model = \"probe\"\n\n# Written by AI Council's hook installer; its --uninstall takes this table out.\n\
         [mcp_servers.ai-council]\ncommand = \"/h/.claude/hooks/ai-council-bin/council-hooks\"\n\
         args = [\"mcp-bridge\"]\nenv = { AI_COUNCIL_MCP_TOKEN = \"aic_x\", AI_COUNCIL_MCP_URL = \"http://council:8090/mcp\" }\n",
    )
    .unwrap();
    let home = root.join("home").to_string_lossy().into_owned();
    let env = Env::from_pairs([("HOME", home.as_str())]);
    let sentence = council_hooks::mcp_registration::codex(&env, "", &root).expect("registered");
    assert!(
        sentence.starts_with(
            "the stdio bridge (council-hooks mcp-bridge), which forwards to http://council:8090/mcp"
        ),
        "{sentence}"
    );
    let _ = fs::remove_dir_all(&root);
}

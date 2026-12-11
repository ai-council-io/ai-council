//! The build's facts: the target triple, and the part of the agent registry a hook reads on every
//! call. `agents.json` stays the one source; this writes, from it, each agent's hooks level as a
//! static table (`$OUT_DIR/agent_hooks.rs`), so a hook finds its agent without parsing the 37 KB
//! registry — that parse cost +0.4 ms a call (measured 2026-11-18).

use std::env;
use std::fs;
use std::path::Path;

use serde_json::Value;

fn main() {
    let target = env::var("TARGET").unwrap_or_default();
    println!("cargo:rustc-env=COUNCIL_HOOKS_TARGET={target}");
    println!("cargo:rerun-if-changed=agents.json");
    recall_code();
    let text = fs::read_to_string("agents.json").expect("agents.json beside Cargo.toml");
    let table: Value = serde_json::from_str(&text).expect("agents.json parses");
    let rows: String = table["agents"]
        .as_array()
        .expect("agents.json has an agents list")
        .iter()
        .map(row)
        .collect();
    let out = Path::new(&env::var("OUT_DIR").expect("cargo sets OUT_DIR")).join("agent_hooks.rs");
    fs::write(
        out,
        format!("pub const AGENT_HOOKS: &[AgentHooks] = &[\n{rows}];\n"),
    )
    .expect("OUT_DIR is writable");
}

/// What recall's state was written by: the sources of its engine and hook, hashed, so any edit to
/// them starts every tally over — a fix to the counter must not inherit its own bug's residue, as
/// the bash hook's `hook_file_digest` of itself ensured. A file not there yet hashes as empty.
fn recall_code() {
    const SOURCES: [&str; 4] = [
        "src/recall_count.rs",
        "src/recall_state.rs",
        "src/hooks/recall_trigger.rs",
        "src/hooks/recall_trigger_ask.rs",
    ];
    let mut hash: u64 = 0xcbf2_9ce4_8422_2325;
    for source in SOURCES {
        println!("cargo:rerun-if-changed={source}");
        for byte in fs::read(source).unwrap_or_default() {
            hash = (hash ^ u64::from(byte)).wrapping_mul(0x0100_0000_01b3);
        }
    }
    println!("cargo:rustc-env=COUNCIL_RECALL_CODE={hash:016x}");
}

fn row(agent: &Value) -> String {
    let text = |value: &Value| value.as_str().unwrap_or_default().to_owned();
    let hooks = &agent["levels"]["hooks"];
    format!(
        "    AgentHooks {{ id: {:?}, name: {:?}, status: {:?}, dialect: {:?}, why: {:?}, look_in: {:?} }},\n",
        text(&agent["id"]),
        text(&agent["name"]),
        text(&hooks["status"]),
        text(&hooks["dialect"]),
        text(&hooks["why"]),
        text(&hooks["look_in"]),
    )
}

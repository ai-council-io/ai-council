//! The cases `tests/unit/test_hooks/test_yaml_block.py` and `test_yaml_block_child_items.py` held for
//! `yaml_block.py`, on the program. Each expected text is what `yaml_block.py` answered on the same
//! input (taken 2026-11-26, when the two were compared byte for byte), and PyYAML had judged those
//! answers to read as the person's file plus Council's piece. `agent_configs/goose_config.yaml` is the
//! full example of goose's documentation; the Hermes config is the one its `hooks.md` shows.

use std::path::Path;

use super::{child_lines, drop_child, drop_child_item, drop_item, put_child, put_child_item};

const BODY: [&str; 6] = [
    "enabled: true",
    "type: streamable_http",
    "uri: \"http://council.example/mcp\"",
    "headers:",
    "  Authorization: \"Bearer k\"",
    "timeout: 300",
];
const BLOCK: &str = "  ai-council:\n    enabled: true\n    type: streamable_http\n    uri: \"http://council.example/mcp\"\n    headers:\n      Authorization: \"Bearer k\"\n    timeout: 300\n";

fn body() -> Vec<String> {
    BODY.iter().map(|line| (*line).to_owned()).collect()
}

fn goose() -> String {
    let file = Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("../tests/unit/test_hooks/agent_configs/goose_config.yaml");
    std::fs::read_to_string(file).unwrap()
}

fn put(text: &str) -> Result<String, String> {
    put_child(text, "extensions", "ai-council", &body())
}

fn drop(text: &str) -> Result<String, String> {
    drop_child(text, "extensions", "ai-council")
}

/// (name, the person's text, what `yaml_block.put_child` made of it).
fn texts() -> Vec<(&'static str, String, String)> {
    vec![
        (
            "no-extensions",
            "GOOSE_PROVIDER: openai\nGOOSE_MODEL: gpt-4o\n".to_owned(),
            format!("GOOSE_PROVIDER: openai\nGOOSE_MODEL: gpt-4o\nextensions:\n{BLOCK}"),
        ),
        (
            "no-final-newline",
            "GOOSE_MODEL: gpt-4o".to_owned(),
            format!("GOOSE_MODEL: gpt-4o\nextensions:\n{BLOCK}"),
        ),
        ("empty", String::new(), format!("extensions:\n{BLOCK}")),
        (
            "four-space",
            "extensions:\n    developer:\n        enabled: true\n        type: builtin\n# tail comment\nX: 1\n".to_owned(),
            "extensions:\n    developer:\n        enabled: true\n        type: builtin\n    ai-council:\n        enabled: true\n        type: streamable_http\n        uri: \"http://council.example/mcp\"\n        headers:\n          Authorization: \"Bearer k\"\n        timeout: 300\n# tail comment\nX: 1\n".to_owned(),
        ),
        (
            "extensions-first",
            "extensions:\n  developer:\n    enabled: true\nGOOSE_MODEL: m\n".to_owned(),
            format!("extensions:\n  developer:\n    enabled: true\n{BLOCK}GOOSE_MODEL: m\n"),
        ),
        ("goose-docs", goose(), format!("{goose}{BLOCK}", goose = goose())),
    ]
}

#[test]
fn the_child_lands_as_yaml_block_wrote_it() {
    for (name, text, expected) in texts() {
        assert_eq!(put(&text).unwrap(), expected, "{name}");
    }
}

#[test]
fn a_second_put_changes_nothing_and_drop_gives_back_the_text() {
    for (name, text, _) in texts() {
        let once = put(&text).unwrap();
        assert_eq!(put(&once).unwrap(), once, "{name}");
        let back = drop(&once).unwrap();
        assert!(
            back == text || back == format!("{text}\n"),
            "{name}: {back:?}"
        );
    }
}

#[test]
fn a_new_body_replaces_the_old_and_only_it() {
    let once = put(&goose()).unwrap();
    let other: Vec<String> = body()
        .iter()
        .map(|line| line.replace("Bearer k", "Bearer other"))
        .collect();
    let twice = put_child(&once, "extensions", "ai-council", &other).unwrap();
    assert!(twice.contains("Authorization: \"Bearer other\"") && !twice.contains("Bearer k\""));
    assert_eq!(drop(&twice).unwrap(), goose());
}

#[test]
fn the_child_s_lines_are_read_back_as_written() {
    let once = put(&goose()).unwrap();
    assert_eq!(
        child_lines(&once, "extensions", "ai-council").unwrap(),
        Some(body())
    );
    assert_eq!(
        child_lines(&goose(), "extensions", "ai-council").unwrap(),
        None
    );
}

#[test]
fn the_parent_goes_with_its_last_child_and_stays_with_a_comment() {
    let alone = format!("A: 1\nextensions:\n{BLOCK}");
    assert_eq!(drop(&alone).unwrap(), "A: 1\n");
    let commented = format!("extensions:\n  # mine\n{BLOCK}");
    assert_eq!(drop(&commented).unwrap(), "extensions:\n  # mine\n");
}

#[test]
fn what_the_line_reader_cannot_be_sure_of_is_refused() {
    for text in [
        "extensions: {}\n",
        "extensions:\n\tdeveloper:\n\t\tenabled: true\n",
        "extensions:\n  - developer\n",
        "extensions:\n  a: &x {enabled: true}\n  b: *x\n",
        "extensions:\n  a:\n    <<: {x: 1}\n",
        "---\nextensions:\n  a: 1\n---\nb: 2\n",
        "extensions:\n  a: 1\nextensions:\n  b: 2\n",
        "extensions:\n    a:\n      x: 1\n  b: 2\n",
    ] {
        assert!(put(text).is_err(), "put: {text:?}");
        assert!(drop(text).is_err(), "drop: {text:?}");
    }
}

#[test]
fn a_refusal_says_what_it_saw() {
    assert_eq!(
        put("extensions: {}\n").unwrap_err(),
        "\"extensions\" has its value on its own line ({})"
    );
    assert_eq!(
        put("extensions:\n  a: &x 1\n").unwrap_err(),
        "an anchor or alias stands under the parent"
    );
}

// --- one item of a top-level list: the retired Aider's `read:`, only taken out ---------------------

const ITEM: &str = "/home/someone/.aider/ai-council.md";
const QUOTED: &str = "\"/home/someone/.aider/ai-council.md\"";

/// The forms aider's documentation shows for `read:`, a block list at both indentations YAML
/// allows, and a file without the key; with what an install made of each before Aider was retired
/// (`yaml_block.put_item` of the Python installer, and the program's port of it, HK-4.1).
fn lists() -> Vec<(&'static str, &'static str, String)> {
    vec![
        (
            "flow-docs",
            "read: [CONVENTIONS.md, anotherfile.txt]\nmodel: sonnet\n",
            format!("read: [CONVENTIONS.md, anotherfile.txt, {QUOTED}]\nmodel: sonnet\n"),
        ),
        ("flow-empty", "read: []\n", format!("read: [{QUOTED}]\n")),
        (
            "block-indented",
            "# mine\nread:\n  - CONVENTIONS.md\n  - 'other file.md'\nauto-commits: false\n",
            format!("# mine\nread:\n  - CONVENTIONS.md\n  - 'other file.md'\n  - {QUOTED}\nauto-commits: false\n"),
        ),
        (
            "block-flush",
            "read:\n- CONVENTIONS.md\nmodel: sonnet\n",
            format!("read:\n- CONVENTIONS.md\n- {QUOTED}\nmodel: sonnet\n"),
        ),
        (
            "absent",
            "model: sonnet\n",
            format!("model: sonnet\nread:\n  - {QUOTED}\n"),
        ),
        (
            "absent-no-newline",
            "model: sonnet",
            format!("model: sonnet\nread:\n  - {QUOTED}\n"),
        ),
        ("empty", "", format!("read:\n  - {QUOTED}\n")),
    ]
}

#[test]
fn taking_council_s_item_out_gives_back_the_person_s_text() {
    for (name, before, written) in lists() {
        let back = drop_item(&written, "read", ITEM).unwrap();
        assert!(
            back == before || back == format!("{before}\n"),
            "{name}: {back:?}"
        );
        assert_eq!(
            drop_item(before, "read", ITEM).unwrap(),
            before,
            "{name}: absent"
        );
    }
}

#[test]
fn a_list_the_line_reader_cannot_be_sure_of_is_refused_or_left_as_it_is() {
    for text in [
        format!("read: [a, [b], {QUOTED}]\n"),
        format!("read: [\"a, b\", {QUOTED}]\n"),
        format!("read:\n  - a:\n      b: 1\n  - {QUOTED}\n"),
        format!("read:\n\t- {QUOTED}\n"),
        format!("read: [{QUOTED}]\nread: [b]\n"),
    ] {
        assert!(drop_item(&text, "read", ITEM).is_err(), "{text:?}");
    }
    let scalar = format!("read: {QUOTED}\n");
    assert_eq!(drop_item(&scalar, "read", ITEM).unwrap(), scalar);
}

// --- one item of the list a child holds: Hermes's `hooks.pre_llm_call` --------------------------

const OURS: [&str; 2] = [
    "- command: \"/h/ai-council-bin/council-hooks --agent hermes update-notice\"",
    "  timeout: 5",
];
const OUR_ITEM: &str = "    - command: \"/h/ai-council-bin/council-hooks --agent hermes update-notice\"\n      timeout: 5\n";
const DOCS: &str = "model:\n  provider: custom\nhooks:\n  pre_llm_call:\n    - command: \"~/.hermes/agent-hooks/inject-cwd-context.sh\"\n  post_tool_call:\n    - matcher: \"write_file|patch\"\n      command: \"~/.hermes/agent-hooks/auto-format.sh\"\n      timeout: 30\nmcp_servers:\n  mine:\n    command: my-server\n";

fn ours(lines: &[String]) -> bool {
    lines
        .iter()
        .any(|line| line.contains("/ai-council-bin/council-hooks"))
}

fn our_item() -> Vec<String> {
    OURS.iter().map(|line| (*line).to_owned()).collect()
}

fn put_hook(text: &str) -> Result<String, String> {
    put_child_item(text, "hooks", "pre_llm_call", &our_item(), ours)
}

fn hook_cases() -> Vec<(&'static str, &'static str, String)> {
    vec![
        (
            "the-documented-config",
            DOCS,
            format!("model:\n  provider: custom\nhooks:\n  pre_llm_call:\n    - command: \"~/.hermes/agent-hooks/inject-cwd-context.sh\"\n{OUR_ITEM}  post_tool_call:\n    - matcher: \"write_file|patch\"\n      command: \"~/.hermes/agent-hooks/auto-format.sh\"\n      timeout: 30\nmcp_servers:\n  mine:\n    command: my-server\n"),
        ),
        (
            "no-hooks-block",
            "model:\n  provider: custom\n",
            format!("model:\n  provider: custom\nhooks:\n  pre_llm_call:\n{OUR_ITEM}"),
        ),
        (
            "hooks-without-the-event",
            "hooks:\n  post_tool_call:\n    - command: x.sh\n",
            format!("hooks:\n  post_tool_call:\n    - command: x.sh\n  pre_llm_call:\n{OUR_ITEM}"),
        ),
        ("empty-file", "", format!("hooks:\n  pre_llm_call:\n{OUR_ITEM}")),
    ]
}

#[test]
fn council_s_item_joins_the_list_as_yaml_block_wrote_it() {
    for (name, text, expected) in hook_cases() {
        assert_eq!(put_hook(text).unwrap(), expected, "{name}");
    }
}

#[test]
fn a_second_hook_put_changes_nothing_and_the_drop_gives_back_the_text() {
    for (name, text, _) in hook_cases() {
        let once = put_hook(text).unwrap();
        assert_ne!(once, text, "control: {name}: Council's item was written");
        assert_eq!(put_hook(&once).unwrap(), once, "{name}");
        let back = drop_child_item(&once, "hooks", "pre_llm_call", ours).unwrap();
        assert!(
            back == text || back == format!("{text}\n"),
            "{name}: {back:?}"
        );
    }
}

#[test]
fn an_earlier_item_of_council_s_is_replaced_not_added_to() {
    let old = vec!["- command: \"/old/ai-council-bin/council-hooks update-notice\"".to_owned()];
    let first = put_child_item(DOCS, "hooks", "pre_llm_call", &old, ours).unwrap();
    assert!(
        first.contains("/old/ai-council-bin"),
        "control: the old item is there"
    );
    let after = put_hook(&first).unwrap();
    assert_eq!(after, hook_cases()[0].2);
}

#[test]
fn a_form_the_line_reader_cannot_be_sure_of_is_refused() {
    for text in [
        "hooks:\n  pre_llm_call: []\n",
        "hooks:\n  pre_llm_call:\n  - command: compact.sh\n",
        "hooks:\n  pre_llm_call:\n    command: not-a-list.sh\n",
        "hooks: {pre_llm_call: []}\n",
    ] {
        assert!(put_hook(text).is_err(), "{text:?}");
    }
}

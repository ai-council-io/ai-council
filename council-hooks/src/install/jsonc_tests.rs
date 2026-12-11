//! The cases the Python `jsonc_edit.py` was held to before the program took its place (HK-4.1).
//! The first text is the `settings.json` Zed itself writes on its first start
//! (`tests/unit/test_hooks/agent_configs/zed_initial_user_settings.json`, taken from
//! zed-industries/zed `assets/settings/initial_user_settings.json`), not one written from memory.

use std::path::Path;

use serde_json::{json, Value};

use super::{drop_member, loads, set_member};

const PATH: [&str; 2] = ["context_servers", "ai-council"];

fn zed() -> String {
    let file = Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("../tests/unit/test_hooks/agent_configs/zed_initial_user_settings.json");
    std::fs::read_to_string(file).unwrap()
}

fn entry() -> Value {
    json!({"url": "http://council.example/mcp", "headers": {"Authorization": "Bearer k"}})
}

/// The texts a person's settings may be: Zed's own file, comments everywhere, trailing commas,
/// tabs, one line, an empty object, the parent key there already with a server of the person's.
fn texts() -> Vec<(&'static str, String)> {
    vec![
        ("zed-own", zed()),
        (
            "parent-there",
            "{\n  // mine\n  \"context_servers\": {\n    \"mine\": {\"command\": \"x\"}, // keep\n  },\n  \"theme\": \"One Dark\",\n}\n".to_owned(),
        ),
        ("parent-empty", "{\n  \"context_servers\": {},\n  \"a\": 1\n}\n".to_owned()),
        (
            "block-comments",
            "/* head */\n{\n\t/* a */ \"a\": [1, 2,], // tail\n\t\"b\": {\"c\": null}\n}\n".to_owned(),
        ),
        ("one-line", "{\"a\": 1, \"b\": \"x // not a comment\"}".to_owned()),
        (
            "one-line-trailing",
            "{\"context_servers\": {\"mine\": {\"type\": \"local\"},}}".to_owned(),
        ),
        (
            "one-line-plain",
            "{\"context_servers\": {\"mine\": {\"type\": \"local\"}}}".to_owned(),
        ),
        ("empty-object", "{}\n".to_owned()),
        ("comment-only-object", "{\n  // nothing yet\n}\n".to_owned()),
    ]
}

const COMMENTS: [&str; 7] = [
    "// mine",
    "// keep",
    "/* head */",
    "/* a */",
    "// tail",
    "// nothing yet",
    "// Zed settings",
];

fn with(doc: &Value, path: &[&str], value: Value) -> Value {
    let mut out = doc.clone();
    let mut here = &mut out;
    for key in &path[..path.len() - 1] {
        here = here
            .as_object_mut()
            .unwrap()
            .entry(*key)
            .or_insert_with(|| json!({}));
    }
    here.as_object_mut()
        .unwrap()
        .insert(path[path.len() - 1].to_owned(), value);
    out
}

fn read(text: &str) -> Value {
    Value::Object(loads(text).unwrap())
}

#[test]
fn set_member_changes_only_that_member() {
    for (name, text) in texts() {
        let after = set_member(&text, &PATH, &entry()).unwrap();
        assert_eq!(
            read(&after),
            with(&read(&text), &PATH, entry()),
            "{name}: {after}"
        );
        for comment in COMMENTS {
            assert_eq!(
                after.matches(comment).count(),
                text.matches(comment).count(),
                "{name}: {comment} in {after}"
            );
        }
    }
}

#[test]
fn a_second_set_changes_nothing_and_a_new_value_replaces_the_old() {
    for (name, text) in texts() {
        let once = set_member(&text, &PATH, &entry()).unwrap();
        assert_eq!(set_member(&once, &PATH, &entry()).unwrap(), once, "{name}");
        let mut other = entry();
        other["url"] = json!("http://elsewhere/mcp");
        let changed = set_member(&once, &PATH, &other).unwrap();
        assert_eq!(
            read(&changed)["context_servers"]["ai-council"],
            other,
            "{name}"
        );
    }
}

#[test]
fn drop_gives_back_the_bytes_where_the_parent_was_there_or_is_left_empty() {
    for (name, text) in texts() {
        if matches!(name, "parent-empty" | "empty-object") {
            continue;
        }
        let after = drop_member(&set_member(&text, &PATH, &entry()).unwrap(), &PATH).unwrap();
        if read(&text).get("context_servers").is_some() {
            assert_eq!(after, text, "{name}");
        } else {
            assert_eq!(
                read(&after),
                with(&read(&text), &["context_servers"], json!({})),
                "{name}: {after}"
            );
        }
    }
}

#[test]
fn zed_s_own_file_keeps_its_header_and_its_trailing_commas() {
    let text = zed();
    let after = set_member(&text, &PATH, &entry()).unwrap();
    let header = text.split('{').next().unwrap();
    assert!(after.starts_with(header), "the comment header stays first");
    assert!(
        after.contains("\"dark\": \"One Dark\",\n"),
        "the person's trailing commas stay"
    );
}

#[test]
fn dropping_what_is_not_there_changes_nothing() {
    for (name, text) in texts() {
        assert_eq!(drop_member(&text, &PATH).unwrap(), text, "{name}");
    }
}

#[test]
fn what_it_cannot_read_safely_is_refused() {
    for text in [
        "{\"context_servers\": []}",
        "{\"a\": 1 \"b\": 2}",
        "{\"a\": 1, \"a\": 2}",
        "[1, 2]",
        "{\"a\": 1} trailing",
        "{\"a\": /* unclosed }",
        "{\"a\": \"unclosed}",
        "{\"a\": tru}",
    ] {
        assert!(set_member(text, &PATH, &entry()).is_err(), "{text}");
    }
}

#[test]
fn strict_json_reads_as_json_does() {
    let doc = json!({"a": [1, {"b": "c\\\"d"}], "e": null, "f": 1.5e3, "g": "é"});
    let text = serde_json::to_string_pretty(&doc).unwrap();
    assert_eq!(read(&text), doc);
}

#[test]
fn a_byte_order_mark_is_read_past_and_kept() {
    let text = "\u{feff}{\n  // c\n  \"a\": 1,\n}\n";
    let after = set_member(text, &PATH, &entry()).unwrap();
    assert!(after.starts_with('\u{feff}'));
    assert_eq!(read(&after)["a"], 1);
}

#[test]
fn an_empty_text_becomes_the_member_alone() {
    let after = set_member("", &PATH, &entry()).unwrap();
    assert_eq!(read(&after), with(&json!({}), &PATH, entry()));
    assert!(after.ends_with("}\n"));
}

#[test]
fn a_new_member_takes_the_file_s_indent_unit() {
    let text = "{\n\t\"a\": 1\n}\n";
    let after = set_member(text, &PATH, &entry()).unwrap();
    assert!(
        after.contains("\n\t\"context_servers\": {\n\t\t\"ai-council\": {\n\t\t\t\"url\""),
        "{after}"
    );
}

#[test]
fn a_member_put_into_an_empty_object_and_taken_out_gives_back_the_bytes() {
    for text in ["// mine\n{}\n", "{\n  // mine\n}\n"] {
        let put = set_member(text, &["context_servers"], &entry()).unwrap();
        assert_ne!(put, text);
        assert_eq!(
            drop_member(&put, &["context_servers"]).unwrap(),
            text,
            "{put}"
        );
    }
}

//! `council_hooks::rules_render` against the REAL bash helpers it replaces — `_hook_rules_body` and
//! `_hook_rules_answer` of `common.sh` — on the same records and answers: the body the program sends
//! is the one bash sends, and the files it keeps are the ones bash keeps.
//!
//! The libraries are the bash reference's (`support::BASH_REFERENCE`): since HK-3.3 no hook of the
//! tree calls the helpers, and the tree no longer holds them.

mod support;

use std::path::{Path, PathBuf};

use council_hooks::rules_render::{self, Ask, Keep};
use serde_json::{json, Value};
use support::{stdout, Sandbox};

const PROJECT: &str = "a1000000-0000-4000-8000-000000000001";

fn path_text(path: &Path) -> String {
    path.display().to_string()
}

/// The records a reader keeps, with every row shape the parsers tell apart.
fn records(base: &Path) -> (PathBuf, PathBuf, PathBuf) {
    let window = base.join("rulebook-p.versions");
    std::fs::write(
        &window,
        "conv/a\t1\nconv/b\t2\textra\nbroken\n\t9\nconv/a\t4\n\nconv/дом\t3\n",
    )
    .unwrap();
    let held = base.join("held");
    std::fs::write(&held, "conv/h\t5\n").unwrap();
    let cursor = base.join("cursor");
    std::fs::write(&cursor, "conv/next\nignored\n").unwrap();
    (window, held, cursor)
}

/// The body bash builds for these arguments, as JSON.
fn body_by_bash(sandbox: &Sandbox, args: [&str; 3], spent: &str, max_age: &str) -> Value {
    let out = path_text(&sandbox.path().join("body.json"));
    let script = "AI_COUNCIL_PROJECT_ID=\"$1\" AI_COUNCIL_DELIVERY_LIMITS_TTL_S=\"$7\" \
                  _hook_rules_body \"$2\" \"$3\" \"$4\" \"$5\" 8000 rulebook_at_start \"$6\" && cat \"$2\"";
    let said = stdout(&sandbox.bash(
        script,
        &[PROJECT, &out, args[0], args[1], args[2], spent, max_age],
    ));
    serde_json::from_str(&said).unwrap_or(Value::Null)
}

fn body_by_program(paths: [Option<&Path>; 3], spent: u64, max_age: Option<u64>) -> Value {
    rules_render::body(&Ask {
        project: PROJECT,
        budget: 8000,
        channel: "rulebook_at_start",
        spent,
        limits_max_age: max_age,
        cursor: paths[0],
        window: paths[1],
        held: paths[2],
    })
}

#[test]
fn the_request_body_is_the_one_the_bash_hook_builds() {
    let sandbox = Sandbox::new();
    let (window, held, cursor) = records(sandbox.path());
    let missing = sandbox.path().join("missing");
    let full = [
        Some(cursor.as_path()),
        Some(window.as_path()),
        Some(held.as_path()),
    ];
    let unborn = [
        Some(missing.as_path()),
        Some(missing.as_path()),
        Some(missing.as_path()),
    ];
    for (paths, spent, max_age) in [
        ([None, None, None], 0, None),
        (full, 1200, Some(300)),
        (unborn, 7, None),
    ] {
        let args = paths.map(|p| p.map(path_text).unwrap_or_default());
        let max_age_text = max_age.map(|a: u64| a.to_string()).unwrap_or_default();
        let bash = body_by_bash(
            &sandbox,
            [&args[0], &args[1], &args[2]],
            &spent.to_string(),
            &max_age_text,
        );
        assert_ne!(bash, Value::Null, "control: bash built a body for {args:?}");
        assert_eq!(body_by_program(paths, spent, max_age), bash, "{args:?}");
    }
}

#[test]
fn the_body_carries_the_records_as_bash_reads_them() {
    let sandbox = Sandbox::new();
    let (window, held, cursor) = records(sandbox.path());
    let body = body_by_program([Some(&cursor), Some(&window), Some(&held)], 0, None);
    assert_eq!(
        body["window"],
        json!({"conv/a": "4", "conv/b": "2", "conv/дом": "3"})
    );
    assert_eq!(body["held"], json!({"conv/h": "5"}));
    assert_eq!(body["cursor"], json!("conv/next"));
    let missing = sandbox.path().join("missing");
    let unborn = body_by_program([Some(&missing), Some(&missing), None], 0, None);
    assert_eq!(unborn["cursor"], json!(""), "a rotation's first turn");
    assert!(
        unborn.get("window").is_none(),
        "no window record, no window"
    );
    assert_eq!(unborn["held"], json!({}));
}

/// Answers a render can be, and answers that are not one.
fn answers() -> Vec<Value> {
    vec![
        json!({"text": "Project rules:\n  [MUST] x"}),
        json!({"text": ""}),
        json!({"text": "r", "versions": [["conv/a", 3], ["conv/b", "7"]], "next_cursor": "conv/b"}),
        json!({"text": "r", "versions": [], "next_cursor": ""}),
        json!({"text": "r", "versions": null, "next_cursor": null}),
        json!({"text": "r", "versions": [["conv/one"]]}),
        json!({"text": 5}),
        json!({"text": null}),
        json!({"versions": []}),
        json!({"text": "r", "versions": "conv/a"}),
        json!({"text": "r", "next_cursor": 4}),
        json!({"text": "r", "versions": ["conv/a"]}),
    ]
}

fn kept(dir: &Path) -> Vec<Option<String>> {
    ["text", "versions", "cursor"]
        .iter()
        .map(|name| std::fs::read_to_string(dir.join(name)).ok())
        .collect()
}

/// A directory holding the cursor of the previous turn.
fn turn_dir(dir: &Path) -> &Path {
    std::fs::create_dir_all(dir).unwrap();
    std::fs::write(dir.join("cursor"), "conv/previous").unwrap();
    dir
}

/// The files of `dir` the answer is kept in — the versions and the cursor only when `named`.
fn names(dir: &Path, named: bool) -> [String; 3] {
    let name = |file: &str| {
        if named {
            path_text(&dir.join(file))
        } else {
            String::new()
        }
    };
    [
        path_text(&dir.join("text")),
        name("versions"),
        name("cursor"),
    ]
}

/// `_hook_rules_answer` on the answer file: whether bash read it as a render.
fn bash_keeps(sandbox: &Sandbox, file: &Path, dir: &Path, named: bool) -> bool {
    let [text, versions, cursor] = names(turn_dir(dir), named);
    let script = "_hook_rules_answer \"$1\" \"$2\" \"$3\" \"$4\"; echo $?";
    stdout(&sandbox.bash(script, &[&path_text(file), &text, &versions, &cursor])).trim() == "0"
}

fn program_keeps(dir: &Path, rendered: &rules_render::Rendered, named: bool) {
    let [text, versions, cursor] = names(turn_dir(dir), named).map(PathBuf::from);
    let keep = Keep {
        text: &text,
        versions: named.then_some(versions.as_path()),
        cursor: named.then_some(cursor.as_path()),
    };
    rules_render::lay_out(&keep, rendered).unwrap();
}

/// One answer through bash and through the program, each into a directory of its own.
fn compare_answer(sandbox: &Sandbox, case: &str, answer: &Value, named: bool) {
    let at = |prefix: &str| sandbox.path().join(format!("{prefix}{case}-{named}"));
    let file = at("a");
    std::fs::write(&file, answer.to_string()).unwrap();
    let by_bash = bash_keeps(sandbox, &file, &at("b"), named);
    let read = rules_render::read_answer(answer, named);
    assert_eq!(
        read.is_some(),
        by_bash,
        "a render or not: {answer} named={named}"
    );
    if let Some(rendered) = read {
        program_keeps(&at("p"), &rendered, named);
        assert_eq!(kept(&at("p")), kept(&at("b")), "{answer} named={named}");
    }
}

#[test]
fn an_answer_is_kept_as_the_bash_hook_keeps_it() {
    let sandbox = Sandbox::new();
    for (i, answer) in answers().iter().enumerate() {
        for named in [true, false] {
            compare_answer(&sandbox, &i.to_string(), answer, named);
        }
    }
    let renders = answers()
        .iter()
        .filter(|a| rules_render::read_answer(a, true).is_some())
        .count();
    assert_eq!(renders, 6, "control: six renders, six that are not");
}

#[test]
fn the_versions_are_rows_the_rulebook_records() {
    let answer = json!({"text": "r", "versions": [["conv/a", 3], ["conv/b", "7"], ["conv/one"]]});
    let rendered = rules_render::read_answer(&answer, true).unwrap();
    assert_eq!(
        rendered.versions.unwrap(),
        "conv/a\t3\nconv/b\t7\nconv/one\tnull\n"
    );
    assert_eq!(rendered.text, "r\n");
}

//! The render request and its answer against the REAL `common.sh` functions the context hook
//! calls: `hook_held_query`, `_hook_file_context_body`, `_hook_file_context_answer`,
//! `_hook_delivery_facts` and `hook_delivery_spent`.

mod support;

use std::path::Path;

use council_hooks::render::{self, Ask, Rendered};
use serde_json::{json, Value};
use support::{stdout, Sandbox};

fn now() -> i64 {
    i64::try_from(
        std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .unwrap()
            .as_secs(),
    )
    .unwrap()
}

/// The lines of a `knowledge-whole`, each mid-minute so the clock's next second changes no age.
fn knowledge_whole(now: i64) -> String {
    let lines = [
        format!("{} aaaaaaaaaaaaaaaa fqn/a", now - 30),
        format!("{} bbbbbbbbbbbbbbbb fqn/b", now - 90),
        format!("{} aaaaaaaaaaaaaaaa fqn/a-older", now - 200),
        format!("{} cccccccccccccccc fqn/c-ahead", now + 30),
        format!("{} dddddddddddddddd fqn/d-far-ahead", now + 90),
        format!("{} eeeeeeeeeeeeeeee fqn/e-a-day-old", now - 86_400 - 30),
        "x ffffffffffffffff fqn/f".to_owned(),
        format!("{now} ABCDEFABCDEFABCD fqn/upper"),
        format!("{now} 123 fqn/short"),
        String::new(),
        format!("  {}   0123456789abcdef   fqn/spaced", now - 150),
    ];
    lines.join("\n") + "\n"
}

/// What bash and the program say about one window, the program asked at the second bash ran in.
fn held_both(sandbox: &Sandbox, window: &Path) -> (String, Vec<String>) {
    let before = now();
    let bash = stdout(&sandbox.bash("hook_held_query \"$1\"", &[&window.display().to_string()]));
    let program = (before..=now() + 1)
        .map(|at| render::held(window, at))
        .collect();
    (bash.trim_end_matches('\n').to_owned(), program)
}

#[test]
fn what_a_reader_holds_is_said_as_hook_held_query_says_it() {
    let sandbox = Sandbox::new();
    let window = sandbox.path().join("window");
    std::fs::create_dir_all(&window).unwrap();
    std::fs::write(window.join("knowledge-whole"), knowledge_whole(now())).unwrap();
    let (bash, program) = held_both(&sandbox, &window);
    assert!(
        program.contains(&bash),
        "bash {bash:?}, program {program:?}"
    );
    // Newest LINE first (the file is appended as time goes): the later `aaaa` line is the one kept.
    let known = "0123456789abcdef.2_cccccccccccccccc.0_aaaaaaaaaaaaaaaa.3_bbbbbbbbbbbbbbbb.1";
    assert_eq!(
        bash, known,
        "control: newest first, once each, a day at most"
    );
}

#[test]
fn what_a_reader_holds_stops_at_the_cap() {
    let sandbox = Sandbox::new();
    let window = sandbox.path().join("window");
    std::fs::create_dir_all(&window).unwrap();
    let at = now() - 30;
    let lines: String = (0..300)
        .map(|i| format!("{at} {i:016x} fqn/{i}\n"))
        .collect();
    std::fs::write(window.join("knowledge-whole"), lines).unwrap();
    let (bash, program) = held_both(&sandbox, &window);
    assert!(program.contains(&bash));
    assert_eq!(bash.split('_').count(), render::HELD_MAX_ITEMS, "control");
    let (empty, nothing) = held_both(&sandbox, &sandbox.path().join("none"));
    assert_eq!((empty.as_str(), nothing[0].as_str()), ("", ""));
}

/// The body bash builds, as JSON.
fn body_by_bash(sandbox: &Sandbox, window: &str, inline: &str, spent: &str) -> Value {
    let out = sandbox.path().join("body.json");
    let script =
        "_hook_file_context_body \"$1\" \"$2\" src/a.py 180000 \"$3\" \"$4\" && cat \"$1\"";
    let said = stdout(&sandbox.bash(script, &[&out.display().to_string(), window, inline, spent]));
    serde_json::from_str(&said).unwrap_or(Value::Null)
}

fn window_with_ledgers(base: &Path, now: i64) -> std::path::PathBuf {
    let window = base.join("w");
    std::fs::create_dir_all(&window).unwrap();
    let delivered = format!(
        "k1 {}\nk1 {}\nk2 0\nk3 abc\nk4 5 extra\n  k5   {}  \n\nk1 {}\n",
        now - 500,
        now - 100,
        now - 300,
        now - 700
    );
    std::fs::write(window.join("conventions-delivered"), delivered).unwrap();
    std::fs::write(
        window.join("knowledge-shown"),
        "fqn/b\nfqn/a\nfqn/b\n\nfqn/дом\n",
    )
    .unwrap();
    window
}

/// The program's body over the seconds bash may have read its clock in.
fn bodies_by_program(dir: Option<&Path>, inline: &str, spent: &str, from: i64) -> Vec<Value> {
    let ask = |at| Ask {
        project: "a1000000",
        place: "src/a.py",
        budget: 180_000,
        inline: inline.parse().ok(),
        spent: spent.parse().unwrap_or(0),
        limits_max_age: Some(0),
        window: dir,
        now: at,
    };
    (from..=now() + 1)
        .map(|at| render::body(&ask(at)))
        .collect()
}

#[test]
fn the_request_body_is_the_one_the_bash_hook_builds() {
    let mut sandbox = Sandbox::new();
    sandbox.set("AI_COUNCIL_PROJECT_ID", "a1000000");
    sandbox.set("AI_COUNCIL_DELIVERY_LIMITS_TTL_S", "0");
    let window = window_with_ledgers(sandbox.path(), now());
    let named = window.display().to_string();
    let cases = [
        (Some(window.as_path()), "8000", "12"),
        (None, "", ""),
        (Some(window.as_path()), "", "x"),
    ];
    for (dir, inline, spent) in cases {
        let before = now();
        let bash = body_by_bash(
            &sandbox,
            if dir.is_some() { &named } else { "" },
            inline,
            spent,
        );
        let program = bodies_by_program(dir, inline, spent, before);
        assert!(program.contains(&bash), "bash {bash}\nprogram {program:?}");
    }
}

#[test]
fn the_request_body_carries_the_reader_s_window() {
    let mut sandbox = Sandbox::new();
    sandbox.set("AI_COUNCIL_PROJECT_ID", "a1000000");
    let window = window_with_ledgers(sandbox.path(), now());
    let named = window.display().to_string();
    let known = body_by_bash(&sandbox, &named, "8000", "12");
    assert_eq!(
        known["window"]["knowledge"],
        json!(["fqn/a", "fqn/b", "fqn/дом"]),
        "control"
    );
    assert_eq!(
        known["window"]["conventions"].as_object().unwrap().len(),
        2,
        "control: k1 and k5"
    );
}

fn answers() -> Vec<Value> {
    vec![
        json!({"text": "hello", "convention_keys": ["k1", 7], "receipt": "r",
               "knowledge_shown": [["f1", "key1"], ["f2", null], ["f3", ""], ["f4", 7], ["f5"], [], null, ["f6", false]],
               "report": {"b": 1, "a": "дом", "c": [true, null]}}),
        json!({"text": "", "convention_keys": [], "knowledge_shown": [], "receipt": "", "report": null}),
        json!({"text": "t\nwo", "convention_keys": [], "knowledge_shown": [], "receipt": "x"}),
        json!({"text": 5, "convention_keys": [], "knowledge_shown": [], "receipt": ""}),
        json!({"text": "", "convention_keys": [], "knowledge_shown": [], "receipt": "", "report": "x"}),
        json!({"text": "", "convention_keys": [], "knowledge_shown": ["not a row"], "receipt": ""}),
        json!({"text": "", "knowledge_shown": [], "receipt": ""}),
    ]
}

const LAID_OUT: [&str; 5] = ["text", "conventions", "knowledge", "receipt", "report"];

fn laid_out(dir: &Path) -> Vec<Option<String>> {
    LAID_OUT
        .iter()
        .map(|name| std::fs::read_to_string(dir.join(name)).ok())
        .collect()
}

/// One answer through bash and through the program, in directories of its own.
fn compare_answer(sandbox: &Sandbox, i: usize, answer: &Value) {
    let at = |name: String| sandbox.path().join(name);
    let (file, bash_dir, program_dir) = (
        at(format!("a{i}.json")),
        at(format!("b{i}")),
        at(format!("p{i}")),
    );
    std::fs::write(&file, answer.to_string()).unwrap();
    std::fs::create_dir_all(&bash_dir).unwrap();
    std::fs::create_dir_all(&program_dir).unwrap();
    let script = "_hook_file_context_answer \"$1\" \"$2\"; echo $?";
    let args = [file.display().to_string(), bash_dir.display().to_string()];
    let rc = stdout(&sandbox.bash(script, &[&args[0], &args[1]]));
    let read = render::read_answer(answer);
    assert_eq!(
        read.is_some(),
        rc.trim() == "0",
        "a render or not: {answer}"
    );
    if let Some(rendered) = read {
        render::lay_out(&program_dir, &rendered).unwrap();
        assert_eq!(laid_out(&program_dir), laid_out(&bash_dir), "{answer}");
    }
}

#[test]
fn an_answer_is_laid_out_as_the_bash_hook_lays_it_out() {
    let sandbox = Sandbox::new();
    for (i, answer) in answers().iter().enumerate() {
        compare_answer(&sandbox, i, answer);
    }
    let known = render::read_answer(&answers()[0]).unwrap();
    assert_eq!(
        known.knowledge, "f1 key1\nf2\nf3 \nf4 7\nf5\nnull\nnull\nf6\n",
        "control: jq's truth"
    );
    assert_eq!(known.text, "hello\n");
    assert_eq!(
        render::read_answer(&answers()[1]).unwrap(),
        Rendered::default(),
        "control: an empty render"
    );
}

#[test]
fn the_person_s_limits_are_read_as_the_bash_hook_reads_them() {
    let sandbox = Sandbox::new();
    let cases = [
        json!({}),
        json!({"session_spent": true, "person_has_limits": true, "person_limit_chars": 500}),
        json!({"session_spent": "true", "person_has_limits": 1, "person_limit_chars": -1}),
        json!({"person_limit_chars": 5.5}),
        json!({"person_limit_chars": "500"}),
    ];
    for answer in cases {
        let file = sandbox.path().join("facts.json");
        std::fs::write(&file, answer.to_string()).unwrap();
        let script = "_hook_delivery_facts \"$1\"; printf '%s|%s|%s' \"$HOOK_DELIVERY_SPENT\" \"$HOOK_DELIVERY_COUNTS\" \"$HOOK_DELIVERY_LIMIT\"";
        let bash = stdout(&sandbox.bash(script, &[&file.display().to_string()]));
        let facts = render::delivery_facts(&answer);
        let flag = |on: bool| if on { "1" } else { "" };
        let limit = facts.limit.map_or_else(String::new, |n| n.to_string());
        let program = format!("{}|{}|{limit}", flag(facts.spent), flag(facts.counts));
        assert_eq!(program, bash, "{answer}");
    }
    assert!(
        render::delivery_facts(&json!({"session_spent": true})).spent,
        "control"
    );
    // A deliberate difference: jq 1.7 reads 5.0 as "5.0", the bash hook's interpreter road and the
    // program as no limit; the server sends integers.
    assert_eq!(
        render::delivery_facts(&json!({"person_limit_chars": 5.0})).limit,
        None
    );
}

#[test]
fn the_session_s_count_is_read_as_hook_delivery_spent_reads_it() {
    let sandbox = Sandbox::new();
    let root = std::path::PathBuf::from(sandbox.var("AI_COUNCIL_STATE_ROOT"));
    let dir = council_hooks::state::ensure_session_dir(&root, "s-spent").unwrap();
    for held in [
        None,
        Some(""),
        Some("123"),
        Some("123\n456"),
        Some("12a"),
        Some(" 12"),
        Some("0042\n"),
    ] {
        let file = dir.join("delivered-chars");
        match held {
            Some(text) => std::fs::write(&file, text).unwrap(),
            None => drop(std::fs::remove_file(&file)),
        }
        // Compared as the number the body carries: bash keeps `0042` as written, jq reads it as 42.
        let bash: u64 = stdout(&sandbox.bash("hook_delivery_spent s-spent", &[]))
            .parse()
            .unwrap();
        assert_eq!(render::spent_so_far(&dir), bash, "{held:?}");
    }
}

//! The rulebook a narrow channel cannot carry at once: `council-hooks --agent codex
//! deliver-to-agent` hands it over in PAGES, on Codex's own recorded payload
//! (`payloads/codex/before-shell.json`) and against a stand-in Council that renders the rulebook
//! once. A page ends on a rule's boundary and fits the text beside a call (9 900 bytes, measured on
//! 0.169.0); it rides BESIDE the call as `additionalContext` and blocks nothing — measured on
//! 0.177.1, `additionalContext` reaches the model where a refusal inside an `exec` cell is lost
//! (`knowledge/note/2e07764e…`). The window's marker is written when the LAST page is handed over,
//! and a rule longer than the channel is named, never cut.
//!
//! The queue still rides in a refusal, owed until the reader's record shows it arrived: a receipt
//! recorded under ANOTHER call (Codex's `wait`) settles it by the refusal's own words.
//!
//! What it does not do: call a page the whole rulebook — each page's first line names its part, and
//! the transcript witness deliberately does not read it as a delivery (`rulebook::transcript_holds`).

mod support;

use std::fs;
use std::path::PathBuf;

use serde_json::{json, Value};
use support::council::Council;
use support::{stdout, Sandbox};

const SESSION: &str = "s-codex-pages";
const PROJECT: &str = "p-1";
/// The text beside a call that Codex delivers whole, as the adapter declares it.
const BESIDE_BYTES: usize = 9_900;
/// What Codex writes in front of a refusal's reason in its session record.
const REFUSED: &str = "Command blocked by PreToolUse hook: ";
const CODEX: &str = include_str!("payloads/codex/before-shell.json");
const CLAUDE_CODE: &str = include_str!("payloads/claude-code/before-read.json");

struct Stand {
    sandbox: Sandbox,
    _council: Council,
    project: PathBuf,
    record: PathBuf,
}

/// One rule as the server renders it: the rule's own line, its body, and the FQN tag at the end.
fn rule(slug: &str, body: &str) -> String {
    format!("  [MUST] rule {slug}\n## The rule\n{body} (convention/{slug})")
}

/// A rulebook the server composes of `rules`, in the shape `project_rules._Plan.compose` prints.
fn rulebook(rules: &[String]) -> String {
    let mut out = String::from("Project rules:");
    for one in rules {
        out.push('\n');
        out.push_str(one);
    }
    out
}

/// The version rows the server sends beside the render, one per rule.
fn versions(rules: &[String]) -> Vec<Value> {
    rules
        .iter()
        .map(|one| {
            let (_, slug) = one.rsplit_once("(convention/").unwrap();
            let slug = slug.trim_end_matches(')');
            json!([format!("p-1::convention/{slug}"), format!("v-{slug}")])
        })
        .collect()
}

/// `count` rules, each with about `bytes` of body.
fn rules(count: usize, bytes: usize) -> Vec<String> {
    (1..=count)
        .map(|n| {
            let body = format!("Body of rule {n}. ").repeat(bytes / 18 + 1);
            rule(&format!("rule-{n}"), &body)
        })
        .collect()
}

/// `window-<n>`: the reader's window directory, as `window::window_dir` names it.
fn is_window(name: &std::ffi::OsStr) -> bool {
    name.to_string_lossy().starts_with("window-")
}

/// A checkout known to Council as `PROJECT`, and a Council that renders `text` for its rulebook.
fn stand(text: &str, rows: &[Value]) -> Stand {
    let answer = json!({"text": text, "versions": rows, "person_has_limits": true}).to_string();
    let (council, url) = Council::serve(&[("POST /mcp/hooks/project-rules", &answer)]);
    let mut sandbox = Sandbox::new();
    for (name, value) in [
        ("AI_COUNCIL_URL", url.clone()),
        ("AI_COUNCIL_MCP_URL", format!("{url}/mcp")),
        ("AI_COUNCIL_API_TOKEN", "aic_test".to_owned()),
        ("AI_COUNCIL_RETRIES", "0".to_owned()),
    ] {
        sandbox.set(name, &value);
    }
    let root = PathBuf::from(sandbox.var("AI_COUNCIL_STATE_ROOT"));
    let project = sandbox.path().join("proj");
    fs::create_dir_all(project.join("src")).unwrap();
    fs::write(project.join("src/a.py"), "x = 1\n").unwrap();
    let cache = council_hooks::project::resolution_file(&root, &project, "proj");
    fs::create_dir_all(cache.parent().unwrap()).unwrap();
    fs::write(cache, PROJECT).unwrap();
    let record = sandbox.path().join("rollout.jsonl");
    fs::write(&record, "").unwrap();
    Stand {
        sandbox,
        _council: council,
        project,
        record,
    }
}

impl Stand {
    /// One more line in the agent's own record, as the agent appends it.
    fn record_line(&self, record: Value) {
        let mut held = fs::read_to_string(&self.record).unwrap();
        held.push_str(&record.to_string());
        held.push('\n');
        fs::write(&self.record, held).unwrap();
    }

    /// What the agent wrote down after the call: the reason of the refusal it got.
    fn record_refusal(&self, call: &str, reason: &str) {
        self.record_line(json!({"type": "response_item", "payload": {
            "type": "function_call_output", "call_id": call,
            "output": format!("{REFUSED}{reason}"),
        }}));
    }

    /// What Codex 0.177.1 writes down when the refusal of a command inside an `exec` cell reaches it
    /// later: the text arrives as the result of ANOTHER call (the cell's `wait`), never under the
    /// refused call's id — measured on the owner's session, `knowledge/note/3403ee36…`.
    fn record_wait_receipt(&self, call: &str, reason: &str) {
        let output = format!(
            "Script failed\nWall time 0.0 seconds\nOutput:\nScript error:\n{REFUSED}{reason}"
        );
        self.record_line(json!({"type": "response_item", "payload": {
            "type": "function_call_output", "call_id": call, "output": output,
        }}));
    }

    /// What the agent wrote down for a call that RAN: no refusal reached it.
    fn record_ran(&self, call: &str) {
        self.record_line(json!({"type": "response_item", "payload": {
            "type": "function_call_output", "call_id": call, "output": "x = 1\n",
        }}));
    }

    /// An item another hook queued for this reader, waiting for the next hand-over.
    fn queue_item(&self, name: &str, text: &str) {
        let root = PathBuf::from(self.sandbox.var("AI_COUNCIL_STATE_ROOT"));
        let queue = root.join(SESSION).join("pending-delivery");
        fs::create_dir_all(&queue).unwrap();
        fs::write(queue.join(name), text).unwrap();
    }

    fn expire_receipt_grace(&self, call: &str) {
        let root = PathBuf::from(self.sandbox.var("AI_COUNCIL_STATE_ROOT"));
        let phrase = root
            .join(SESSION)
            .join("owed-delivery")
            .join(call)
            .join("phrase");
        fs::File::open(phrase)
            .unwrap()
            .set_modified(std::time::SystemTime::UNIX_EPOCH)
            .unwrap();
    }

    /// The answer to a shell call named `call`.
    fn call(&self, agent: &str, recorded: &str, call: &str) -> String {
        let mut payload: Value = serde_json::from_str(recorded).unwrap();
        payload["cwd"] = Value::from(self.project.display().to_string());
        payload["transcript_path"] = Value::from(self.record.display().to_string());
        payload["session_id"] = Value::from(SESSION);
        payload["tool_use_id"] = Value::from(call);
        let output = self.sandbox.hook(
            &["--agent", agent, "deliver-to-agent"],
            &payload.to_string(),
        );
        assert_eq!(output.status.code(), Some(0), "{output:?}");
        stdout(&output)
    }

    /// Every page until the window is marked, in the order the calls carried them.
    fn page_all(&self, agent: &str, recorded: &str) -> Vec<String> {
        let mut taken = Vec::new();
        for n in 1..=30 {
            let answer = self.call(agent, recorded, &format!("call_{n}"));
            match page_of(&answer) {
                Some(page) => taken.push(page),
                None if self.marker().is_file() => return taken,
                None => panic!("nothing handed over on call {n}:\n{}", self.log_tail(30)),
            }
            if self.marker().is_file() {
                return taken;
            }
        }
        panic!("the rulebook never finished: {} page(s)", taken.len());
    }

    fn log_tail(&self, lines: usize) -> String {
        let log =
            fs::read_to_string(self.sandbox.var("AI_COUNCIL_HOOK_LOG_FILE")).unwrap_or_default();
        let tail: Vec<&str> = log.lines().rev().take(lines).collect();
        tail.into_iter().rev().collect::<Vec<_>>().join("\n")
    }

    /// The reader's current window — `window-*`, in the agent's directory under the session.
    fn window(&self) -> Option<PathBuf> {
        let root = PathBuf::from(self.sandbox.var("AI_COUNCIL_STATE_ROOT"));
        let session = root.join(SESSION);
        let mut found: Vec<PathBuf> = Vec::new();
        for entry in fs::read_dir(&session).ok()?.flatten() {
            let path = entry.path();
            if !path.is_dir() {
                continue;
            }
            let windows = if path.file_name().is_some_and(is_window) {
                vec![path]
            } else {
                fs::read_dir(&path)
                    .map(|inner| {
                        inner
                            .flatten()
                            .map(|one| one.path())
                            .filter(|one| one.file_name().is_some_and(is_window))
                            .collect()
                    })
                    .unwrap_or_default()
            };
            found.extend(windows);
        }
        found.sort();
        found.pop()
    }

    fn marker(&self) -> PathBuf {
        self.window()
            .unwrap_or_else(|| PathBuf::from("/nonexistent-window"))
            .join(format!("rulebook-{PROJECT}"))
    }

    fn journal(&self) -> String {
        fs::read_to_string(format!("{}.versions", self.marker().display())).unwrap_or_default()
    }
}

/// The text a call handed over BESIDE it (`additionalContext`).
fn context_of(answer: &str) -> String {
    let answer: Value = serde_json::from_str(answer).unwrap_or(Value::Null);
    answer["hookSpecificOutput"]["additionalContext"]
        .as_str()
        .unwrap_or_default()
        .to_owned()
}

/// The page itself: the text after the part sentence that opens the context block.
fn page_of(answer: &str) -> Option<String> {
    let context = context_of(answer);
    let (_, rest) = context.split_once("\n\n")?;
    (!rest.trim().is_empty()).then(|| rest.to_owned())
}

/// The first line of a page's context block: which part this is.
fn part_of(answer: &str) -> String {
    context_of(answer)
        .lines()
        .next()
        .unwrap_or_default()
        .to_owned()
}

/// The refusal's reason, as the client hands it to the model.
fn reason_of(answer: &str) -> String {
    let answer: Value = serde_json::from_str(answer).unwrap_or(Value::Null);
    answer["hookSpecificOutput"]["permissionDecisionReason"]
        .as_str()
        .unwrap_or_default()
        .to_owned()
}

/// The text a REFUSAL handed over: between the hand-over's own sentence and its closing note.
fn refusal_page(answer: &str) -> Option<String> {
    let reason = reason_of(answer);
    let opening = " was not run yet — this session is receiving ";
    let rest = &reason[reason.find(opening)? + opening.len()..];
    let body = &rest[rest.find(".\n\n")? + 3..];
    let end = body
        .find("\nThat text is")
        .or_else(|| body.find("\nThe hook blocks only"))?;
    Some(body[..end].to_owned())
}

#[test]
fn a_rulebook_wider_than_the_channel_arrives_in_pages_beside_the_call() {
    let all = rules(15, 3_000);
    let full = rulebook(&all);
    assert!(
        full.len() > 4 * BESIDE_BYTES,
        "the fixture is wider than a page"
    );
    let stand = stand(&full, &versions(&all));
    let taken = stand.page_all("codex", CODEX);
    assert!(
        taken.len() >= 4,
        "a rulebook of {} bytes came in {} page(s)",
        full.len(),
        taken.len()
    );
    every_page_fits_the_channel(&taken);
    the_pages_cover_the_rulebook(&full, &taken);
    let journal = stand.journal();
    for n in 1..=15 {
        assert!(
            journal.contains(&format!("convention/rule-{n}\t")),
            "the window's journal names rule {n}: {journal}"
        );
    }
}

/// Each page is what Codex delivers beside a call, and it ends on a rule's own line.
fn every_page_fits_the_channel(taken: &[String]) {
    for (n, page) in taken.iter().enumerate() {
        assert!(
            page.len() <= BESIDE_BYTES,
            "page {} is {} bytes, more than the channel carries",
            n + 1,
            page.len()
        );
        assert!(
            page.trim_end().ends_with(')'),
            "page {} ends on a rule's own line: …{}",
            n + 1,
            &page[page.len().saturating_sub(60)..]
        );
    }
}

/// The pages, in order, cover the rulebook. Each refusal trims the page's own ends, so a page is
/// looked up rather than concatenated.
fn the_pages_cover_the_rulebook(full: &str, taken: &[String]) {
    let mut cursor = 0;
    for page in taken {
        let needle = page.trim();
        let at = full[cursor..]
            .find(needle)
            .unwrap_or_else(|| panic!("page {} does not continue the rulebook", taken.len()));
        cursor += at + needle.len();
    }
    assert!(
        full[cursor..].trim().is_empty(),
        "the pages cover the rulebook to its end: {} left",
        &full[cursor..][..80.min(full.len() - cursor)]
    );
}

#[test]
fn every_page_names_its_part_and_no_call_is_blocked() {
    let all = rules(15, 3_000);
    let full = rulebook(&all);
    let stand = stand(&full, &versions(&all));
    let mut seen = 0;
    for n in 1..=30 {
        let answer = stand.call("codex", CODEX, &format!("call_{n}"));
        assert!(
            reason_of(&answer).is_empty(),
            "a page blocks no call: {answer}"
        );
        let Some(_page) = page_of(&answer) else {
            break;
        };
        let part = part_of(&answer);
        assert!(
            part.contains(&format!("part {n} of ")),
            "page {n} names its part: {part}"
        );
        seen += 1;
        if stand.marker().is_file() {
            break;
        }
    }
    assert!(seen >= 4, "the rulebook came in {seen} page(s)");
    assert!(
        std::fs::read_to_string(&stand.record)
            .unwrap_or_default()
            .is_empty(),
        "no record was written: the pages do not wait for a receipt"
    );
}

#[test]
fn an_agent_with_a_wide_channel_is_handed_the_rulebook_whole() {
    let all = rules(15, 3_000);
    let full = rulebook(&all);
    let stand = stand(&full, &versions(&all));
    let answer = stand.call("claude-code", CLAUDE_CODE, "call_whole");
    let page = refusal_page(&answer).expect("the rulebook went with the call");
    assert_eq!(
        page.trim_end(),
        full.trim_end(),
        "one call carries the whole rulebook"
    );
    assert!(
        context_of(&answer).is_empty(),
        "a wide channel is not given the same text twice"
    );
}

#[test]
fn a_rule_longer_than_the_channel_is_named_and_left_out_of_the_journal() {
    let mut all = rules(3, 200);
    all.push(rule("rule-huge", &"x".repeat(BESIDE_BYTES + 500)));
    let full = rulebook(&all);
    let stand = stand(&full, &versions(&all));

    let taken = stand.page_all("codex", CODEX);
    let pages: String = taken.concat();
    assert!(
        !pages.contains(&"x".repeat(200)),
        "a rule longer than the channel is not cut into it"
    );
    assert!(
        pages.contains("rule-huge"),
        "the rule that could not be sent is named in the last page: {pages}"
    );
    assert!(
        !stand.journal().contains("convention/rule-huge"),
        "the journal does not claim a rule the window never saw: {}",
        stand.journal()
    );
    assert!(
        stand.journal().contains("convention/rule-1\t"),
        "the rules that did go are in the journal: {}",
        stand.journal()
    );
}

/// The stand-in for a rule that could not be sent is a sentence, not a rule's own line: a name is a
/// pointer, never a stand-in wearing the rule's markings.
#[test]
fn what_could_not_be_sent_is_a_sentence_not_a_rule() {
    let mut all = rules(2, 200);
    all.push(rule("rule-huge", &"x".repeat(BESIDE_BYTES + 500)));
    let full = rulebook(&all);
    let stand = stand(&full, &versions(&all));
    let taken = stand.page_all("codex", CODEX);
    let last = taken.last().unwrap();
    let line = last
        .lines()
        .find(|line| line.contains("rule-huge"))
        .unwrap_or_default();
    assert!(
        !line.trim_start().starts_with("[MUST]") && !line.trim_start().starts_with("[SHOULD]"),
        "the stand-in does not wear the rule's markings: {line}"
    );
}

/// A receipt for a queued item, recorded under ANOTHER call (Codex's `wait`), settles it by the
/// refusal's own words.
#[test]
fn a_receipt_under_another_call_settles_a_queued_item() {
    let all = rules(15, 3_000);
    let full = rulebook(&all);
    let stand = stand(&full, &versions(&all));
    stand.queue_item("ctx-1", "Rules for src/a.py\n");
    let first = stand.call("codex", CODEX, "call_1");
    let reason = reason_of(&first);
    assert!(
        reason.contains("deferred item"),
        "the queued item is refused: {reason}"
    );
    assert!(page_of(&first).is_some(), "the page still rides beside it");

    stand.record_wait_receipt("call_wait", &reason);
    let second = stand.call("codex", CODEX, "call_2");
    assert!(
        reason_of(&second).is_empty(),
        "the receipt settled the item; nothing is refused: {}",
        reason_of(&second)
    );
    assert!(
        part_of(&second).contains("part 2 of"),
        "the next page rides beside the call: {}",
        part_of(&second)
    );
}

/// The same receipt under the call's own id — the path that never needed the words.
#[test]
fn a_receipt_under_the_call_s_own_id_settles_a_queued_item_too() {
    let all = rules(15, 3_000);
    let full = rulebook(&all);
    let stand = stand(&full, &versions(&all));
    stand.queue_item("ctx-1", "Rules for src/a.py\n");
    let first = stand.call("codex", CODEX, "call_1");
    stand.record_refusal("call_1", &reason_of(&first));
    let second = stand.call("codex", CODEX, "call_2");
    assert!(reason_of(&second).is_empty(), "the item was settled");
}

/// Nothing in the record: the item comes back once the debt's verdicts run out.
#[test]
fn an_item_without_a_receipt_comes_again() {
    let all = rules(15, 3_000);
    let full = rulebook(&all);
    let stand = stand(&full, &versions(&all));
    stand.queue_item("ctx-1", "Rules for src/a.py\n");
    let first = stand.call("codex", CODEX, "call_1");
    assert!(reason_of(&first).contains("deferred item"));
    stand.record_ran("call_wait");
    let held = stand.call("codex", CODEX, "call_2");
    assert!(
        reason_of(&held).is_empty() && page_of(&held).is_none(),
        "nothing new goes on the held call"
    );
    stand.expire_receipt_grace("call_1");
    let again = stand.call("codex", CODEX, "call_3");
    assert!(
        reason_of(&again).contains("deferred item"),
        "the item nobody confirmed comes again: {}",
        reason_of(&again)
    );
}

/// The same sentence recorded BEFORE the debt was opened is not a receipt for it: the witness reads
/// only what the record gained after the hand-over.
#[test]
fn a_refusal_recorded_before_the_debt_does_not_confirm_it() {
    let all = rules(15, 3_000);
    let full = rulebook(&all);
    // The same queue sentence is known from one stand.
    let learned = stand(&full, &versions(&all));
    learned.queue_item("ctx-1", "Rules for src/a.py\n");
    let reason = reason_of(&learned.call("codex", CODEX, "call_learn"));
    assert!(reason.contains("deferred item"), "a refusal was made");

    let stand = stand(&full, &versions(&all));
    stand.queue_item("ctx-1", "Rules for src/a.py\n");
    stand.record_wait_receipt("call_old", &reason);
    let first = stand.call("codex", CODEX, "call_1");
    assert!(reason_of(&first).contains("deferred item"));
    let _held = stand.call("codex", CODEX, "call_2");
    stand.expire_receipt_grace("call_1");
    let again = stand.call("codex", CODEX, "call_3");
    assert!(
        reason_of(&again).contains("deferred item"),
        "a sentence the record already held before the debt is not its receipt: {}",
        reason_of(&again)
    );
}

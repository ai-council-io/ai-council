//! The rulebook a narrow channel cannot carry at once: `council-hooks --agent codex
//! deliver-to-agent` hands it over in PAGES, on Codex's own recorded payload
//! (`payloads/codex/before-shell.json`) and against a stand-in Council that renders the rulebook
//! once. A page ends on a rule's boundary and fits the text beside a call (9 900 bytes, measured on
//! 0.169.0); the window's marker is written only when the reader confirmed the LAST page; a page the
//! record does not show comes again, and a rule longer than the channel is named, never cut.
//!
//! What it does not do: call a page the whole rulebook — each page's sentence says "part k of n of
//! the project rulebook", which the transcript witness deliberately does not read as a delivery
//! (`rulebook::transcript_holds`), so only the last page's arrival writes the marker.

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
    /// What the agent wrote down after the call: the reason of the refusal it got.
    fn record_refusal(&self, call: &str, reason: &str) {
        let line = json!({"type": "response_item", "payload": {
            "type": "function_call_output", "call_id": call,
            "output": format!("{REFUSED}{reason}"),
        }});
        let mut held = fs::read_to_string(&self.record).unwrap();
        held.push_str(&line.to_string());
        held.push('\n');
        fs::write(&self.record, held).unwrap();
    }

    /// What the agent wrote down for a call that RAN: the refusal never arrived, and the page it
    /// carried was lost with it.
    fn record_ran(&self, call: &str) {
        let line = json!({"type": "response_item", "payload": {
            "type": "function_call_output", "call_id": call, "output": "x = 1\n",
        }});
        let mut held = fs::read_to_string(&self.record).unwrap();
        held.push_str(&line.to_string());
        held.push('\n');
        fs::write(&self.record, held).unwrap();
    }

    /// The hand-over's answer to a shell call named `call`.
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

    /// One hand-over, with the hook's own log in the message when there was none.
    fn one(&self, agent: &str, recorded: &str, call: &str) -> (String, String) {
        let answer = self.call(agent, recorded, call);
        let reason = reason_of(&answer);
        let page = handed_over(&answer).unwrap_or_else(|| {
            let log = fs::read_to_string(self.sandbox.var("AI_COUNCIL_HOOK_LOG_FILE"))
                .unwrap_or_default();
            let tail: Vec<&str> = log.lines().rev().take(20).collect();
            let tail: Vec<&str> = tail.into_iter().rev().collect();
            panic!("no hand-over on {call}:\n{}", tail.join("\n"));
        });
        (page, reason)
    }

    /// Every hand-over until the window is marked, each with its reason recorded as the agent does.
    fn hand_over_all(&self, agent: &str, recorded: &str) -> Vec<(String, String)> {
        let mut taken = Vec::new();
        for n in 1..=12 {
            let call = format!("call_{n}");
            let answer = self.call(agent, recorded, &call);
            let reason = reason_of(&answer);
            if reason.is_empty() {
                // Nothing left to hand over: the last page arrived on the call before and its
                // arrival wrote the window's marker.
                if self.marker().is_file() {
                    return taken;
                }
                let log = fs::read_to_string(self.sandbox.var("AI_COUNCIL_HOOK_LOG_FILE"))
                    .unwrap_or_default();
                let tail: Vec<&str> = log.lines().rev().take(30).collect();
                let tail: Vec<&str> = tail.into_iter().rev().collect();
                panic!(
                    "nothing handed over on call {n}; hook log:\n{}",
                    tail.join("\n")
                );
            }
            let page = handed_over(&answer)
                .unwrap_or_else(|| panic!("no hand-over on call {n}: {reason}"));
            taken.push((page, reason.clone()));
            self.record_refusal(&call, &reason);
            if self.marker().is_file() {
                return taken;
            }
        }
        panic!("the rulebook never finished: {} hand-over(s)", taken.len());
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

/// The refusal's reason, as the client hands it to the model.
fn reason_of(answer: &str) -> String {
    let answer: Value = serde_json::from_str(answer).unwrap_or(Value::Null);
    answer["hookSpecificOutput"]["permissionDecisionReason"]
        .as_str()
        .unwrap_or_default()
        .to_owned()
}

/// The text a refusal handed over: between the hand-over's own sentence and its closing note.
fn handed_over(answer: &str) -> Option<String> {
    let reason = reason_of(answer);
    let opening = " was not run yet — this session is receiving ";
    let rest = &reason[reason.find(opening)? + opening.len()..];
    let body = &rest[rest.find(".\n\n")? + 3..];
    let end = body
        .find("\nThat text is")
        .or_else(|| body.find("\nThe hook blocks only"))?;
    Some(body[..end].to_owned())
}

/// The sentence that names what this call handed over.
fn said(reason: &str) -> String {
    reason
        .lines()
        .find(|line| line.contains("was not run yet — this session is receiving"))
        .unwrap_or_default()
        .to_owned()
}

#[test]
fn a_rulebook_wider_than_the_channel_arrives_in_pages_that_end_on_a_rule() {
    let all = rules(15, 3_000);
    let full = rulebook(&all);
    assert!(
        full.len() > 4 * BESIDE_BYTES,
        "the fixture is wider than a page"
    );
    let stand = stand(&full, &versions(&all));
    let taken = stand.hand_over_all("codex", CODEX);
    assert!(
        taken.len() >= 4,
        "a rulebook of {} bytes came in {} hand-over(s)",
        full.len(),
        taken.len()
    );
    every_page_fits_the_channel(&taken);
    the_pages_cover_the_rulebook(&full, &taken);
    every_page_names_its_part(&taken);
    let journal = stand.journal();
    for n in 1..=15 {
        assert!(
            journal.contains(&format!("convention/rule-{n}\t")),
            "the window's journal names rule {n}: {journal}"
        );
    }
}

/// Each page is what Codex delivers whole beside a call, and it ends on a rule's own line.
fn every_page_fits_the_channel(taken: &[(String, String)]) {
    for (n, (page, _)) in taken.iter().enumerate() {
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
fn the_pages_cover_the_rulebook(full: &str, taken: &[(String, String)]) {
    let mut cursor = 0;
    for (page, _) in taken {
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

/// Every page says which part it is; the last one names itself the last.
fn every_page_names_its_part(taken: &[(String, String)]) {
    let first = said(&taken[0].1);
    assert!(
        first.contains(&format!(
            "part 1 of {} of the project rulebook",
            taken.len()
        )),
        "the sentence says which part this is: {first}"
    );
    let last = said(&taken.last().unwrap().1);
    assert!(
        last.contains(&format!(
            "part {} of {} of the project rulebook",
            taken.len(),
            taken.len()
        )),
        "the last page names itself the last: {last}"
    );
}

#[test]
fn an_agent_with_a_wide_channel_is_handed_the_rulebook_whole() {
    let all = rules(15, 3_000);
    let full = rulebook(&all);
    let stand = stand(&full, &versions(&all));
    let answer = stand.call("claude-code", CLAUDE_CODE, "call_whole");
    let page = handed_over(&answer).expect("the rulebook went with the call");
    assert_eq!(
        page.trim_end(),
        full.trim_end(),
        "one call carries the whole rulebook"
    );
    let sentence = said(&reason_of(&answer));
    assert!(
        sentence.contains("the project rulebook in full"),
        "the sentence says the whole rulebook went: {sentence}"
    );
}

#[test]
fn a_page_the_record_does_not_show_is_sent_again() {
    let all = rules(15, 3_000);
    let full = rulebook(&all);
    let stand = stand(&full, &versions(&all));
    let (first, _) = stand.one("codex", CODEX, "call_1");
    // The record shows the call RAN — the refusal was lost to another hook's refusal on the same
    // call — so the next call hands the same page over again rather than moving on to the next one.
    stand.record_ran("call_1");
    let (again, _) = stand.one("codex", CODEX, "call_2");
    assert_eq!(again, first, "the page nobody saw comes again");
    assert!(
        !stand.marker().is_file(),
        "the window is not marked by a page"
    );
}

#[test]
fn a_rule_longer_than_the_channel_is_named_and_left_out_of_the_journal() {
    let mut all = rules(3, 200);
    all.push(rule("rule-huge", &"x".repeat(BESIDE_BYTES + 500)));
    let full = rulebook(&all);
    let stand = stand(&full, &versions(&all));

    let taken = stand.hand_over_all("codex", CODEX);
    let pages: String = taken.iter().map(|(page, _)| page.as_str()).collect();
    let reasons: String = taken.iter().map(|(_, reason)| reason.as_str()).collect();
    assert!(
        !pages.contains(&"x".repeat(200)),
        "a rule longer than the channel is not cut into it"
    );
    assert!(
        reasons.contains("rule-huge"),
        "the rule that could not be sent is named: {reasons}"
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
    let taken = stand.hand_over_all("codex", CODEX);
    let last = &taken.last().unwrap().1;
    let line = last
        .lines()
        .find(|line| line.contains("rule-huge"))
        .unwrap_or_default();
    assert!(
        !line.trim_start().starts_with("[MUST]") && !line.trim_start().starts_with("[SHOULD]"),
        "the stand-in does not wear the rule's markings: {line}"
    );
}

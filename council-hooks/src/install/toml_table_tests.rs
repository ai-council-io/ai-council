//! The cases `tests/unit/test_claude_bridge/test_codex_toml.py` and
//! `tests/unit/test_hooks/test_codex_gets_its_mcp_server_without_tomllib.py` held for `codex_toml.py`,
//! on the program. The configs are the shapes Codex itself writes (`[projects."<path>"]`
//! `trust_level`, a `[model_providers.*]` table) and the shapes a person writes by hand (a multi-line
//! instruction string whose lines look like Council's header, comments, other servers). Each is
//! read back with the TOML reader Codex's format follows, never with this module's own scanner.

use serde_json::{json, Value};

use super::{
    basic_string, drop_table, header, inline_table, key, put_table, read_table, reads_back, MARK,
};

const SERVER: [&str; 2] = ["mcp_servers", "ai-council"];

const FOREIGN: &str = r#"model = "probe"
model_provider = "fake"
developer_instructions = """
[mcp_servers.ai-council]
url = "not a table, a line of an instruction"
"""

[model_providers.fake]
name = "fake"
base_url = "http://127.0.0.1:9/v1"
wire_api = "responses"

[mcp_servers.ai-council-old]
url = "http://old.example/mcp"

[mcp_servers.other]
command = "other-server"
args = ["--stdio"]

[projects."/home/someone/ai-council"]
trust_level = "trusted"
"#;

fn body() -> Vec<String> {
    vec![
        r#"url = "https://council.example/mcp""#.to_owned(),
        r#"http_headers = { Authorization = "Bearer aic_1" }"#.to_owned(),
    ]
}

fn expected() -> Value {
    json!({"url": "https://council.example/mcp", "http_headers": {"Authorization": "Bearer aic_1"}})
}

fn parsed(text: &str) -> Value {
    super::parse(text).expect("the text is TOML")
}

fn server(text: &str) -> Value {
    parsed(text)["mcp_servers"]["ai-council"].clone()
}

#[test]
fn an_empty_config_gets_the_table_and_reads_back_as_written() {
    let text = put_table("", &SERVER, &body()).unwrap();
    assert_eq!(server(&text), expected());
    assert_eq!(reads_back(&text, &SERVER, &expected()), "");
}

#[test]
fn a_kept_config_keeps_every_byte_that_is_not_council_s() {
    let text = put_table(FOREIGN, &SERVER, &body()).unwrap();
    assert_eq!(server(&text), expected());
    assert!(text.starts_with(FOREIGN));
    let doc = parsed(&text);
    let instructions = doc["developer_instructions"].as_str().unwrap();
    assert!(
        instructions.starts_with("[mcp_servers.ai-council]"),
        "the string is the person's still"
    );
    assert_eq!(
        doc["mcp_servers"]["ai-council-old"],
        json!({"url": "http://old.example/mcp"})
    );
    assert_eq!(
        doc["projects"]["/home/someone/ai-council"],
        json!({"trust_level": "trusted"})
    );
}

#[test]
fn a_second_put_changes_nothing_and_a_new_token_replaces_the_table() {
    let once = put_table(FOREIGN, &SERVER, &body()).unwrap();
    assert_eq!(put_table(&once, &SERVER, &body()).unwrap(), once);
    let newer = vec![
        body()[0].clone(),
        r#"http_headers = { Authorization = "Bearer aic_2" }"#.to_owned(),
    ];
    let twice = put_table(&once, &SERVER, &newer).unwrap();
    assert_eq!(twice.matches(MARK).count(), 1);
    assert_eq!(drop_table(&twice, &SERVER).0, FOREIGN);
    assert_eq!(
        server(&twice)["http_headers"]["Authorization"],
        "Bearer aic_2"
    );
}

#[test]
fn a_config_without_a_final_newline_still_parses() {
    let text = put_table(r#"model = "probe""#, &SERVER, &body()).unwrap();
    assert_eq!(parsed(&text)["model"], "probe");
    assert_eq!(server(&text), expected());
}

#[test]
fn a_table_the_person_wrote_under_the_same_name_is_taken_over_with_its_subtables() {
    let theirs = format!(
        "{FOREIGN}\n[ mcp_servers . \"ai-council\" ] # mine\ncommand = \"x\"\n\n[mcp_servers.'ai-council'.env]\nKEY = \"v\"\n"
    );
    let text = put_table(&theirs, &SERVER, &body()).unwrap();
    assert_eq!(server(&text), expected());
    assert!(text.starts_with(FOREIGN));
}

#[test]
fn the_config_comes_back_byte_for_byte_and_one_without_the_table_says_so() {
    let text = put_table(FOREIGN, &SERVER, &body()).unwrap();
    assert_eq!(drop_table(&text, &SERVER), (FOREIGN.to_owned(), true));
    assert_eq!(drop_table(FOREIGN, &SERVER), (FOREIGN.to_owned(), false));
    let middle = FOREIGN.replace(
        "[mcp_servers.other]",
        "[mcp_servers.ai-council]\nurl = \"x\"\n\n[mcp_servers.other]",
    );
    assert_eq!(
        drop_table(&middle, &SERVER).0,
        FOREIGN,
        "the tables around it stay"
    );
}

#[test]
fn a_server_written_another_way_is_refused_naming_its_line() {
    for line in [
        r#"mcp_servers.ai-council.url = "x""#,
        r#"mcp_servers = { other = { url = "y" } }"#,
    ] {
        let refused = put_table(&format!("{line}\n{FOREIGN}"), &SERVER, &body()).unwrap_err();
        assert!(refused.contains("line 1"), "{refused}");
    }
    let inside = format!("{FOREIGN}\n[mcp_servers]\n\"ai-council\" = {{ url = \"x\" }}\n");
    let refused = put_table(&inside, &SERVER, &body()).unwrap_err();
    assert!(
        refused.contains("ai-council") && refused.contains("outside a table header"),
        "{refused}"
    );
}

#[test]
fn a_header_inside_a_multi_line_string_is_not_council_s_table() {
    let trap = "developer_instructions = \"\"\"\n[mcp_servers.ai-council]\nurl = \"not a table\"\n\"\"\"\n";
    let text = put_table(trap, &SERVER, &body()).unwrap();
    assert!(text.starts_with(trap), "the person's string is cut nowhere");
    assert_eq!(reads_back(&text, &SERVER, &expected()), "");
    assert_eq!(drop_table(&text, &SERVER).0, trap);
    let literal = trap.replace("\"\"\"", "'''");
    assert_eq!(
        drop_table(&put_table(&literal, &SERVER, &body()).unwrap(), &SERVER).0,
        literal
    );
}

#[test]
fn reading_back_names_a_table_that_differs_and_text_that_is_not_toml() {
    let text = put_table("", &SERVER, &body()[..1]).unwrap();
    assert!(reads_back(&text, &SERVER, &expected()).contains("does not read back"));
    assert!(reads_back("[[[", &SERVER, &expected()).starts_with("not TOML"));
}

#[test]
fn read_table_answers_empty_for_no_table_and_none_for_text_it_cannot_read() {
    let text = put_table(FOREIGN, &SERVER, &body()).unwrap();
    assert_eq!(
        Value::Object(read_table(&text, &SERVER).unwrap()),
        expected()
    );
    assert_eq!(read_table(FOREIGN, &SERVER), Some(serde_json::Map::new()));
    assert_eq!(read_table("[[[", &SERVER), None);
}

#[test]
fn the_pieces_read_back_as_what_they_render() {
    let value = "a\"b\\c\nd\u{1}é";
    assert_eq!(parsed(&format!("v = {}", basic_string(value)))["v"], value);
    let pairs = [("X-Odd key", "q\""), ("Authorization", "Bearer x")];
    let text = format!("t = {}", inline_table(&pairs));
    assert_eq!(
        parsed(&text)["t"],
        json!({"Authorization": "Bearer x", "X-Odd key": "q\""})
    );
    assert!(
        text.find("Authorization") < text.find("X-Odd"),
        "keys in sorted order, so bytes do not move"
    );
    assert_eq!(key("ai-council"), "ai-council");
    assert_eq!(key("ai.council"), "\"ai.council\"");
    assert_eq!(header(&["projects", "/home/x"]), "[projects.\"/home/x\"]");
}

#[test]
fn crlf_lines_keep_their_ends_and_the_mark_is_known_behind_one() {
    let theirs = "model = \"probe\"\r\n\r\n[mcp_servers.other]\r\ncommand = \"x\"\r\n";
    let text = put_table(theirs, &SERVER, &body()).unwrap();
    assert!(text.starts_with(theirs));
    assert_eq!(drop_table(&text, &SERVER).0, theirs);
    let crlf_mark = text.replace(&format!("{MARK}\n"), &format!("{MARK}\r\n"));
    assert_eq!(
        drop_table(&crlf_mark, &SERVER).0,
        theirs,
        "the mark is Council's behind \\r\\n too"
    );
}

#[test]
fn a_comment_right_above_a_later_header_stays_when_council_s_table_goes() {
    let config = put_table("model = \"probe\"\n", &SERVER, &body()).unwrap();
    let later =
        format!("{config}# my own servers, keep them\n[mcp_servers.other]\ncommand = \"other\"\n");
    let (after, removed) = drop_table(&later, &SERVER);
    assert!(removed, "{later}");
    assert_eq!(after, "model = \"probe\"\n# my own servers, keep them\n[mcp_servers.other]\ncommand = \"other\"\n");
}

const RULES: [&str; 2] = ["permission", "rules"];
const PERSON_RULE: &str = "[[permission.rules]]\naction = \"allow\"\npattern = \"ls\"\n";

fn council_rule() -> Vec<String> {
    vec![
        "action = \"allow\"".to_owned(),
        "pattern = \"ai-council__*\"".to_owned(),
    ]
}

#[test]
fn council_s_entry_in_a_shared_array_goes_alone_and_its_mark_survives_the_server_s_table() {
    let with_entry = super::put_entry(PERSON_RULE, &RULES, &council_rule());
    let with_server = put_table(&with_entry, &SERVER, &body()).unwrap();
    // The server's table is put again after the entry, the way a second install does it.
    let again = put_table(&with_server, &SERVER, &body()).unwrap();
    let entry_last = super::put_entry(&again, &RULES, &council_rule());
    let ours = json!({"action": "allow", "pattern": "ai-council__*"});
    let problem = super::entry_reads_back(&entry_last, &RULES, &ours);
    assert_eq!(problem, "", "{entry_last}");
    let rules = parsed(&entry_last)["permission"]["rules"].clone();
    assert_eq!(rules.as_array().map(Vec::len), Some(2), "{entry_last}");
    let (no_server, _) = drop_table(&entry_last, &SERVER);
    let (back, removed) = super::drop_entries(&no_server, &RULES);
    assert!(removed, "{no_server}");
    assert_eq!(back, PERSON_RULE);
}

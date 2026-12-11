//! The bridge's pieces that need no server: the SSE reader on the wire shapes a server may legally
//! send, and the header and meta names and the file limits spelled as the server spells them. The bridge as a process is
//! driven against a real HTTP server by `tests/unit/test_hooks/test_mcp_bridge.py`
//! (`AI_COUNCIL_TEST_BRIDGE=program`).

use std::io::{self, BufReader, Read};
use std::path::Path;

use council_hooks::bridge::local_files::{
    KNOWLEDGE_FILES_META, KNOWLEDGE_FILES_TOOL, MAX_CALL_BYTES, MAX_FILE_BYTES, MAX_MESSAGE_BYTES,
};
use council_hooks::bridge::{
    absolute_paths_in, read_sse, PATH_FACTS_META, RUN_KIND, RUN_KIND_HEADER, SESSION_ID_HEADER,
    SESSION_SOURCE_HEADER, TREE_HEADER,
};
use serde_json::json;

#[test]
fn sse_joins_multiline_data_and_skips_comments() {
    let stream =
        b": keep-alive comment\nevent: message\ndata: {\"a\":\ndata: 1}\n\ndata: {\"b\": 2}\n\n";
    let messages = read_sse(BufReader::new(&stream[..])).unwrap();
    assert_eq!(messages, vec!["{\"a\":\n1}", "{\"b\": 2}"]);
}

#[test]
fn sse_keeps_an_event_the_stream_ended_inside() {
    let messages = read_sse(BufReader::new(&b"data: {\"c\": 3}"[..])).unwrap();
    assert_eq!(messages, vec!["{\"c\": 3}"]);
}

/// A reader that yields its bytes and then fails as a cut connection does.
struct CutAfter(&'static [u8], io::ErrorKind);

impl Read for CutAfter {
    fn read(&mut self, buf: &mut [u8]) -> io::Result<usize> {
        if self.0.is_empty() {
            return Err(io::Error::new(self.1, "cut"));
        }
        let n = self.0.len().min(buf.len());
        buf[..n].copy_from_slice(&self.0[..n]);
        self.0 = &self.0[n..];
        Ok(n)
    }
}

#[test]
fn a_cut_stream_reads_as_ended_with_what_arrived() {
    let reader = CutAfter(
        b"data: {\"id\": 1}\n\n: ping\n",
        io::ErrorKind::ConnectionReset,
    );
    let messages = read_sse(BufReader::new(reader)).unwrap();
    assert_eq!(messages, vec!["{\"id\": 1}"]);
}

#[test]
fn a_socket_silent_past_the_limit_is_a_failure_not_an_end() {
    let reader = CutAfter(b": ping\n", io::ErrorKind::TimedOut);
    assert!(read_sse(BufReader::new(reader)).is_err());
}

#[test]
fn absolute_paths_are_found_by_shape_once_each_breadth_first() {
    let arguments = json!({
        "file": "/work/a.py",
        "nested": {"deep": ["/work/b.py", "relative/c.py", "/work/a.py"]},
        "text": "/not\na path",
    });
    assert_eq!(
        absolute_paths_in(&arguments),
        vec!["/work/a.py", "/work/b.py"]
    );
}

/// The bridge ships to machines with no repository, so it carries its own copy of the names the
/// server reads; a rename on one side raises nothing anywhere, so they are compared here.
#[test]
fn the_bridge_spells_the_headers_as_the_server_does() {
    let shared = Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("../packages/shared/src/ai_council_shared/mcp_config.py");
    let source = std::fs::read_to_string(shared).unwrap();
    for (name, value) in [
        ("SESSION_ID_HEADER", SESSION_ID_HEADER),
        ("SESSION_SOURCE_HEADER", SESSION_SOURCE_HEADER),
        ("TREE_HEADER", TREE_HEADER),
        ("RUN_KIND_HEADER", RUN_KIND_HEADER),
        ("PATH_FACTS_META", PATH_FACTS_META),
        ("KNOWLEDGE_FILES_TOOL", KNOWLEDGE_FILES_TOOL),
        ("KNOWLEDGE_FILES_META", KNOWLEDGE_FILES_META),
    ] {
        let line = format!("{name} = \"{value}\"");
        assert!(source.contains(&line), "mcp_config.py does not say {line}");
    }
    assert!(
        source.contains(&format!("\"{RUN_KIND}\"")),
        "mcp_config.RUN_KINDS does not name {RUN_KIND}"
    );
}

/// The file limits are mirrors of `mcp_config.py`, held equal here; the server sizes its
/// HTTP body against the same numbers, so a drift here is a 413 or a refusal nobody can explain.
#[test]
fn the_bridge_reads_files_within_the_limits_the_server_was_sized_for() {
    let shared = Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("../packages/shared/src/ai_council_shared/mcp_config.py");
    let source = std::fs::read_to_string(shared).unwrap();
    const MIB: u64 = 1024 * 1024;
    for (name, value) in [
        ("KNOWLEDGE_FILE_MAX_BYTES", MAX_FILE_BYTES),
        ("KNOWLEDGE_FILES_CALL_MAX_BYTES", MAX_CALL_BYTES),
        ("MCP_MAX_REQUEST_BODY_BYTES", MAX_MESSAGE_BYTES as u64),
    ] {
        assert_eq!(value % MIB, 0, "{name} is not a whole number of MiB here");
        let line = format!("{name} = {} * 1024 * 1024\n", value / MIB);
        assert!(source.contains(&line), "mcp_config.py does not say {line}");
    }
}

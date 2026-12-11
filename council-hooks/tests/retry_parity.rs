//! `Http::post_json_retrying` against the REAL `hook_curl_with_retry` of `common.sh`: on one script
//! of answers both must ask the server the same number of times and end on the same status.

mod support;

use std::io::{Read, Write};
use std::net::TcpListener;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::Arc;
use std::thread;
use std::time::{Duration, Instant};

use council_hooks::budget::Budget;
use council_hooks::config::Config;
use council_hooks::env::Env;
use council_hooks::http::Http;
use support::{stdout, Sandbox};

/// A server answering each request with the next status of `script`, the last one for ever after.
fn scripted(script: &'static [u16]) -> (String, Arc<AtomicUsize>) {
    let listener = TcpListener::bind("127.0.0.1:0").unwrap();
    let url = format!(
        "http://{}/mcp/hooks/file-context?path=a",
        listener.local_addr().unwrap()
    );
    let asked = Arc::new(AtomicUsize::new(0));
    let counter = Arc::clone(&asked);
    thread::spawn(move || {
        for mut stream in listener.incoming().flatten() {
            let n = counter.fetch_add(1, Ordering::SeqCst);
            let status = script[n.min(script.len() - 1)];
            let mut buffer = [0_u8; 4096];
            let _ = stream.read(&mut buffer);
            let reply = format!(
                "HTTP/1.1 {status} X\r\nContent-Length: 2\r\nConnection: close\r\n\r\n{{}}"
            );
            let _ = stream.write_all(reply.as_bytes());
        }
    });
    (url, asked)
}

struct Case {
    script: &'static [u16],
    retries: &'static str,
    timeout: &'static str,
    budget_s: Option<u64>,
}

fn settings(case: &Case) -> [(&'static str, &'static str); 4] {
    [
        ("AI_COUNCIL_RETRIES", case.retries),
        ("AI_COUNCIL_RETRY_DELAY", "1"),
        ("AI_COUNCIL_TIMEOUT", case.timeout),
        ("HOOK_BUDGET_RESERVE_MS", "0"),
    ]
}

/// (requests the server saw, the final status) when bash asks.
fn by_bash(case: &Case) -> (usize, String) {
    let (url, asked) = scripted(case.script);
    let mut sandbox = Sandbox::new();
    for (name, value) in settings(case) {
        sandbox.set(name, value);
    }
    let budget = case
        .budget_s
        .map_or_else(String::new, |s| format!("hook_budget {s}; "));
    let out = sandbox.path().join("answer");
    let script = format!("{budget}hook_curl_with_retry \"$1\" \"$2\" -X POST --data-binary x; echo \"$HOOK_HTTP_CODE\"");
    let code = stdout(&sandbox.bash(&script, &[&url, &out.display().to_string()]));
    (asked.load(Ordering::SeqCst), code.trim().to_owned())
}

/// (requests the server saw, the final status) when the program's patient client asks — the one
/// that retries as curl does (`council_away.rs` holds the client the agent waits for).
fn by_program(case: &Case) -> (usize, String) {
    let (url, asked) = scripted(case.script);
    let root = private_state_root();
    let mut pairs = settings(case).to_vec();
    pairs.push(("AI_COUNCIL_STATE_ROOT", root.to_str().unwrap()));
    let env = Env::from_pairs(pairs);
    let http = Http::new(&Config::load(&env, std::path::Path::new("/nonexistent"))).patient();
    let budget = case.budget_s.map_or_else(Budget::unbounded, |s| {
        Budget::from_start(Instant::now(), Duration::from_secs(s), &env)
    });
    let status = http
        .post_json_retrying(&url, "x", &budget)
        .map_or_else(|_| "000".to_owned(), |answer| answer.status.to_string());
    (asked.load(Ordering::SeqCst), status)
}

/// A state root of this test's own: a client remembers a service away there (`crate::away`).
fn private_state_root() -> std::path::PathBuf {
    let n = ROOTS.fetch_add(1, Ordering::SeqCst);
    std::env::temp_dir().join(format!("retry-parity-{}-{n}", std::process::id()))
}

static ROOTS: AtomicUsize = AtomicUsize::new(0);

const CASES: &[Case] = &[
    Case {
        script: &[503, 503, 200],
        retries: "5",
        timeout: "5",
        budget_s: None,
    },
    Case {
        script: &[404],
        retries: "5",
        timeout: "5",
        budget_s: None,
    },
    Case {
        script: &[400],
        retries: "5",
        timeout: "5",
        budget_s: None,
    },
    Case {
        script: &[500],
        retries: "2",
        timeout: "5",
        budget_s: None,
    },
    Case {
        script: &[429, 502, 504, 408, 200],
        retries: "5",
        timeout: "5",
        budget_s: None,
    },
    Case {
        script: &[503],
        retries: "5",
        timeout: "5",
        budget_s: Some(4),
    },
    Case {
        script: &[503],
        retries: "5",
        timeout: "1",
        budget_s: Some(4),
    },
];

#[test]
fn a_call_is_retried_as_hook_curl_with_retry_retries_it() {
    for (i, case) in CASES.iter().enumerate() {
        let (bash, program) = (by_bash(case), by_program(case));
        assert_eq!(program, bash, "case {i}: {:?}", case.script);
    }
    assert_eq!(
        by_program(&CASES[0]),
        (3, "200".to_owned()),
        "control: two retries, then the answer"
    );
    assert_eq!(
        by_program(&CASES[5]).0,
        1,
        "control: no whole attempt fits after the first"
    );
}

#[test]
fn a_refused_connection_is_not_retried() {
    let port = TcpListener::bind("127.0.0.1:0")
        .unwrap()
        .local_addr()
        .unwrap()
        .port();
    let url = format!("http://127.0.0.1:{port}/x");
    let root = private_state_root();
    let env = Env::from_pairs([
        ("AI_COUNCIL_RETRIES", "5"),
        ("AI_COUNCIL_RETRY_DELAY", "1"),
        ("AI_COUNCIL_STATE_ROOT", root.to_str().unwrap()),
    ]);
    let http = Http::new(&Config::load(&env, std::path::Path::new("/nonexistent")));
    let started = Instant::now();
    assert!(http
        .post_json_retrying(&url, "x", &Budget::unbounded())
        .is_err());
    assert!(
        started.elapsed() < Duration::from_millis(900),
        "it waited to retry: {:?}",
        started.elapsed()
    );
}

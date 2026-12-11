//! Every HTTP call ends inside the hook's budget, against a server that never answers — the
//! failure an unbounded call turns into a hook the executor has to kill.

use std::io::{Read, Write};
use std::net::TcpListener;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::Arc;
use std::thread;
use std::time::{Duration, Instant};

use council_hooks::budget::Budget;
use council_hooks::config::Config;
use council_hooks::env::Env;
use council_hooks::http::{Failure, Http};

/// A server that accepts every connection and then says nothing; it counts what it accepted.
fn silent_server() -> (String, Arc<AtomicUsize>) {
    let listener = TcpListener::bind("127.0.0.1:0").unwrap();
    let url = format!("http://{}/silent", listener.local_addr().unwrap());
    let accepted = Arc::new(AtomicUsize::new(0));
    let counter = Arc::clone(&accepted);
    thread::spawn(move || {
        let mut held = Vec::new();
        for stream in listener.incoming().flatten() {
            counter.fetch_add(1, Ordering::SeqCst);
            held.push(stream);
        }
    });
    (url, accepted)
}

fn answering_server() -> String {
    let listener = TcpListener::bind("127.0.0.1:0").unwrap();
    let url = format!("http://{}/ok", listener.local_addr().unwrap());
    thread::spawn(move || {
        for mut stream in listener.incoming().flatten() {
            let mut buffer = [0_u8; 1024];
            let _ = stream.read(&mut buffer);
            let _ = stream
                .write_all(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok");
        }
    });
    url
}

fn client() -> Http {
    // A state root of its own: a client remembers a silent service away there (`crate::away`).
    let root = std::env::temp_dir().join(format!("http-budget-{}", std::process::id()));
    let env = Env::from_pairs([
        ("AI_COUNCIL_TIMEOUT", "30"),
        ("AI_COUNCIL_STATE_ROOT", root.to_str().unwrap()),
    ]);
    Http::new(&Config::load(&env, std::path::Path::new("/nonexistent")))
}

fn budget(allowance: Duration) -> Budget {
    Budget::from_start(
        Instant::now(),
        allowance,
        &Env::from_pairs([("HOOK_BUDGET_RESERVE_MS", "0")]),
    )
}

#[test]
fn a_silent_server_costs_the_budget_and_no_more() {
    let (url, _) = silent_server();
    let started = Instant::now();
    let result = client().get(&url, &budget(Duration::from_secs(2)));
    let spent = started.elapsed();
    assert!(
        matches!(result, Err(Failure::Transport(_))),
        "got {result:?}"
    );
    assert!(
        spent >= Duration::from_millis(1500),
        "it gave up early: {spent:?}"
    );
    assert!(
        spent < Duration::from_secs(4),
        "the 30 s timeout won over a 2 s budget: {spent:?}"
    );
}

#[test]
fn a_spent_budget_sends_nothing() {
    let (url, accepted) = silent_server();
    let spent = Budget::from_start(
        Instant::now() - Duration::from_secs(10),
        Duration::from_secs(1),
        &Env::default(),
    );
    assert_eq!(client().get(&url, &spent), Err(Failure::NoTimeLeft));
    thread::sleep(Duration::from_millis(200));
    assert_eq!(accepted.load(Ordering::SeqCst), 0);
}

#[test]
fn control_a_server_that_answers_is_heard() {
    let answer = client()
        .get(&answering_server(), &budget(Duration::from_secs(5)))
        .unwrap();
    assert_eq!((answer.status, answer.body.as_str()), (200, "ok"));
}

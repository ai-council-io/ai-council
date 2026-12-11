//! A Council service found away is remembered on the machine (HK-7.44): a hook the agent waits for
//! does not ask it again while the memory is fresh, and does not retry what says it is away; a
//! patient client — a detached sender, the installer — asks anyway and retries, and any answer of
//! the service forgets the memory.

use std::io::{Read, Write};
use std::net::TcpListener;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::Arc;
use std::thread;
use std::time::{Duration, Instant};

use council_hooks::away::Away;
use council_hooks::budget::Budget;
use council_hooks::config::Config;
use council_hooks::env::Env;
use council_hooks::http::{Failure, Http};

/// A server that accepts every connection and then says nothing; it counts what it accepted.
fn silent_server() -> (String, Arc<AtomicUsize>) {
    let listener = TcpListener::bind("127.0.0.1:0").unwrap();
    let url = format!(
        "http://{}/mcp/hooks/project",
        listener.local_addr().unwrap()
    );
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

/// A server answering every request with `status`; it counts the requests.
fn answering(status: u16) -> (String, Arc<AtomicUsize>) {
    let listener = TcpListener::bind("127.0.0.1:0").unwrap();
    let url = format!("http://{}/mcp/hooks/x", listener.local_addr().unwrap());
    let asked = Arc::new(AtomicUsize::new(0));
    let counter = Arc::clone(&asked);
    thread::spawn(move || {
        for mut stream in listener.incoming().flatten() {
            counter.fetch_add(1, Ordering::SeqCst);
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

struct Machine {
    root: PathBuf,
    env: Env,
}

impl Machine {
    fn new(name: &str) -> Self {
        let root = std::env::temp_dir().join(format!(
            "council-away-{name}-{}-{:?}",
            std::process::id(),
            thread::current().id()
        ));
        let _ = std::fs::remove_dir_all(&root);
        let env = Env::from_pairs([
            ("AI_COUNCIL_STATE_ROOT", root.to_str().unwrap()),
            ("AI_COUNCIL_TIMEOUT", "1"),
            ("AI_COUNCIL_RETRIES", "3"),
            ("AI_COUNCIL_RETRY_DELAY", "0"),
            ("HOOK_BUDGET_RESERVE_MS", "0"),
        ]);
        Self { root, env }
    }

    fn http(&self) -> Http {
        Http::new(&Config::load(&self.env, Path::new("/nonexistent")))
    }

    fn away(&self, url: &str) -> Away {
        Away::of(&self.root, url)
    }
}

impl Drop for Machine {
    fn drop(&mut self) {
        let _ = std::fs::remove_dir_all(&self.root);
    }
}

#[test]
fn a_silent_council_is_waited_on_once_and_then_not_asked() {
    let machine = Machine::new("silent");
    let (url, accepted) = silent_server();
    let first = machine.http().get(&url, &Budget::unbounded());
    assert!(matches!(first, Err(Failure::Transport(_))), "{first:?}");
    let started = Instant::now();
    let second = machine.http().get(&url, &Budget::unbounded());
    let spent = started.elapsed();
    assert!(matches!(second, Err(Failure::Unreached(_))), "{second:?}");
    assert!(
        spent < Duration::from_millis(200),
        "it waited again: {spent:?}"
    );
    thread::sleep(Duration::from_millis(100));
    assert_eq!(accepted.load(Ordering::SeqCst), 1, "it connected again");
}

#[test]
fn an_away_answer_is_not_retried_by_a_hook_the_agent_waits_for() {
    let machine = Machine::new("503");
    let (url, asked) = answering(503);
    let sent = machine
        .http()
        .post_json_retrying(&url, "{}", &Budget::unbounded());
    assert_eq!(sent.map(|a| a.status), Ok(503));
    assert_eq!(asked.load(Ordering::SeqCst), 1, "a 503 was retried");
    assert!(machine.away(&url).recalled().is_some(), "not remembered");
    let again = machine.http().get(&url, &Budget::unbounded());
    assert!(matches!(again, Err(Failure::Unreached(_))), "{again:?}");
    assert_eq!(
        asked.load(Ordering::SeqCst),
        1,
        "asked while remembered away"
    );
}

#[test]
fn a_patient_client_asks_anyway_and_retries() {
    let machine = Machine::new("patient");
    let (url, asked) = answering(503);
    machine.away(&url).remember("found away by another hook");
    let sent = machine
        .http()
        .patient()
        .post_json_retrying(&url, "{}", &Budget::unbounded());
    assert_eq!(sent.map(|a| a.status), Ok(503));
    assert_eq!(asked.load(Ordering::SeqCst), 4, "three retries, as curl's");
}

#[test]
fn any_answer_of_the_service_forgets_the_memory() {
    let machine = Machine::new("forget");
    let (url, _) = answering(401);
    machine.away(&url).remember("found away earlier");
    let sent = machine.http().patient().get(&url, &Budget::unbounded());
    assert_eq!(sent.map(|a| a.status), Ok(401));
    assert_eq!(machine.away(&url).recalled(), None);
}

#[test]
fn a_council_that_answers_with_its_own_error_is_still_retried() {
    let machine = Machine::new("500");
    let (url, asked) = answering(500);
    let sent = machine
        .http()
        .post_json_retrying(&url, "{}", &Budget::unbounded());
    assert_eq!(sent.map(|a| a.status), Ok(500));
    assert_eq!(asked.load(Ordering::SeqCst), 4, "control: 500 is retried");
    assert_eq!(machine.away(&url).recalled(), None);
}

#[test]
fn another_service_of_the_same_host_is_still_asked() {
    let machine = Machine::new("other");
    let (url, asked) = answering(200);
    let gateway = url.replace("/mcp/hooks/x", "/api/v1/telemetry");
    machine.away(&gateway).remember("the gateway is down");
    let sent = machine.http().get(&url, &Budget::unbounded());
    assert_eq!(sent.map(|a| a.status), Ok(200));
    assert_eq!(asked.load(Ordering::SeqCst), 1);
}

//! A stand-in Council for the hooks' tests: answers each request by the first route whose prefix its
//! request line starts with (`{}` otherwise, status 200), and writes every request down.

use std::io::{Read, Write};
use std::net::{TcpListener, TcpStream};
use std::sync::{Arc, Mutex};
use std::thread;
use std::time::{Duration, Instant};

/// One request as it arrived: the request line, the Authorization header, the body.
#[derive(Debug, Clone)]
pub struct Asked {
    pub line: String,
    pub auth: String,
    pub body: String,
}

#[derive(Clone, Default)]
pub struct Council {
    asked: Arc<Mutex<Vec<Asked>>>,
}

impl Council {
    /// Serves `routes` — `(request-line prefix, JSON answer)` — and returns the stand-in and its URL.
    pub fn serve(routes: &[(&str, &str)]) -> (Self, String) {
        let routes: Vec<(&str, &[u8])> = routes
            .iter()
            .map(|(prefix, answer)| (*prefix, answer.as_bytes()))
            .collect();
        Self::serve_bytes(&routes)
    }

    /// The same with answers of any bytes — a file Council serves, such as the hooks archive.
    pub fn serve_bytes(routes: &[(&str, &[u8])]) -> (Self, String) {
        let council = Self::default();
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let url = format!("http://{}", listener.local_addr().unwrap());
        let routes: Vec<(String, Vec<u8>)> = routes
            .iter()
            .map(|(prefix, answer)| ((*prefix).to_owned(), answer.to_vec()))
            .collect();
        let asked = Arc::clone(&council.asked);
        thread::spawn(move || {
            for mut stream in listener.incoming().flatten() {
                let request = parse(&read_request(&mut stream));
                let answer: &[u8] = routes
                    .iter()
                    .find(|(prefix, _)| request.line.starts_with(prefix.as_str()))
                    .map_or(b"{}", |(_, answer)| answer.as_slice());
                asked.lock().unwrap().push(request);
                let head = format!(
                    "HTTP/1.1 200 OK\r\nContent-Length: {}\r\nConnection: close\r\n\r\n",
                    answer.len()
                );
                let _ = stream.write_all(head.as_bytes());
                let _ = stream.write_all(answer);
            }
        });
        (council, url)
    }

    pub fn asked(&self) -> Vec<Asked> {
        self.asked.lock().unwrap().clone()
    }

    /// The first request whose line starts with `prefix`, waited for up to ten seconds: a detached
    /// copy sends it after the hook has exited.
    pub fn wait_for(&self, prefix: &str) -> Option<Asked> {
        let deadline = Instant::now() + Duration::from_secs(10);
        while Instant::now() < deadline {
            if let Some(found) = self
                .asked()
                .into_iter()
                .find(|a| a.line.starts_with(prefix))
            {
                return Some(found);
            }
            thread::sleep(Duration::from_millis(50));
        }
        None
    }
}

fn parse(text: &str) -> Asked {
    let line = text.lines().next().unwrap_or("").to_owned();
    let auth = text
        .lines()
        .find_map(|l| {
            let lower = l.to_lowercase();
            lower
                .starts_with("authorization: ")
                .then(|| l["authorization: ".len()..].to_owned())
        })
        .unwrap_or_default();
    let body = text
        .split_once("\r\n\r\n")
        .map_or("", |(_, b)| b)
        .to_owned();
    Asked { line, auth, body }
}

/// The whole request: the head, then as much body as its Content-Length says.
fn read_request(stream: &mut TcpStream) -> String {
    let mut bytes = Vec::new();
    let mut buffer = [0_u8; 65536];
    stream
        .set_read_timeout(Some(Duration::from_secs(2)))
        .unwrap();
    while let Ok(read) = stream.read(&mut buffer) {
        bytes.extend_from_slice(&buffer[..read]);
        if read == 0 || whole(&bytes) {
            break;
        }
    }
    String::from_utf8_lossy(&bytes).into_owned()
}

fn whole(bytes: &[u8]) -> bool {
    let text = String::from_utf8_lossy(bytes);
    let Some((head, body)) = text.split_once("\r\n\r\n") else {
        return false;
    };
    let length = head.lines().find_map(|line| {
        let lower = line.to_lowercase();
        lower.strip_prefix("content-length: ").map(str::to_owned)
    });
    body.len() >= length.and_then(|n| n.trim().parse().ok()).unwrap_or(0)
}

/// The text of `file` once it has any, waited for up to ten seconds: a detached copy writes it.
pub fn wait_for_text(file: &std::path::Path) -> String {
    let deadline = Instant::now() + Duration::from_secs(10);
    while Instant::now() < deadline {
        if let Ok(text) = std::fs::read_to_string(file) {
            if !text.is_empty() {
                return text;
            }
        }
        thread::sleep(Duration::from_millis(50));
    }
    String::new()
}

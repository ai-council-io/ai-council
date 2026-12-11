//! A stand-in for mcp-server's file-context renderer: it answers a `fill` character repeated as many
//! times as the request's `budget_chars` asks (or a `fixed` count whatever it asks) and records every
//! budget it was asked for — what a test of a channel needs to see the program ask, measure and ask
//! again.

use std::io::{Read, Write};
use std::net::TcpListener;
use std::sync::{Arc, Mutex};
use std::thread;

use serde_json::{json, Value};

pub type Budgets = Arc<Mutex<Vec<u64>>>;

pub fn serve(fill: char, fixed: Option<usize>) -> (String, Budgets) {
    let listener = TcpListener::bind("127.0.0.1:0").unwrap();
    let url = format!("http://{}", listener.local_addr().unwrap());
    let budgets: Budgets = Arc::default();
    let seen = Arc::clone(&budgets);
    thread::spawn(move || {
        for mut stream in listener.incoming().flatten() {
            let body = request_body(&mut stream);
            let asked = body["budget_chars"].as_u64().unwrap_or(0);
            seen.lock().unwrap().push(asked);
            let count = fixed.unwrap_or(usize::try_from(asked).unwrap());
            let text: String = std::iter::repeat_n(fill, count).collect();
            let answer = json!({"text": text, "convention_keys": [], "knowledge_shown": [],
                                "receipt": "", "report": null})
            .to_string();
            let reply = format!(
                "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{answer}",
                answer.len()
            );
            let _ = stream.write_all(reply.as_bytes());
        }
    });
    (url, budgets)
}

fn request_body(stream: &mut std::net::TcpStream) -> Value {
    let mut got = Vec::new();
    let mut buffer = [0_u8; 65536];
    while let Ok(n) = stream.read(&mut buffer) {
        if n == 0 {
            break;
        }
        got.extend_from_slice(&buffer[..n]);
        let text = String::from_utf8_lossy(&got).into_owned();
        if let Some(head_end) = text.find("\r\n\r\n") {
            let length = text[..head_end]
                .lines()
                .find_map(|l| {
                    l.to_ascii_lowercase()
                        .strip_prefix("content-length: ")
                        .map(str::to_owned)
                })
                .and_then(|n| n.trim().parse::<usize>().ok())
                .unwrap_or(0);
            if got.len() >= head_end + 4 + length {
                return serde_json::from_slice(&got[head_end + 4..]).unwrap_or(Value::Null);
            }
        }
    }
    Value::Null
}

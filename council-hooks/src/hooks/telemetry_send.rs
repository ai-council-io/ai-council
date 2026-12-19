//! The detached copy of `agent-telemetry` (`--send <bodies>`): each body POSTed in turn, a request
//! that never left or that Council could not take then retried, what Council said kept in the
//! side log. Split out of `agent_telemetry.rs` to keep that module under the file size limit.

use std::env;
use std::fs;

use crate::budget::Budget;
use crate::config::{self, Config};
use crate::env::Env;
use crate::http::{Failure, Http};

const SIDE_LOG: &str = "telemetry";

/// Each body in `args[0]` POSTed in turn; what Council said goes into the side log.
pub fn send(env: &Env, args: &[String]) -> i32 {
    let [file] = args else {
        return 2;
    };
    let program = env::current_exe().unwrap_or_default();
    let config = Config::load(env, &config::file_beside(&program));
    let http = Http::new(&config).patient();
    let url = format!("{}/api/v1/telemetry/hook-events", config.api_url);
    let text = fs::read_to_string(file).unwrap_or_default();
    for body in text.lines().filter(|line| !line.is_empty()) {
        let said = post(&http, &config, &url, body);
        crate::side_log::append(env, SIDE_LOG, &said);
    }
    let _ = fs::remove_file(file);
    0
}

/// One body, retried while Council could not take it then; what it last said.
fn post(http: &Http, config: &Config, url: &str, body: &str) -> String {
    let mut attempt = 0;
    loop {
        let answer = http.post_json(url, body, &Budget::unbounded());
        let again = match &answer {
            Ok(a) => matches!(a.status, 429 | 502 | 503 | 504),
            Err(Failure::Unreached(_)) => true,
            Err(Failure::NoTimeLeft | Failure::Transport(_)) => false,
        };
        if !again || attempt >= config.retries {
            return said(&answer);
        }
        attempt += 1;
        std::thread::sleep(config.retry_delay);
    }
}

fn said(answer: &Result<crate::http::Answer, Failure>) -> String {
    match answer {
        Ok(a) if (200..300).contains(&a.status) => a.body.replace(['\n', '\r'], " "),
        Ok(a) => format!("error: {} {}", a.status, a.body.replace(['\n', '\r'], " ")),
        Err(failure) => format!("error: {failure:?}"),
    }
}

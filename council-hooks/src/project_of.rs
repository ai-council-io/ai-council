//! `council-hooks project-of [DIR]`: the Council project the hooks find for `DIR` (else the current
//! directory), found exactly as a hook finds it (`project::find`), and the gateway's answer to the
//! hooks' own key for that project — one line, `<project id or -> <HTTP status or 000>`. For a stand
//! that must know, before it writes anything, where the hooks of a home will file what they see
//! (`ai_council_eval.dev_bench.replay_host.hooks_reach`).
//!
//! What it does not do: tell why no project was found (that reason is in the hook log, under
//! `project-of`), or ask the gateway when none was — the line is then `- 000`. A key the hooks do
//! not have is not supplied: the gateway is asked without one and answers as it answers them.

use std::path::PathBuf;
use std::time::Instant;

use crate::budget::Budget;
use crate::config::{self, Config};
use crate::env::Env;
use crate::http::Http;
use crate::log::HookLog;
use crate::project;

pub fn run(env: &Env, args: &[String]) -> i32 {
    let dir = match args {
        [] => std::env::current_dir().unwrap_or_default(),
        [dir] => PathBuf::from(dir),
        _ => {
            eprintln!("usage: council-hooks project-of [DIR]");
            return 1;
        }
    };
    let program = std::env::current_exe().unwrap_or_default();
    let config = Config::load(env, &config::file_beside(&program));
    let log = HookLog::start("project-of", env);
    let Some(found) = project::find(env, &config, &log, &dir, config.timeout) else {
        println!("- 000");
        return 0;
    };
    let url = format!(
        "{}/api/v1/projects/{}",
        config.api_url.trim_end_matches('/'),
        found.id
    );
    let budget = Budget::from_start(Instant::now(), config.timeout, env);
    let status = Http::new(&config)
        .patient()
        .get(&url, &budget)
        .map_or_else(|_| "000".to_owned(), |answer| answer.status.to_string());
    println!("{} {status}", found.id);
    0
}

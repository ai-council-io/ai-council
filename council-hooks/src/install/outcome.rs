//! What a target did with one level of the agent registry, for the installer's report, which names
//! a level installed only on this word: a line `<agent>\t<level>\tok|partly|refused\t<what>` in the
//! file `AC_LEVEL_OUTCOMES` names, which the installer reads back.
//! `partly` is a level written that does not do all it is there for; its `what` is the sentence the
//! person reads — what does not work, why, and what to do.
//! Without the variable (a step run by hand) nothing is recorded.

use std::fs::OpenOptions;
use std::io::Write;

use crate::env::Env;

pub fn record(env: &Env, agent: &str, level: &str, ok: bool, what: &str) {
    write(env, agent, level, if ok { "ok" } else { "refused" }, what);
}

/// The level is in place and works only in part: `what` says which part, why, and what to do.
pub fn record_partly(env: &Env, agent: &str, level: &str, what: &str) {
    write(env, agent, level, "partly", what);
}

fn write(env: &Env, agent: &str, level: &str, verdict: &str, what: &str) {
    let Some(path) = env.get("AC_LEVEL_OUTCOMES") else {
        return;
    };
    let what = what.replace(['\t', '\n'], " ");
    match OpenOptions::new().create(true).append(true).open(path) {
        Ok(mut file) => {
            let _ = writeln!(file, "{agent}\t{level}\t{verdict}\t{what}");
        }
        Err(error) => eprintln!(
            "[warn] could not record what was done with {agent} {level} in {path}: {error}"
        ),
    }
}

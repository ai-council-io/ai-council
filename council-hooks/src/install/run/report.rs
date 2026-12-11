//! "Agents on this machine": each agent found, what was seen of it, and what Council put into it —
//! a level is named installed only on its target's own word (`install/outcome.rs`), never on the
//! registry's promise (defect 7c651673). Beside it, what was not installed and why, and the hooks the
//! agent cannot run (HK invariant 11).

use std::fs;
use std::path::Path;

use super::targets::{self, Step};
use super::Run;
use crate::agents_here::Found;
use crate::env::Env;
use crate::functions::{self, State};

/// What a target said of one level in this run.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Verdict {
    Ok,
    /// Written, and does not do all it is there for: the person's sentence of what, why, what to do.
    Partly(String),
    Refused(String),
    /// It said nothing: it stopped before that piece, or it does not report.
    Unconfirmed,
}

impl Verdict {
    pub fn why(&self) -> &str {
        match self {
            Self::Ok => "",
            Self::Partly(why) | Self::Refused(why) => why,
            Self::Unconfirmed => "the installer has no word from its target that it was written",
        }
    }
}

/// The lines the targets wrote, `<agent>\t<level>\tok|partly|refused\t<what>`.
pub struct Verdicts(Vec<[String; 4]>);

impl Verdicts {
    pub fn read(file: &Path) -> Self {
        let text = fs::read_to_string(file).unwrap_or_default();
        let rows = text
            .lines()
            .filter_map(|line| {
                let mut parts = line.splitn(4, '\t').map(str::to_owned);
                Some([
                    parts.next()?,
                    parts.next()?,
                    parts.next()?,
                    parts.next().unwrap_or_default(),
                ])
            })
            .collect();
        Self(rows)
    }

    /// Any piece refused makes the level refused; else any piece partly makes it partly; else one
    /// `ok` makes it installed.
    pub fn of(&self, agent: &str, level: &str) -> Verdict {
        let mine = self
            .0
            .iter()
            .filter(|row| row[0] == agent && row[1] == level);
        let mut said = Verdict::Unconfirmed;
        for row in mine {
            match row[2].as_str() {
                "refused" => return Verdict::Refused(row[3].clone()),
                "partly" => said = Verdict::Partly(row[3].clone()),
                "ok" if said == Verdict::Unconfirmed => said = Verdict::Ok,
                _ => {}
            }
        }
        said
    }

    /// The agent's levels its target confirmed — a level that works partly is written, so it is
    /// among them — and the others with why.
    pub fn sort(&self, agent: &Found) -> (Vec<String>, Vec<(String, String)>) {
        let mut confirmed = Vec::new();
        let mut unwritten = Vec::new();
        for level in &agent.levels {
            match self.of(&agent.id, level) {
                Verdict::Ok | Verdict::Partly(_) => confirmed.push(level.clone()),
                other => unwritten.push((level.clone(), other.why().to_owned())),
            }
        }
        (confirmed, unwritten)
    }

    /// The agent's levels written that work only partly, with the person's sentence for each.
    pub fn partly(&self, agent: &Found) -> Vec<(String, String)> {
        let of = |level: &String| match self.of(&agent.id, level) {
            Verdict::Partly(why) => Some((level.clone(), why)),
            _ => None,
        };
        agent.levels.iter().filter_map(of).collect()
    }
}

/// The words for why a level is not installed (`agents_here::Found::missing`).
pub fn missing_why(why: &str) -> &'static str {
    match why {
        "withheld" => "Council leaves it out",
        "absent" => "the agent has none",
        "unknown" => "not established for this agent",
        _ => "not installed yet",
    }
}

pub fn print(env: &Env, run: &Run, found: Option<&[Found]>, verdicts: &Verdicts) {
    println!();
    let Some(found) = found else {
        println!("Agents on this machine: not listed — the hook program could not read its registry (see the warning above).");
        return;
    };
    println!("Agents on this machine (found by the hook program from its registry of agents):");
    if found.is_empty() {
        println!("  (none of the agents in the registry)");
    }
    for agent in found {
        if agent.levels.is_empty() {
            println!(
                "  - {} ({}): Council does not install into it yet",
                agent.name, agent.seen
            );
        } else {
            print_installed(env, run, agent, verdicts);
        }
    }
}

fn print_installed(env: &Env, run: &Run, agent: &Found, verdicts: &Verdicts) {
    let (confirmed, unwritten) = verdicts.sort(agent);
    let said = if confirmed.is_empty() {
        "nothing".to_owned()
    } else {
        confirmed.join(", ")
    };
    println!(
        "  - {} ({}): Council installed {said}",
        agent.name, agent.seen
    );
    targets::target(env, run, &agent.id, &agent.name, &Step::Describe);
    if !agent.missing.is_empty() {
        let parts: Vec<String> = agent
            .missing
            .iter()
            .map(|(level, why)| format!("{level} ({})", missing_why(why)))
            .collect();
        println!("      not installed: {}", parts.join("; "));
    }
    print_functions(agent);
    for (level, why) in verdicts.partly(agent) {
        println!("      works partly: {level} — {why}");
    }
    for (level, why) in unwritten {
        println!("      not installed: {level} — {why}");
    }
}

/// How much of Council works in the agent, in the person's words: a measure, then the functions that
/// do not fully work, by why (HK invariant 11). The hooks behind them are Council's screens' details.
fn print_functions(agent: &Found) {
    if !agent.levels.iter().any(|level| level == "hooks") {
        return;
    }
    let standing = functions::of_agent(agent);
    let works = standing
        .iter()
        .filter(|it| it.state == State::Works)
        .count();
    println!(
        "      Council's functions here: {works} of {} work",
        standing.len()
    );
    for (state, label) in groups(&agent.name) {
        let names: Vec<&str> = standing
            .iter()
            .filter(|it| it.state == state)
            .map(|it| it.function.name())
            .collect();
        if !names.is_empty() {
            println!("      {label}: {}", names.join(", "));
        }
    }
    for (hook, _, why) in agent.lacks.iter().filter(|(hook, ..)| hook == "hooks") {
        println!("      {hook}: not checked in a live {} — {why}", agent.name);
    }
}

/// The states of a function that does not fully work, in reading order, with the person's words.
fn groups(name: &str) -> [(State, String); 4] {
    [
        (State::Partly, "work partly".to_owned()),
        (
            State::Absent,
            format!("not in {name} — it has no way for them"),
        ),
        (
            State::NotYet,
            format!("not yet in {name} — Council has not established them there"),
        ),
        (
            State::Unchecked,
            "never seen running in a live session".to_owned(),
        ),
    ]
}

#[cfg(test)]
mod tests {
    use super::{Verdict, Verdicts};

    fn row(verdict: &str, what: &str) -> [String; 4] {
        ["claude-code", "mcp", verdict, what].map(str::to_owned)
    }

    #[test]
    fn a_piece_that_works_partly_is_not_hidden_by_one_that_works() {
        let partly = Verdict::Partly("why".to_owned());
        for rows in [
            vec![row("ok", "x"), row("partly", "why")],
            vec![row("partly", "why"), row("ok", "x")],
        ] {
            assert_eq!(Verdicts(rows).of("claude-code", "mcp"), partly);
        }
        let refused = vec![row("partly", "why"), row("refused", "no")];
        assert_eq!(
            Verdicts(refused).of("claude-code", "mcp"),
            Verdict::Refused("no".to_owned())
        );
    }
}

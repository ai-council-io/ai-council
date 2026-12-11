//! `council-hooks install (--link <scripts dir> | --archive <hooks archive> --from <Council URL>)
//! --program <platform>` — the whole install, and `council-hooks install --uninstall [--link
//! <scripts dir>]` — Council taken out of every agent and of the hooks root (HK-D16). The loader
//! (`scripts/install-hooks.sh`, `install-hooks.ps1`, the self-update) gets this machine's build
//! ready and runs it.
//!
//! **What it does not do: get the program.** It never builds one and never downloads one — it puts
//! in place the build the loader prepared, and `--program` is the loader saying which that is. A
//! run of its own is therefore refused (`not_from_the_loader`), before the key is asked and before
//! anything is written: it would have installed the program already on the disk and reported that
//! older program's numbers as this machine's, which is exactly what the person runs the install to
//! find out (HK-7.50, measured 2026-12-11).
//!
//! The order is the one the bash installer had, and it matters:
//! 1. the key is asked of the Council before anything is written (`token.rs`);
//! 2. the agents are looked for while nothing of Council is on disk, and a machine with no agent
//!    Council installs into is refused (`found.rs`);
//! 3. the program puts itself in place, and only once it answers there (`place.rs`);
//! 4. Council's tree (`install tree`), then the agents found since the last install had left (so a
//!    place two agents share is put back by the one still here), then every found agent's target;
//! 5. what each target did, to the person (`report.rs`), into the notice (`since.rs`) and to Council
//!    (`record.rs`), and the notes about agents that run Claude Code's hooks (`notes.rs`).
//!
//! What it does not do: download the archive or choose the build — the loader does, because it has
//! to run a build before there is a program. On Windows the uninstall cannot remove the running
//! program's own file; it says so (HK-4.1, step 3).

mod found;
mod notes;
mod place;
mod record;
mod report;
mod since;
mod targets;
mod token;
mod uninstall;

use std::fs;
use std::path::{Path, PathBuf};

use super::usage_error;
use crate::agents_here;
use crate::env::Env;
use crate::places::Places;

/// Where the hook package comes from: a developer's checkout, or the archive a Council served.
pub enum Source {
    Link(PathBuf),
    Download { archive: PathBuf, base: String },
}

pub struct Run {
    pub source: Source,
    /// The platform of the build the loader chose, recorded in the state file.
    pub program: String,
}

impl Run {
    /// The MCP endpoint every target registers. The hooks' own default (`config.json` `mcp_url`)
    /// is the co-located one, which a remote machine cannot reach.
    pub fn mcp_url(&self, env: &Env) -> String {
        if let Some(url) = env.get("AI_COUNCIL_MCP_URL") {
            return url.to_owned();
        }
        match &self.source {
            Source::Link(_) => "http://localhost:8090/mcp".to_owned(),
            Source::Download { base, .. } => format!("{base}/mcp"),
        }
    }

    /// `--link <scripts dir>` for the Claude Code steps of an install from a checkout.
    pub fn link_args(&self) -> Vec<String> {
        match &self.source {
            Source::Link(scripts) => vec!["--link".to_owned(), scripts.display().to_string()],
            Source::Download { .. } => Vec::new(),
        }
    }

    fn tree_args(&self) -> Vec<String> {
        let mut args = Vec::new();
        match &self.source {
            Source::Link(scripts) => {
                args.extend(["--link".to_owned(), scripts.display().to_string()])
            }
            Source::Download { archive, base } => args.extend([
                "--archive".to_owned(),
                archive.display().to_string(),
                "--from".to_owned(),
                base.clone(),
            ]),
        }
        args.extend(["--program".to_owned(), self.program.clone()]);
        args
    }
}

/// `args` starts with an option: the whole install or the uninstall.
pub fn run(env: &Env, args: &[String]) -> i32 {
    if args.first().map(String::as_str) == Some("--uninstall") {
        return match parse(&args[1..], true) {
            Ok(run) => uninstall::run(env, &run),
            Err(why) => usage_error(&why),
        };
    }
    match parse(args, false) {
        Ok(run) if run.program.is_empty() => not_from_the_loader(),
        Ok(run) => install(env, &run),
        Err(why) => usage_error(&why),
    }
}

/// `--program` is the loader saying which build it prepared; a run without one is somebody's own,
/// and this step cannot stand in for the loader (see the module's first paragraph). Said before the
/// key is asked and before anything is written, and both roads are named: the person wanted the
/// install, not an explanation of why a command they found does not do it.
fn not_from_the_loader() -> i32 {
    eprintln!(
        "ERROR: nothing was installed: this command was not started by the installer, and it is"
    );
    eprintln!(
        "       the installer's step, not a way to install on its own — it puts in place the build"
    );
    eprintln!("       of the hook program the installer prepared, and of nothing else.");
    eprintln!("       From a checkout:   sh scripts/install-hooks.sh");
    eprintln!("       From a Council:    the install command on Profile → API Keys");
    eprintln!(
        "       Taking Council out needs nothing prepared: council-hooks install --uninstall"
    );
    2
}

fn parse(args: &[String], uninstall: bool) -> Result<Run, String> {
    let (mut link, mut archive, mut base, mut program) = (None, None, None, String::new());
    let mut rest = args.iter();
    while let Some(flag) = rest.next() {
        let value = rest.next().ok_or_else(|| format!("{flag} needs a value"))?;
        match flag.as_str() {
            "--link" => link = Some(PathBuf::from(value)),
            "--archive" if !uninstall => archive = Some(PathBuf::from(value)),
            "--from" if !uninstall => base = Some(value.trim_end_matches('/').to_owned()),
            "--program" if !uninstall => program.clone_from(value),
            other => return Err(format!("unknown option {other}")),
        }
    }
    let source = match (link, archive, base) {
        (Some(scripts), None, None) => Source::Link(scripts),
        (None, Some(archive), Some(base)) => Source::Download { archive, base },
        (None, None, None) if uninstall => Source::Download {
            archive: PathBuf::new(),
            base: String::new(),
        },
        _ => return Err("give --link, or --archive with --from".to_owned()),
    };
    Ok(Run { source, program })
}

fn install(env: &Env, run: &Run) -> i32 {
    if !token::check(env, run) {
        return 1;
    }
    let agents = found::agents(env);
    if agents.as_deref().is_some_and(found::refused) {
        return 1;
    }
    let root = Places::resolve(env).hooks_root;
    if !place::program(&root, &run.program) {
        return 1;
    }
    // The program this install puts in place logs into the hooks root (HK-D17); the logs an older
    // one left in the shared temp directory — the one the state root lies in — are closed to other
    // users, which nothing else would do.
    #[cfg(unix)]
    if let Some(shared) = Places::resolve(env).state_root.parent() {
        crate::log::close_logs_left_in(shared);
    }
    match super::tree::run(env, &run.tree_args()) {
        0 => into_agents(env, run, &root, agents.as_deref()),
        failed => failed,
    }
}

/// With the program and the tree in place: the agents, and what was done said and recorded.
fn into_agents(env: &Env, run: &Run, root: &Path, agents: Option<&[agents_here::Found]>) -> i32 {
    let Some(outcomes) = outcomes_file(root) else {
        return 1;
    };
    let env = env.with("AC_LEVEL_OUTCOMES", &outcomes.display().to_string());
    let previous = since::Previous::read(root, agents);
    let gone = previous
        .as_ref()
        .map(|previous| previous.take_out_gone(&env, run))
        .unwrap_or_default();
    targets::install_found(&env, run, agents);
    let verdicts = report::Verdicts::read(&outcomes);
    warn_of_the_local_network(&env, run);
    report::print(&env, run, agents, &verdicts);
    since::say(root, previous.as_ref(), &gone, agents, &verdicts);
    record::write(&env, root, agents, &verdicts);
    notes::other_agents(&env, agents);
    notes::closing(run);
    0
}

/// On a Mac with Council on the local network, macOS asks the person about council-hooks the first
/// time an agent starts it — a window they do not expect and refused once (defect 9b29b655). Said
/// before the agents, on a line of its own, so it is read before the window comes.
fn warn_of_the_local_network(env: &Env, run: &Run) {
    let url = run.mcp_url(env);
    if let Some(warning) = crate::local_network::warning(&url, std::env::consts::OS) {
        println!();
        println!("{}", super::attention::line(env, &warning));
    }
}

/// The file each target says what it did with each level in (`install/outcome.rs`), emptied for
/// this run: the report names a level installed only on that word.
fn outcomes_file(root: &Path) -> Option<PathBuf> {
    let file = root.join(".ai-council-level-outcomes.tsv");
    match fs::write(&file, "") {
        Ok(()) => Some(file),
        Err(error) => {
            eprintln!("ERROR: could not write {}: {error}", file.display());
            None
        }
    }
}

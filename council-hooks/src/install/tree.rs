//! `install tree`: Council's own tree in the hooks root (`AI_COUNCIL_HOOKS_ROOT`, `~/.claude/hooks`),
//! whichever agents it then goes into.
//!
//! - **Link mode** (`--link <scripts dir>`, a developer's checkout): the hook package is a link into
//!   the checkout, and the state file says `mode: link`, so self-update leaves it alone.
//! - **Download mode** (`--archive <file> --from <Council URL>`): the package is replaced by the
//!   archive's, after the files a person edited are copied aside (`manifest.rs`); their `config.json`
//!   changes are carried over (`config_merge.rs`); the state file records the archive's digest — the
//!   version self-update compares — and the manifest the next update judges edits by.
//!
//! Both keep the key the hook program reads where its agent hands it no environment (Codex and the
//! others: a command, no variables) beside the packages, owner-only, never inside them: in link mode
//! a package is a directory of the git checkout.
//!
//! The state file's readers: `council-hooks self-update`, `report-machine`, `install-status`,
//! `scripts/claude_wiring.py`, and the next install and `install --uninstall`, which read `unpacked`
//! (what the archive put beside the packages). No field of the others is renamed (HK invariant 4).

use std::fs;
use std::path::{Path, PathBuf};

use serde_json::json;

use super::built::Built;
use super::files::{
    link_dir, make_scripts_executable, pretty, remove_any, write_private, write_replacing,
};
use super::{archive, config_merge, manifest, usage_error};
use crate::env::Env;
use crate::places::Places;

pub const PACKAGE: &str = "ai-council-conventions";
pub const STATE: &str = ".ai-council-hooks-state.json";
pub const NOTICE: &str = ".ai-council-update-notice";
const PACKAGED_CONFIG: &str = ".ai-council-hooks-config.packaged.json";
const API_KEY: &str = ".ai-council-api-key";
/// Packages an earlier install left that no longer ship: the telemetry package (its hook is the
/// program's `agent-telemetry` since HK-3.1) and the builds the archive carries.
const RETIRED: [&str; 2] = ["ai-council-telemetry", "ai-council-builds"];

enum Source {
    Link(PathBuf),
    Download { archive: PathBuf, base: String },
}

struct Request {
    source: Source,
    program: String,
    /// The build this request is running on, worked out once, before anything is written.
    built: Built,
}

fn parse(args: &[String]) -> Result<Request, String> {
    let (mut link, mut archive, mut base, mut program) = (None, None, None, String::new());
    let mut rest = args.iter();
    while let Some(flag) = rest.next() {
        let value = rest.next().ok_or_else(|| format!("{flag} needs a value"))?;
        match flag.as_str() {
            "--link" => link = Some(PathBuf::from(value)),
            "--archive" => archive = Some(PathBuf::from(value)),
            "--from" => base = Some(value.trim_end_matches('/').to_owned()),
            "--program" => program.clone_from(value),
            other => return Err(format!("unknown option {other}")),
        }
    }
    let source = match (link, archive, base) {
        (Some(scripts), None, None) => Source::Link(scripts),
        (None, Some(archive), Some(base)) => Source::Download { archive, base },
        _ => return Err("give --link, or --archive with --from".to_owned()),
    };
    Ok(Request {
        source,
        program,
        built: Built {
            at: String::new(),
            working_copy: String::new(),
            stale: false,
        },
    })
}

pub fn run(env: &Env, args: &[String]) -> i32 {
    let mut request = match parse(args) {
        Ok(request) => request,
        Err(why) => return usage_error(&why),
    };
    request.built = super::built::of(checkout_of(&request.source).as_deref());
    let root = Places::resolve(env).hooks_root;
    match perform(env, &request, &root) {
        Ok(()) => {
            say_what_was_built(&request.built, &request.source);
            0
        }
        Err(why) => {
            eprintln!("ERROR: {why}");
            1
        }
    }
}

/// Everything this step writes: the key, then the package, by the road the request names.
fn perform(env: &Env, request: &Request, root: &Path) -> Result<(), String> {
    fs::create_dir_all(root)
        .map_err(|error| format!("could not create {}: {error}", root.display()))?;
    keep_api_key(env, root);
    match &request.source {
        Source::Link(scripts) => link(root, scripts, request),
        Source::Download { archive, base } => download(
            env,
            &Archive {
                root,
                tarball: archive,
                base,
                request,
            },
        ),
    }
}

/// The working copy the hooks are linked to, when they are: the checkout is the parent of its
/// `scripts` directory. An install from an archive has none.
fn checkout_of(source: &Source) -> Option<PathBuf> {
    match source {
        Source::Link(scripts) => scripts.parent().map(Path::to_path_buf),
        Source::Download { .. } => None,
    }
}

/// The road, in one word, and what follows from it for updates (HK-7.50): the person comparing two
/// machines has to be able to read which one they are on, and a run of the installer is the only
/// place that says it in the same breath as the install itself.
fn say_what_was_built(built: &super::built::Built, source: &Source) {
    let road = match source {
        Source::Link(_) => {
            "this checkout (link): the hooks are linked to it, and Council does not update itself"
        }
        Source::Download { .. } => {
            "the archive Council served (download): Council updates itself at the next session start"
        }
    };
    println!("[ok] Installed from {road}");
    if !built.at.is_empty() {
        let from = match built.working_copy.is_empty() {
            true => String::new(),
            false => format!(", from the checkout at {}", built.working_copy),
        };
        println!(
            "[ok] Hook program built {}Z{from}",
            built.at.trim_end_matches('Z')
        );
    }
    if built.stale {
        println!(
            "[warn] That build is older than this checkout — run the installer again, or its numbers \
             are the older program's."
        );
    }
}

/// A run without a key keeps the one the last run wrote.
fn keep_api_key(env: &Env, root: &Path) {
    let Some(key) = env
        .get("AI_COUNCIL_API_TOKEN")
        .filter(|key| !key.is_empty())
    else {
        return;
    };
    let file = root.join(API_KEY);
    match write_private(&file, format!("{key}\n").as_bytes()) {
        Ok(()) => println!("[ok] Council's key for the hook program: {} (owner only)", file.display()),
        Err(_) => eprintln!(
            "[warn] could not write {} — hooks of agents other than Claude Code cannot reach Council",
            file.display()
        ),
    }
}

fn link(root: &Path, scripts: &Path, request: &Request) -> Result<(), String> {
    let source = scripts.join("hooks").join(PACKAGE);
    let package = root.join(PACKAGE);
    if source.is_dir() {
        // A download install leaves a real directory here; a stale link may stand here too.
        remove_any(&package)?;
        link_dir(&source, &package)?;
        make_scripts_executable(&source);
        println!(
            "[ok] Symlinked: {} -> {}",
            package.display(),
            source.display()
        );
    } else {
        println!("[skip] {PACKAGE} — directory not found");
    }
    remove_any(&root.join(RETIRED[0]))?;
    write_replacing(
        &root.join(STATE),
        &pretty(&json!({
            "mode": "link", "program": request.program,
            "built_at": request.built.at, "working_copy": request.built.working_copy,
            "program_stale": request.built.stale,
        })),
    )
}

/// One archive install: the archive, where it came from, and the hooks root it goes into.
struct Archive<'a> {
    root: &'a Path,
    tarball: &'a Path,
    base: &'a str,
    request: &'a Request,
}

fn download(env: &Env, at: &Archive<'_>) -> Result<(), String> {
    archive::check(at.tarball)?;
    let package = at.root.join(PACKAGE);
    let old_config = fs::read(package.join("config.json")).ok();
    manifest::keep_edited(at.root)?;
    for gone in [PACKAGE].iter().chain(RETIRED.iter()) {
        remove_any(&at.root.join(gone))?;
    }
    let unpacked = beside_the_packages(at.root, at.tarball)?;
    archive::unpack(at.tarball, at.root)?;
    remove_any(&at.root.join(RETIRED[1]))?;
    carry_config(at.root, old_config.as_deref())?;
    let version = archive::sha256_hex(at.tarball)?;
    let state = download_state(env, at, &version, &unpacked);
    write_replacing(&at.root.join(STATE), &pretty(&state))?;
    make_scripts_executable(&package);
    println!(
        "[ok] Extracted hooks into {} (version {})",
        at.root.display(),
        &version[..12]
    );
    Ok(())
}

/// What a download install writes down: the archive's digest — the version a self-update compares —
/// the manifest the next update judges edits by, and which build of the program made it (HK-7.50).
fn download_state(
    env: &Env,
    at: &Archive<'_>,
    version: &str,
    unpacked: &[String],
) -> serde_json::Value {
    json!({
        "mode": "download",
        "version": version,
        "download_base": at.base,
        "mcp_url_override": env.get("AI_COUNCIL_MCP_URL").unwrap_or(""),
        "installed_at": manifest::installed_at(),
        "files": manifest::of_package(at.root),
        "unpacked": unpacked,
        "program": at.request.program,
        "built_at": at.request.built.at,
        "working_copy": at.request.built.working_copy,
        "program_stale": at.request.built.stale,
    })
}

/// What the archive puts in the hooks root (its builds are taken out right after), read off the
/// archive itself; what an earlier archive put there and this one no longer carries is taken out.
fn beside_the_packages(root: &Path, tarball: &Path) -> Result<Vec<String>, String> {
    let mut unpacked = archive::top_level(tarball)?;
    unpacked.retain(|name| name != RETIRED[1]);
    for gone in unpacked_by_the_install(root)
        .unwrap_or_default()
        .iter()
        .filter(|name| !unpacked.contains(name))
    {
        remove_any(&root.join(gone))?;
    }
    Ok(unpacked)
}

/// The names the last download install recorded as unpacked into the hooks root (`unpacked` of the
/// state file); None when the state predates the record or there is no download install. A name
/// that is not one plain file name is not taken: the record is read to remove what it names.
pub fn unpacked_by_the_install(root: &Path) -> Option<Vec<String>> {
    let text = fs::read_to_string(root.join(STATE)).ok()?;
    let doc: serde_json::Value = serde_json::from_str(&text).ok()?;
    let names = doc.get("unpacked")?.as_array()?;
    let plain = |name: &&str| {
        let mut parts = Path::new(name).components();
        matches!(parts.next(), Some(std::path::Component::Normal(_))) && parts.next().is_none()
    };
    Some(
        names
            .iter()
            .filter_map(serde_json::Value::as_str)
            .filter(plain)
            .map(str::to_owned)
            .collect(),
    )
}

/// The fresh packaged defaults are kept BEFORE the merge writes into the same file: they are what the
/// next update judges the person's copy against.
fn carry_config(root: &Path, old: Option<&[u8]>) -> Result<(), String> {
    let config = root.join(PACKAGE).join("config.json");
    let fresh = fs::read(&config).map_err(|error| {
        format!(
            "the hooks archive carries no readable {}: {error}",
            config.display()
        )
    })?;
    if let Some(old) = old {
        let snapshot = fs::read(root.join(PACKAGED_CONFIG)).ok();
        config_merge::merge(old, snapshot.as_deref(), &config)?;
        println!("[ok] Preserved user config overrides in config.json");
    }
    write_replacing(&root.join(PACKAGED_CONFIG), &fresh)
}

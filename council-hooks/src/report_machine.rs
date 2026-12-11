//! `report-machine`: tell Council what this computer's hooks install left (HK-7.4, HK-D11). Not a
//! hook: the installer runs it at the end of an install, and `self-update` after each verdict,
//! detached. One PUT to `<Council>/api/v1/profile/machines/<id>` under the person's key, bounded,
//! no retry — the PUT replaces the computer's record, so the next session start mends a lost one.
//! Council shows it in Profile → My computers and in System Health → Machines.
//!
//! Council never learns the computer's name: the computer is a random id kept in the hooks root
//! (`.ai-council-machine-id`). The problems are the sentences `install-status` says to the person,
//! from the same function; the agents are what the installer recorded in
//! `.ai-council-install-report.json`.
//!
//! The key: `AI_COUNCIL_API_TOKEN` from the environment, else from `~/.claude/settings.json`, else
//! the hooks root's key file. The self-update hands over the settings' key, never its own
//! environment's, so a chat's short-lived token never names the computer (defect 46622adb).
//! Exits 0 when Council took the report, 1 otherwise, with one line on stderr either way.

use std::fs;
use std::path::{Path, PathBuf};
use std::time::{Duration, Instant};

use serde_json::{json, Value};

use crate::budget::Budget;
use crate::config::{self, Config};
use crate::env::Env;
use crate::hooks::self_update::STATUS;
use crate::http::{Failure, Http};
use crate::json::field;
use crate::places::Places;

const MACHINE_ID: &str = ".ai-council-machine-id";
const STATE: &str = ".ai-council-hooks-state.json";
const REPORT: &str = ".ai-council-install-report.json";
const CAP: Duration = Duration::from_secs(10);
/// What Council's record keeps of each list and text (the route's own bounds).
const MOST_ITEMS: usize = 64;

pub fn run(env: &Env, _args: &[String]) -> i32 {
    let root = Places::resolve(env).hooks_root;
    let (key, base) = key_and_base(env, &root);
    if key.is_empty() || base.is_empty() {
        let missing = if key.is_empty() {
            "no API key (AI_COUNCIL_API_TOKEN)"
        } else {
            "no Council address (AI_COUNCIL_URL)"
        };
        eprintln!("[warn] Council was not told about this computer: {missing}");
        return 1;
    }
    let Some(id) = machine_id(&root) else {
        eprintln!(
            "[warn] Council was not told about this computer: {} could not be written",
            root.join(MACHINE_ID).display()
        );
        return 1;
    };
    let report = report(env, &root);
    send(env, &base, &key, &id, &report)
}

fn send(env: &Env, base: &str, key: &str, id: &str, report: &Value) -> i32 {
    let mut settings = Config::load(env, Path::new(""));
    settings.token = Some(key.to_owned());
    let budget = Budget::from_start(Instant::now(), CAP, env);
    let url = format!("{base}/api/v1/profile/machines/{id}");
    let http = Http::new(&settings).patient();
    match http.put_json_within(&url, &report.to_string(), &budget, CAP) {
        Ok(answer) if answer.status < 400 => {
            eprintln!("[ok] Council knows this computer ({})", summary(report));
            0
        }
        Ok(answer) => {
            eprintln!(
                "[warn] Council was not told about this computer: it answered HTTP {}",
                answer.status
            );
            1
        }
        Err(failure) => {
            let why = match failure {
                Failure::NoTimeLeft => "no time was left".to_owned(),
                Failure::Unreached(why) | Failure::Transport(why) => why,
            };
            eprintln!(
                "[warn] Council was not told about this computer: {base} did not answer ({why})"
            );
            1
        }
    }
}

fn summary(report: &Value) -> String {
    let platform = report["platform"].as_str().unwrap_or("");
    let problems: Vec<&str> = report["problems"]
        .as_array()
        .map(|items| items.iter().filter_map(Value::as_str).collect())
        .unwrap_or_default();
    if problems.is_empty() {
        format!("{platform}, working")
    } else {
        format!("{platform}, with problems: {}", problems.join("; "))
    }
}

/// The person's key and Council's address: the environment first, then Claude Code's settings,
/// then (the key only) the file the installer keeps beside the packages.
fn key_and_base(env: &Env, root: &Path) -> (String, String) {
    let settings = read_json(&Path::new(env.home().unwrap_or("")).join(".claude/settings.json"));
    let pick = |name: &str| -> String {
        env.get(name)
            .filter(|value| !value.is_empty())
            .map_or_else(|| field(&settings, &format!("env.{name}")), str::to_owned)
    };
    let mut key = pick("AI_COUNCIL_API_TOKEN");
    if key.is_empty() {
        key = fs::read_to_string(root.join(config::API_KEY_FILE))
            .map(|text| text.trim().to_owned())
            .unwrap_or_default();
    }
    let base = pick("AI_COUNCIL_URL").trim_end_matches('/').to_owned();
    (key, base)
}

fn report(env: &Env, root: &Path) -> Value {
    let state = read_json(&root.join(STATE));
    let agents = read_json(&root.join(REPORT))["agents"]
        .as_array()
        .map(|items| items.iter().take(MOST_ITEMS).cloned().collect::<Vec<_>>())
        .unwrap_or_default();
    let problems: Vec<String> = crate::hooks::install_status::problems(env)
        .into_iter()
        .take(MOST_ITEMS)
        .collect();
    json!({
        "platform": platform(),
        "os_name": clipped(&os_name(), 256),
        "program": field(&state, "program"),
        "self_update": first_line(&root.join(STATUS)),
        "problems": problems,
        "agents": agents,
        "council_version": clipped(&field(&state, "version"), MOST_ITEMS),
        // Which build computed every number above, and when (HK-7.50): an install that reports from
        // a program older than its checkout says so here, rather than passing the older program's
        // verdict off as today's. `working_copy` empty means the install came from an archive.
        "built_at": clipped(&field(&state, "built_at"), MOST_ITEMS),
        "working_copy": clipped(&field(&state, "working_copy"), MOST_ITEMS),
        "program_stale": state["program_stale"].as_bool().unwrap_or(false),
    })
}

/// The first twelve hex digits of the computer's id — the mark that makes an id unique only within
/// one install unique everywhere (`Hook::read`). The id is made here when no report made it yet.
pub fn install_mark(root: &Path) -> Option<String> {
    let id = machine_id(root)?;
    Some(id.chars().filter(|c| *c != '-').take(12).collect())
}

/// The computer's random id, made and kept on the first report; `None` when it cannot be kept.
fn machine_id(root: &Path) -> Option<String> {
    let path = root.join(MACHINE_ID);
    if let Some(id) = fs::read_to_string(&path)
        .ok()
        .and_then(|t| canonical(t.trim()))
    {
        return Some(id);
    }
    let made = new_id()?;
    let staged = path.with_file_name(format!("{MACHINE_ID}.{}", std::process::id()));
    fs::write(&staged, format!("{made}\n")).ok()?;
    if fs::rename(&staged, &path).is_err() {
        let _ = fs::remove_file(&staged);
        return None;
    }
    Some(made)
}

/// A UUID in its canonical form (lowercase, hyphenated), or `None` for anything else.
fn canonical(text: &str) -> Option<String> {
    let hex: String = text.chars().filter(|c| *c != '-').collect();
    let shaped = text.len() == 36 && [8, 13, 18, 23].iter().all(|&i| &text[i..=i] == "-");
    if !shaped || hex.len() != 32 || !hex.chars().all(|c| c.is_ascii_hexdigit()) {
        return None;
    }
    Some(text.to_ascii_lowercase())
}

/// A random (version 4) UUID.
fn new_id() -> Option<String> {
    use ring::rand::{SecureRandom, SystemRandom};
    let mut bytes = [0u8; 16];
    SystemRandom::new().fill(&mut bytes).ok()?;
    bytes[6] = (bytes[6] & 0x0f) | 0x40;
    bytes[8] = (bytes[8] & 0x3f) | 0x80;
    let hex: String = bytes.iter().map(|b| format!("{b:02x}")).collect();
    Some(format!(
        "{}-{}-{}-{}-{}",
        &hex[0..8],
        &hex[8..12],
        &hex[12..16],
        &hex[16..20],
        &hex[20..32]
    ))
}

/// `<system> <machine>`, as `uname -s` and `uname -m` print them.
fn platform() -> String {
    #[cfg(unix)]
    if let Some(named) = uname() {
        return named;
    }
    format!("{} {}", std::env::consts::OS, std::env::consts::ARCH)
}

#[cfg(unix)]
fn uname() -> Option<String> {
    use std::ffi::CStr;
    // SAFETY: `uname` fills the zeroed struct it is given; the fields are NUL-terminated.
    let mut names: libc::utsname = unsafe { std::mem::zeroed() };
    if unsafe { libc::uname(&mut names) } != 0 {
        return None;
    }
    let text = |field: &[libc::c_char]| {
        unsafe { CStr::from_ptr(field.as_ptr()) }
            .to_string_lossy()
            .into_owned()
    };
    Some(format!("{} {}", text(&names.sysname), text(&names.machine)))
}

/// The system's own name for itself: `PRETTY_NAME` of `/etc/os-release`, else macOS's version,
/// else Windows's from its registry, else the system's name.
fn os_name() -> String {
    let release = fs::read_to_string("/etc/os-release").unwrap_or_default();
    if let Some(name) = release
        .lines()
        .find_map(|line| line.strip_prefix("PRETTY_NAME="))
    {
        return name.trim().trim_matches('"').to_owned();
    }
    if cfg!(target_os = "macos") {
        let version = std::process::Command::new("sw_vers")
            .arg("-productVersion")
            .output()
            .map(|out| String::from_utf8_lossy(&out.stdout).trim().to_owned())
            .unwrap_or_default();
        return format!("macOS {version}").trim_end().to_owned();
    }
    if cfg!(windows) {
        return windows_version().unwrap_or_else(|| "Windows".to_owned());
    }
    platform().split(' ').next().unwrap_or("").to_owned()
}

/// Windows names itself in its registry, not in a file: `reg query` of the current version's key,
/// bounded — a registry that does not answer leaves the name "Windows".
fn windows_version() -> Option<String> {
    let mut query = std::process::Command::new("reg");
    query.args([
        "query",
        r"HKLM\SOFTWARE\Microsoft\Windows NT\CurrentVersion",
    ]);
    let (code, out) = crate::child::answer_within(&mut query, Duration::from_secs(3)).ok()?;
    (code == 0).then(|| windows_name(&out)).flatten()
}

/// `ProductName DisplayVersion (build N)` from `reg query`'s lines (`    <name>    REG_SZ    <value>`).
/// Windows 11 still calls itself "Windows 10" there; its build, 22000 and later, tells them apart.
pub fn windows_name(reg_output: &str) -> Option<String> {
    let value = |name: &str| {
        reg_output.lines().find_map(|line| {
            let mut words = line.split_whitespace();
            (words.next() == Some(name)).then(|| words.skip(1).collect::<Vec<_>>().join(" "))
        })
    };
    let mut product = value("ProductName").filter(|it| !it.is_empty())?;
    let build = value("CurrentBuild").unwrap_or_default();
    if build.parse::<u32>().is_ok_and(|n| n >= 22_000) && product.starts_with("Windows 10") {
        product = product.replacen("Windows 10", "Windows 11", 1);
    }
    let mut name = product;
    if let Some(version) = value("DisplayVersion").filter(|it| !it.is_empty()) {
        name = format!("{name} {version}");
    }
    if !build.is_empty() {
        name = format!("{name} (build {build})");
    }
    Some(name)
}

fn read_json(path: &PathBuf) -> Value {
    fs::read_to_string(path)
        .ok()
        .and_then(|text| serde_json::from_str(&text).ok())
        .unwrap_or(Value::Null)
}

fn first_line(path: &Path) -> String {
    fs::read_to_string(path)
        .unwrap_or_default()
        .lines()
        .next()
        .unwrap_or("")
        .trim()
        .to_owned()
}

fn clipped(text: &str, most: usize) -> String {
    text.chars().take(most).collect()
}

#[cfg(test)]
mod tests {
    use super::{canonical, new_id};

    #[test]
    fn an_id_is_kept_only_in_its_canonical_form() {
        let made = new_id().unwrap();
        assert_eq!(canonical(&made), Some(made.clone()));
        assert_eq!(&made[14..15], "4");
        assert_eq!(
            canonical("0F8FAD5B-D9CB-469F-A165-70867728950E").as_deref(),
            Some("0f8fad5b-d9cb-469f-a165-70867728950e")
        );
        assert_eq!(canonical("not-an-id"), None);
        assert_eq!(canonical("0f8fad5bd9cb469fa16570867728950e"), None);
    }
}

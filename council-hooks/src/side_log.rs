//! A hook's side log, `ai-council-<hook>-hook.log` beside the hook log: what a detached copy heard
//! back, where nothing else would keep it. It is opened as the hook log is, as the person's own
//! file (`log::open_own`).
//!
//! What it does not do: matter to the work it reports. A line that cannot be written is dropped —
//! writing it must never cost the request it is about
//! (`tests/agent_telemetry.rs::a_side_log_that_cannot_be_opened_costs_no_request`).

use std::io::Write;
use std::path::{Path, PathBuf};

use crate::env::Env;
use crate::places::Places;

/// The side log of `hook`, beside the hook log.
pub fn path(env: &Env, hook: &str) -> PathBuf {
    let places = Places::resolve(env);
    let dir = places
        .log_file
        .parent()
        .map_or_else(|| PathBuf::from("."), Path::to_path_buf);
    dir.join(format!("ai-council-{hook}-hook.log"))
}

/// One line, stamped as `date -Is` stamps it: seconds and the offset. Best effort.
pub fn append(env: &Env, hook: &str, line: &str) {
    let stamp =
        time::OffsetDateTime::now_local().unwrap_or_else(|_| time::OffsetDateTime::now_utc());
    let shape = time::macros::format_description!(
        "[year]-[month]-[day]T[hour]:[minute]:[second][offset_hour sign:mandatory]:[offset_minute]"
    );
    let when = stamp.format(&shape).unwrap_or_default();
    if let Ok(mut out) = crate::log::open_own(&path(env, hook)) {
        let _ = writeln!(out, "{when} {line}");
    }
}

/// One line stamped as `finish_analysis.sh` stamped it — `date +%Y-%m-%dT%H:%M:%S%z`, the offset
/// without a colon — for the side log a reader parses (smoke leg 16x). Best effort.
pub fn append_line(env: &Env, hook: &str, line: &str) {
    let stamp =
        time::OffsetDateTime::now_local().unwrap_or_else(|_| time::OffsetDateTime::now_utc());
    let shape = time::macros::format_description!(
        "[year]-[month]-[day]T[hour]:[minute]:[second][offset_hour sign:mandatory][offset_minute]"
    );
    let when = stamp.format(&shape).unwrap_or_default();
    if let Ok(mut out) = crate::log::open_own(&path(env, hook)) {
        let _ = writeln!(out, "{when} {line}");
    }
}

#[cfg(all(test, unix))]
mod tests {
    use std::fs;
    use std::os::unix::fs::PermissionsExt;

    use super::*;

    /// Each writer on its own file, so a writer that bypasses `open_own` is not covered by the other.
    #[test]
    fn a_side_log_open_to_others_is_closed_by_its_next_line() {
        type Writer = fn(&Env, &str, &str);
        let writers: [(&str, Writer); 2] = [("append", append), ("append_line", append_line)];
        for (name, write) in writers {
            let tmp = tempfile::tempdir().unwrap();
            let log = tmp.path().join("hooks.log");
            let env = Env::from_pairs([(crate::places::HOOK_LOG_FILE, log.to_str().unwrap())]);
            let side = path(&env, "telemetry");
            fs::write(&side, "an older line\n").unwrap();
            fs::set_permissions(&side, fs::Permissions::from_mode(0o664)).unwrap();
            write(&env, "telemetry", "one");
            let text = fs::read_to_string(&side).unwrap();
            assert!(text.ends_with(" one\n"), "{name}: {text}");
            let mode = fs::metadata(&side).unwrap().permissions().mode() & 0o777;
            assert_eq!(mode, 0o600, "{name}");
        }
    }
}

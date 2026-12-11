//! The machine's memory that a Council service is away (HK-7.44): one file per service in the shared
//! directory of the state root, written by whichever hook or MCP bridge of this user found it away,
//! read by the others so the agent does not wait on it again (`Http` for the hooks, `bridge::alone`
//! for the bridge). The service is the address up to its first path segment — `http://h:8090/mcp`,
//! `http://h:8000/api` — so a gateway that is down does not silence MCP, and the bridge and the hooks
//! that ask `/mcp` share one memory.
//!
//! The file is written whole and renamed into place: hooks run in parallel, and a reader sees the old
//! memory or the new one, never half of one.
//!
//! What it does not do: prove the service is still away. A memory is believed for `REMEMBERED`, and
//! the first answer of the service forgets it; a stale one costs one wait, a lost one costs the
//! agent nothing but the delivery it skipped.

use std::fs;
use std::path::{Path, PathBuf};
use std::time::{Duration, SystemTime, UNIX_EPOCH};

/// How long a memory that the service is away is believed. A bridge that is away refreshes it at
/// every knock; without one, the first hook after this pays one wait and writes it again.
pub const REMEMBERED: Duration = Duration::from_secs(30);

#[derive(Debug, Clone)]
pub struct Away {
    file: Option<PathBuf>,
}

impl Away {
    /// The memory of the service `url` belongs to, under `state_root`; none for an empty address.
    pub fn of(state_root: &Path, url: &str) -> Self {
        let key = service(url);
        let file = (!key.is_empty()).then(|| {
            let digest = crate::reanalysis::digest_of(&key, 16);
            crate::state::project_state_dir(state_root).join(format!("council-away-{digest}"))
        });
        Self { file }
    }

    /// Why the service was found away, while the memory is fresh.
    pub fn recalled(&self) -> Option<String> {
        let text = fs::read_to_string(self.file.as_ref()?).ok()?;
        let (written, cause) = text.split_once('\n')?;
        let fresh = written
            .trim()
            .parse::<u64>()
            .is_ok_and(|written| now().saturating_sub(written) < REMEMBERED.as_secs());
        let cause = cause.trim();
        (fresh && !cause.is_empty()).then(|| cause.to_owned())
    }

    /// Best effort: a hook that cannot write it leaves the next one to wait once more.
    pub fn remember(&self, cause: &str) {
        let Some(file) = &self.file else {
            return;
        };
        if let Some(root) = file.parent().and_then(Path::parent) {
            let _ = crate::state::ensure_project_state_dir(root);
        }
        let partial = file.with_extension(format!("{}.partial", std::process::id()));
        let line = cause.replace(['\n', '\r'], " ");
        if fs::write(&partial, format!("{}\n{line}\n", now())).is_ok() {
            let _ = fs::rename(&partial, file);
        }
    }

    /// The service answered.
    pub fn forget(&self) {
        if let Some(file) = &self.file {
            let _ = fs::remove_file(file);
        }
    }
}

/// `scheme://host[:port]/first-segment` of `url`, scheme and host lower-cased; the whole text when
/// it is not an absolute address.
pub fn service(url: &str) -> String {
    let url = url.trim();
    let Some((scheme, rest)) = url.split_once("://") else {
        return url.to_owned();
    };
    let rest = rest.split(['?', '#']).next().unwrap_or("");
    let (authority, path) = rest.split_once('/').unwrap_or((rest, ""));
    let segment = path.split('/').next().unwrap_or("");
    let base = format!(
        "{}://{}",
        scheme.to_ascii_lowercase(),
        authority.to_ascii_lowercase()
    );
    if segment.is_empty() {
        base
    } else {
        format!("{base}/{segment}")
    }
}

fn now() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map_or(0, |since| since.as_secs())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_service_is_its_address_and_first_segment() {
        assert_eq!(
            service("http://LocalHost:8090/mcp/hooks/project?name=a"),
            "http://localhost:8090/mcp"
        );
        assert_eq!(
            service("https://council.example/api/v1/x"),
            "https://council.example/api"
        );
        assert_eq!(service("http://h:8000"), "http://h:8000");
        assert_eq!(service("http://h:8000/?x=/mcp"), "http://h:8000");
    }

    #[test]
    fn two_services_of_one_host_are_two_memories() {
        let root = std::env::temp_dir().join(format!("away-two-{}", std::process::id()));
        let api = Away::of(&root, "http://h:1/api/v1/telemetry");
        let mcp = Away::of(&root, "http://h:1/mcp");
        api.remember("gateway down");
        assert_eq!(api.recalled().as_deref(), Some("gateway down"));
        assert_eq!(mcp.recalled(), None);
        Away::of(&root, "http://h:1/api/other").forget();
        assert_eq!(api.recalled(), None);
        let _ = fs::remove_dir_all(&root);
    }

    #[test]
    fn a_stale_memory_is_not_believed() {
        let root = std::env::temp_dir().join(format!("away-stale-{}", std::process::id()));
        let away = Away::of(&root, "http://h:1/mcp");
        away.remember("x");
        let file = away.file.clone().unwrap();
        let old = now() - REMEMBERED.as_secs();
        fs::write(&file, format!("{old}\nx\n")).unwrap();
        assert_eq!(away.recalled(), None);
        let _ = fs::remove_dir_all(&root);
    }
}

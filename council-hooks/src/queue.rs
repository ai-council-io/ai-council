//! The reader's delivery queue, as the bash hooks keep it under the agent's directory:
//! `pending-delivery/<item>` waits for the drain (`deliver-to-agent`), `pending-delivery/.claimed-*`
//! holds what a drain at work took, and `owed-delivery/<debt>/items/<item>` what a refusal handed
//! over and the reader has not been confirmed to have.
//!
//! What it does not do: drain, claim or settle anything — that is the delivery hook's.

use std::fs;
use std::path::{Path, PathBuf};
use std::time::Duration;

use crate::channel::Channels;
use crate::reanalysis::touched_within;
use crate::window;

/// Where a text meant beside a call goes instead, for an agent whose channel beside a call carries
/// nothing and whose drain hands a queue over (`Channels::wide`): the queue of the reader whose
/// directory is `agent_dir`. `None` — the text is said beside the call, as for every agent whose
/// channel carries it, or one with no drain.
pub fn instead_of_beside(channels: Option<Channels>, agent_dir: &Path) -> Option<PathBuf> {
    let channels = channels?;
    if channels.beside.carries_any() || channels.wide.is_none() {
        return None;
    }
    Some(agent_dir.join("pending-delivery"))
}

/// `text` queued as `item`: written under a dot-name the drain's listing skips and renamed, so a drain
/// at work on the same call never carries half of it.
pub fn put(queue: &Path, item: &str, text: &str) -> bool {
    let part = queue.join(format!(".part-{item}.{}", std::process::id()));
    let put = fs::create_dir_all(queue).is_ok()
        && fs::write(&part, text).is_ok()
        && fs::rename(&part, queue.join(item)).is_ok();
    if !put {
        let _ = fs::remove_file(&part);
    }
    put
}

/// A drain's claim older than this belongs to a drain that died (its hook's timeout is 20 s).
const LIVE_CLAIM: Duration = Duration::from_secs(60);

/// `hook_delivery_on_its_way SESSION AGENT ITEM`: a copy of `item` is still on its way to this
/// reader — queued, claimed by a live drain, or handed over and not confirmed. Asked in the order
/// an item moves through them, so one moving while this looks is still found. An empty `item` names a
/// directory, never a file, so it is on its way nowhere.
pub fn on_its_way(root: &Path, session: &str, agent: &str, item: &str) -> bool {
    let Some(dir) = window::agent_dir(root, session, agent) else {
        return false;
    };
    let queue = dir.join("pending-delivery");
    if queue.join(item).is_file() {
        return true;
    }
    let live_claim = |claim: &Path| claim.join(item).is_file() && touched_within(claim, LIVE_CLAIM);
    if children(&queue)
        .iter()
        .any(|c| name_starts(c, ".claimed-") && live_claim(c))
    {
        return true;
    }
    children(&dir.join("owed-delivery"))
        .iter()
        .any(|debt| debt.is_dir() && debt.join("items").join(item).is_file())
}

fn children(dir: &Path) -> Vec<std::path::PathBuf> {
    fs::read_dir(dir)
        .map(|entries| entries.flatten().map(|e| e.path()).collect())
        .unwrap_or_default()
}

fn name_starts(path: &Path, prefix: &str) -> bool {
    path.file_name()
        .is_some_and(|name| name.to_string_lossy().starts_with(prefix))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::channel::Channel;

    const NOTHING_BESIDE: Channels = Channels {
        beside: Channel::nothing(),
        wide: Some(Channel::chars(180_000)),
        hold: None,
    };

    #[test]
    fn only_an_agent_that_carries_nothing_beside_a_call_and_has_a_drain_queues_instead() {
        let dir = Path::new("/state/s/agent");
        assert_eq!(
            instead_of_beside(Some(NOTHING_BESIDE), dir),
            Some(dir.join("pending-delivery"))
        );
        let carries = Channels {
            beside: Channel::chars(8_000),
            ..NOTHING_BESIDE
        };
        assert_eq!(instead_of_beside(Some(carries), dir), None);
        let no_drain = Channels {
            wide: None,
            ..NOTHING_BESIDE
        };
        assert_eq!(instead_of_beside(Some(no_drain), dir), None);
        assert_eq!(instead_of_beside(None, dir), None);
    }

    #[test]
    fn a_put_item_is_whole_under_its_name_and_leaves_no_part_behind() {
        let dir = tempfile::tempdir().unwrap();
        let queue = dir.path().join("pending-delivery");
        assert!(put(&queue, "recall-1", "line\n"));
        assert_eq!(
            fs::read_to_string(queue.join("recall-1")).unwrap(),
            "line\n"
        );
        assert_eq!(children(&queue), vec![queue.join("recall-1")]);
    }
}

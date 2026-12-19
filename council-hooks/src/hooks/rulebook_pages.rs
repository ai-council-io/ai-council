//! The project's rulebook for an agent whose only channel beside a call is too narrow to carry it at
//! once (`super::deliver_to_agent_rulebook`): the render is cut into PAGES at rule boundaries, each
//! page fits the channel, and which page comes next is kept beside the window's own marker and moves
//! only when the reader's record confirms the page arrived (`crate::owed`).
//!
//! What it does not do: cut a rule. One longer than the channel is left out and named in a closing
//! sentence, and its version is dropped from the window's journal, so nothing claims the window holds
//! it. Nor does it say the whole rulebook is in the window: writing the marker is the last page's
//! business, and a page's sentence says "part k of n of the project rulebook", which the transcript
//! witness does not read as a delivery (`crate::rulebook::transcript_holds`). A page is not a refusal:
//! it rides beside the call as `additionalContext`, and the page state moves on when it is handed over
//! (`deliver_to_agent::hand_over`).

use std::fs;
use std::path::{Path, PathBuf};

use serde_json::{json, Value};

use crate::channel::{Channel, Channels};

/// The channel pages go through: the one beside a call, and only where the agent has no wider
/// refusal to carry the rulebook whole. An agent with a wide channel is handed the rulebook at once,
/// as it always was.
pub(super) fn page_channel(channels: Option<Channels>) -> Option<Channel> {
    let channels = channels?;
    (channels.wide.is_none() && channels.beside.carries_any()).then_some(channels.beside)
}

/// Where the pages of one window's rulebook live: the state and the journal the pages will commit.
pub(super) struct State {
    pub(super) path: PathBuf,
    pub(super) versions: PathBuf,
}

impl State {
    /// `path` is the window's marker: the pages live beside it, as the marker's own neighbours.
    pub(super) fn of(marker: &Path) -> Self {
        Self {
            path: PathBuf::from(format!("{}.pages", marker.display())),
            versions: PathBuf::from(format!("{}.pages.versions", marker.display())),
        }
    }

    pub(super) fn read(&self) -> Option<Pages> {
        Pages::read(&self.path)
    }

    pub(super) fn write(&self, pages: &Pages) -> bool {
        let partial = PathBuf::from(format!(
            "{}.tmp.{}",
            self.path.display(),
            std::process::id()
        ));
        fs::write(&partial, pages.written()).is_ok() && fs::rename(&partial, &self.path).is_ok()
    }

    pub(super) fn remove(&self) {
        let _ = fs::remove_file(&self.path);
        let _ = fs::remove_file(&self.versions);
    }
}

/// Which page is next, and what of the rulebook is still to send.
#[derive(Debug, Clone, PartialEq, Eq)]
pub(super) struct Pages {
    /// 0-based index of the page that is next.
    pub(super) page: usize,
    pub(super) total: usize,
    /// Whether the person's delivery limits count what goes (`render::delivery_facts`).
    pub(super) counts: bool,
    /// The rules no page can carry, by the name the render gives them.
    pub(super) skipped: Vec<String>,
    /// The text from the start of the next page.
    pub(super) rest: String,
}

impl Pages {
    fn read(path: &Path) -> Option<Self> {
        let value: Value = serde_json::from_str(&fs::read_to_string(path).ok()?).ok()?;
        Some(Self {
            page: value.get("page")?.as_u64()? as usize,
            total: value.get("total")?.as_u64()? as usize,
            counts: value.get("counts")?.as_bool()?,
            skipped: value
                .get("skipped")?
                .as_array()?
                .iter()
                .filter_map(|name| name.as_str())
                .map(str::to_owned)
                .collect(),
            rest: value.get("rest")?.as_str()?.to_owned(),
        })
    }

    pub(super) fn written(&self) -> String {
        json!({
            "page": self.page, "total": self.total, "counts": self.counts,
            "skipped": self.skipped, "rest": self.rest,
        })
        .to_string()
    }
}

/// How many pages `text` makes in `channel`, and the rules no page can carry.
pub(super) fn total_pages(text: &str, channel: Channel) -> (usize, Vec<String>) {
    let (mut total, mut skipped) = (0, Vec::new());
    let mut rest = text;
    loop {
        let (page, after, dropped) = next_page(rest, channel);
        skipped.extend(dropped);
        if !page.is_empty() {
            total += 1;
        }
        if after.is_empty() {
            return (total.max(1), skipped);
        }
        rest = after;
    }
}

/// The page that starts `rest`, the text that follows it, and the rules it could not carry: whole
/// blocks up to the channel's limit, and a block longer than a page is left out, never cut.
pub(super) fn next_page(rest: &str, channel: Channel) -> (String, &str, Vec<String>) {
    let (mut page, mut skipped, mut consumed) = (String::new(), Vec::new(), 0);
    for block in blocks(rest) {
        if !channel.holds(block) {
            skipped.push(name_of(block));
            consumed += block.len();
            continue;
        }
        if !page.is_empty() && !channel.holds(&format!("{page}{block}")) {
            break;
        }
        page.push_str(block);
        consumed += block.len();
    }
    (page, &rest[consumed..], skipped)
}

/// The rulebook's blocks: a rule opens with its own line (`  [MUST] …` as the server renders one),
/// and every other line continues the block it follows — so no page ends inside a rule's body.
fn blocks(text: &str) -> Vec<&str> {
    let starts = starts_of(text);
    (0..starts.len())
        .map(|i| &text[starts[i]..starts.get(i + 1).copied().unwrap_or(text.len())])
        .collect()
}

/// Where each block begins: the text's first line, and every rule's own line after it.
fn starts_of(text: &str) -> Vec<usize> {
    let mut starts: Vec<usize> = Vec::new();
    let mut at = 0;
    for piece in text.split_inclusive('\n') {
        let line = piece.strip_suffix('\n').unwrap_or(piece);
        if starts.is_empty() || opens_a_rule(line) {
            starts.push(at);
        }
        at += piece.len();
    }
    starts
}

/// `  [MUST] …`: two spaces, the severity in capitals, and the text after `] `.
fn opens_a_rule(line: &str) -> bool {
    let Some(rest) = line.strip_prefix("  [") else {
        return false;
    };
    let Some((severity, _)) = rest.split_once("] ") else {
        return false;
    };
    !severity.is_empty() && severity.bytes().all(|b| b.is_ascii_uppercase())
}

/// The name a block is known by in the render: the `convention/slug` of the tag the server ends a
/// rule's text with; empty for a header or a notice, which carry none.
fn name_of(block: &str) -> String {
    let last = block.lines().last().unwrap_or("");
    let Some((_, slug)) = last.rsplit_once("(convention/") else {
        return String::new();
    };
    format!("convention/{}", slug.trim_end().trim_end_matches(')'))
}

/// The sentence that names the rules no page could carry — a count and the names, in words that are
/// not a rule's own line (`a-convention-arrives-whole-or-is-not-made-to-look-like-one`).
pub(super) fn too_long_line(skipped: &[String]) -> String {
    let count = skipped.len();
    let mut named: Vec<&str> = skipped
        .iter()
        .map(String::as_str)
        .filter(|n| !n.is_empty())
        .collect();
    named.sort_unstable();
    named.dedup();
    let whose = if named.is_empty() {
        String::new()
    } else {
        format!(": {}", named.join(", "))
    };
    format!(
        "  !! {count} rule(s) of this project are longer than this agent's channel and were not \
         sent{whose}\n"
    )
}

/// The journal without the rules no page carried: the window must not record what it never held, or
/// the prompt channel stops bringing it and the end-of-turn checklist counts it as in the window.
pub(super) fn drop_from(versions: &Path, skipped: &[String]) {
    let Ok(rows) = fs::read_to_string(versions) else {
        return;
    };
    let kept: String = rows
        .lines()
        .filter(|row| {
            let fqn = row.split('\t').next().unwrap_or("");
            // The render names a rule by its FQN without the project's own prefix, so the row is
            // matched on the tail after `::`.
            let named = fqn.rsplit("::").next().unwrap_or(fqn);
            !skipped.iter().any(|name| !name.is_empty() && named == name)
        })
        .map(|row| format!("{row}\n"))
        .collect();
    let _ = fs::write(versions, kept);
}

#[cfg(test)]
mod tests {
    use super::*;

    fn rule(slug: &str, body: &str) -> String {
        format!("  [MUST] rule {slug}\n## The rule\n{body} (convention/{slug})\n")
    }

    #[test]
    fn a_block_opens_on_a_rule_line_and_continues_through_its_body() {
        let text = format!("Project rules:\n{}{}", rule("a", "body"), rule("b", "body"));
        let blocks = blocks(&text);
        assert_eq!(blocks.len(), 3, "{blocks:?}");
        assert!(blocks[1].starts_with("  [MUST] rule a"));
        assert!(blocks[1].trim_end().ends_with("(convention/a)"));
        assert!(blocks[2].trim_end().ends_with("(convention/b)"));
    }

    #[test]
    fn a_page_ends_on_a_rule_and_a_rule_longer_than_the_channel_is_left_out() {
        let huge = rule("huge", &"x".repeat(200));
        let text = format!("{}{}{}", rule("a", "one"), rule("b", "two"), huge);
        let channel = Channel::bytes(60);
        let (page, after, skipped) = next_page(&text, channel);
        assert!(skipped.is_empty(), "a page reports only what it met");
        assert_eq!(page, rule("a", "one"), "one rule per page at this width");
        assert!(after.starts_with("  [MUST] rule b"), "{after:?}");
        let (total, all) = total_pages(&text, channel);
        assert_eq!(total, 2);
        assert_eq!(all, vec!["convention/huge".to_owned()]);
    }

    #[test]
    fn the_journal_loses_the_row_of_a_rule_no_page_carried() {
        let dir = tempfile::tempdir().unwrap();
        let rows = dir.path().join("rows");
        fs::write(&rows, "p-1::convention/a\t1\np-1::convention/huge\t1\n").unwrap();
        drop_from(&rows, &["convention/huge".to_owned()]);
        assert_eq!(
            fs::read_to_string(&rows).unwrap(),
            "p-1::convention/a\t1\n",
            "the window must not record a rule it never held"
        );
    }
}

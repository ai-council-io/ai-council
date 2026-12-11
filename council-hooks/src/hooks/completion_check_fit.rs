//! The completion checkpoint within an agent's channel at the end of a turn, for an agent that
//! cuts a held turn's reason (`Channels::hold`) and drains no queue: Codex 0.169.0 cuts past 10 000
//! bytes, in the middle, whatever the model (knowledge/note/25772a560c844e75988872e0fd76bf60, part
//! 4); Grok Build 1.0.92 keeps the first 10 000 characters (knowledge/note/8c18558295374554aac61d89ebe42d94).
//! The checklist is asked for the room the reason's own words leave (`budget_chars`; the server
//! keeps each rule whole or counts it — `mcp_server.completion_budget`), measured in the agent's own
//! unit, asked once more for the share that fits, and otherwise not held at all.
//!
//! What it does not do: shorten the checklist. A reason that does not fit after the second ask is
//! replaced by a line saying so and what to do, never cut.

use crate::channel::Channel;
use crate::hooks::completion_check_miss::Miss;

/// What came back for the channel.
pub enum Fitted {
    /// The checklist, its whole reason within the channel.
    Whole(String),
    /// Asked twice and still past the channel: the size of the last reason, in its unit.
    TooLarge(u64),
}

/// The checklist `fetch` returns for a number of characters, fitted to `hold` once `wrap` has made
/// it the reason.
pub fn within(
    hold: Channel,
    wrap: impl Fn(&str) -> String,
    mut fetch: impl FnMut(u64) -> Result<String, Miss>,
) -> Result<Fitted, Miss> {
    let room = Channel {
        unit: hold.unit,
        limit: hold.limit.saturating_sub(hold.size(&wrap(""))),
    };
    let mut asked = room.chars_to_ask();
    let mut got = fetch(asked)?;
    for again in [true, false] {
        let size = hold.size(&wrap(got.trim()));
        if size <= hold.limit {
            return Ok(Fitted::Whole(got));
        }
        if !again {
            return Ok(Fitted::TooLarge(size));
        }
        asked = room.shrunk(asked, room.size(got.trim()));
        got = fetch(asked)?;
    }
    unreachable!("the loop returns on its second pass")
}

/// The reason held in place of a checklist that does not fit: what happened and what to do.
pub fn stand_in(size: u64, hold: Channel) -> String {
    format!(
        "AI Council completion checkpoint (delivered automatically on stop; fires once per session):\n\n\
         The checklist for the files changed in this tree is larger than this agent's channel at \
         the end of a turn carries whole ({size} of {} {}), so none of it is shown here — nothing \
         was cut. Before you finish: run this project's own tests and checks for the change; read \
         the rules for the files you changed with check_conventions_before_editing(paths=[...], \
         include_project_rules=true); and record what you learned with store_knowledge.",
        hold.limit,
        hold.unit_name()
    )
}

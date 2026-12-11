//! How much text an agent's channel carries, in the unit the agent itself counts: Claude Code
//! drops a hook's text past a number of characters, Codex cuts it past a number of bytes. A channel
//! is a property of the agent, declared beside its adapter; a hook asks for it through
//! `hook::Hook::channels` and never knows which agent it serves (HK invariant 10).
//!
//! What it does not do: say what a channel carries for an agent nobody measured — an adapter with
//! no numbers answers `None`, and a hook that needs them is not registered for that agent.

/// The unit an agent counts a hook's text in.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Unit {
    Chars,
    Bytes,
    /// UTF-16 code units after every `<` and `>` became `&lt;` / `&gt;` — what Qwen Code 0.25.0
    /// counts (`getAdditionalContext`, then `String.length`).
    EscapedUtf16,
    /// UTF-16 code units as they stand — JavaScript's `String.length`, what Kiro CLI 3.8.1 counts.
    Utf16,
}

/// The most a channel delivers whole, in its unit.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Channel {
    pub unit: Unit,
    pub limit: u64,
}

impl Channel {
    pub const fn chars(limit: u64) -> Self {
        Self {
            unit: Unit::Chars,
            limit,
        }
    }

    pub const fn bytes(limit: u64) -> Self {
        Self {
            unit: Unit::Bytes,
            limit,
        }
    }

    pub const fn escaped_utf16(limit: u64) -> Self {
        Self {
            unit: Unit::EscapedUtf16,
            limit,
        }
    }

    pub const fn utf16(limit: u64) -> Self {
        Self {
            unit: Unit::Utf16,
            limit,
        }
    }

    /// A channel the agent hands its model none of — Factory Droid's text beside a call, which reaches
    /// nothing in any form. It holds only the empty text, so anything meant for it is queued instead.
    pub const fn nothing() -> Self {
        Self::chars(0)
    }

    pub const fn carries_any(&self) -> bool {
        self.limit > 0
    }

    /// `text` measured in this channel's unit.
    pub fn size(&self, text: &str) -> u64 {
        let size = match self.unit {
            Unit::Chars => text.chars().count(),
            Unit::Bytes => text.len(),
            Unit::EscapedUtf16 => text
                .chars()
                .map(|c| {
                    if matches!(c, '<' | '>') {
                        4
                    } else {
                        c.len_utf16()
                    }
                })
                .sum(),
            Unit::Utf16 => text.encode_utf16().count(),
        };
        size as u64
    }

    pub fn holds(&self, text: &str) -> bool {
        self.size(text) <= self.limit
    }

    /// The characters to ask a renderer that counts characters for. A byte channel asks for half
    /// its bytes: Latin and Cyrillic, the text Council renders, take at most two bytes a character;
    /// a render that still comes back too large is measured and asked again (`shrunk`). An escaped
    /// channel asks for its limit: Council's text holds few angle brackets.
    pub fn chars_to_ask(&self) -> u64 {
        match self.unit {
            Unit::Chars | Unit::EscapedUtf16 | Unit::Utf16 => self.limit,
            Unit::Bytes => self.limit / 2,
        }
    }

    /// The characters to ask for after a render of `asked` characters measured `got` in this unit:
    /// scaled down to the share that fits.
    pub fn shrunk(&self, asked: u64, got: u64) -> u64 {
        asked.saturating_mul(self.limit) / got.max(1)
    }

    pub fn unit_name(&self) -> &'static str {
        match self.unit {
            Unit::Chars | Unit::EscapedUtf16 | Unit::Utf16 => "characters",
            Unit::Bytes => "bytes",
        }
    }
}

/// An agent's channels: the text beside a tool call, the refusal of the call that a drain hands a
/// queue over in, and the reason that holds the end of a turn. `wide` is `None` where the refusal
/// carries no more than the text beside the call — there nothing is worth queueing. `hold` is
/// `None` where no cut of the reason was measured (Claude Code queues the checklist's tail; Qwen
/// Code 0.25.0 carried 354 308 characters whole), not where the reason is known to be unbounded.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Channels {
    pub beside: Channel,
    pub wide: Option<Channel>,
    pub hold: Option<Channel>,
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_byte_channel_counts_cyrillic_twice_and_a_char_channel_once() {
        let text = "жж";
        assert_eq!(Channel::bytes(10).size(text), 4);
        assert_eq!(Channel::chars(10).size(text), 2);
    }

    #[test]
    fn an_escaped_channel_counts_an_angle_bracket_four_times_and_an_astral_character_twice() {
        let channel = Channel::escaped_utf16(100);
        assert_eq!(channel.size("a<b>ж"), 11);
        assert_eq!(channel.size("😀"), 2);
        assert_eq!(channel.chars_to_ask(), 100);
    }

    #[test]
    fn a_utf16_channel_counts_an_astral_character_twice_and_an_angle_bracket_once() {
        let channel = Channel::utf16(100);
        assert_eq!(channel.size("a<b>ж"), 5);
        assert_eq!(channel.size("😀"), 2);
        assert_eq!(channel.chars_to_ask(), 100);
    }

    #[test]
    fn a_byte_channel_asks_for_half_and_shrinks_to_the_share_that_fits() {
        let channel = Channel::bytes(9_900);
        assert_eq!(channel.chars_to_ask(), 4_950);
        assert_eq!(channel.shrunk(4_950, 14_850), 3_300);
        assert_eq!(Channel::chars(8_000).chars_to_ask(), 8_000);
    }
}

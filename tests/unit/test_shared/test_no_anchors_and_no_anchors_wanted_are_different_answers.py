"""`affected_patterns=[]` means "deliberately nothing", not "the author said nothing".

## What it used to do instead

Collapse the two. Every surface on the create path turned an empty list into the absence of
the argument — the MCP tool's `_to_list(None)` returns `[]`, the REST schema defaulted to
`[]`, and graph-service's `create_knowledge` asked `if not affected_patterns:` before
guessing. So an author who said "this entry is about nothing in particular, bind it to no
file" got anchors guessed from their prose, and the guess reads exactly like an author's own
answer to every surface downstream.

It is the same distinction `cited_files` on the same function already makes, three lines
below the defect: an empty list records "this entry cites nothing", which is a DIFFERENT
claim from "nobody said yet".

## Why the guess is worth refusing

`infer_patterns_from_text` reads dotted lowercase runs, and a URL is a dotted lowercase run:
a body mentioning `gitlab.example.com` anchored entries to a pattern matching a hostname. Anchors
bind to code-entity FQNs, so a hostname is a permanently dead anchor — it cannot match, and
it is counted forever as reach the entry does not have.
"""

from __future__ import annotations

import pytest
from ai_council_shared.pattern_inference import infer_patterns_from_text


def _literals(title: str, text: str) -> list[str]:
    """The inferred patterns with their regex escaping removed.

    Not cosmetic: a pattern is stored as `.*gitlab\\.example\\.com.*`, so a plain
    `"gitlab.example.com" in pattern` is False for a pattern that DOES carry the hostname — and
    an assertion written that way passes on the defect. Measured here: two of the three
    checks below were green before the fix, for exactly that reason.
    """
    return [p.replace("\\", "") for p in infer_patterns_from_text(title, text)]

_PROSE = (
    "The distillation worker reads services.ticketing.adapter and posts to the gateway. "
    "See https://gitlab.example.com/team/project/-/issues/10542 and the mirror at "
    "http://redmine.example.org/issues/1 for the thread."
)


class TestWhatTheGuessReadsOutOfProse:
    @pytest.mark.parametrize("name", ["README.md", "CHANGES.rst", "Release-Notes.MD"])
    def test_a_document_filename_keeps_its_case(self, name: str) -> None:
        assert _literals("Project notes", f"See `{name}`.") == [f".*{name}.*"]

    def test_a_dotted_module_path_is_still_found(self) -> None:
        """The control. Without it, a change that stopped inferring ANYTHING would pass the
        URL test below and quietly remove the whole mechanism."""
        assert any("ticketing" in p for p in _literals("T", _PROSE))

    @pytest.mark.parametrize("host", ["gitlab.example.com", "redmine.example.org"])
    def test_a_hostname_from_a_url_is_not_an_anchor(self, host: str) -> None:
        """A hostname is a dotted lowercase run, and anchors bind to code-entity FQNs — so a
        pattern made of one can never match. It is not a weak anchor; it is a dead one, and
        it is counted as reach the entry does not have."""
        patterns = _literals("T", _PROSE)

        assert not any(host in p for p in patterns), (
            f"{host} became an anchor: {patterns}"
        )

    def test_a_dotted_name_that_is_not_in_a_url_survives(self) -> None:
        """The URL strip must remove URLs, not every dotted run that looks like one."""
        text = "The module config.settings is read by services.api.main at start-up."
        patterns = _literals("T", text)

        assert any("config.settings" in p for p in patterns), patterns

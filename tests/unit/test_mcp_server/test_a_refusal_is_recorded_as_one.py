"""A tool answer that refuses is recorded as a refusal, and the vocabulary is derived.

`default_result_fingerprint` reports `error` for every MCP tool call, and until
2026-09-10 it decided that with `text.lstrip().startswith("<error")`. Nothing this server
emits starts with `<error`: tools name a refusal after its SUBJECT — `<knowledge_error>`,
`<ticket_search_error>`, `<decision_error>`.

Measured on the live telemetry table before the fix:

    store_knowledge + batch_store_knowledge, since 2026-04-29 ... 2334 calls
    of those with error=true .................................... 0

Zero refusals ever, which is false. A branch that could not be measured, a mermaid body
rejected on write, a pattern that reached nothing — all of them were filed as successes.

## Why this file exists rather than three assertions on today's tags

The vocabulary is not fixed. A tool added next month will name its refusal after its own
subject, and a test listing `knowledge`/`ticket_search`/`decision` would be written by the
same person who forgets the fourth. So the tags are **read out of the tool sources** and
each one is required to be visible to the detector. The list cannot go stale because
nobody maintains it.

## Which way this errs

Toward ALARM, deliberately. The pattern matches any opening tag whose name contains
`error`, so a tool inventing `<not_an_error_really>` would be counted as a refusal. That is
the safe direction here: a false refusal is argued about, while a false success is what
this file exists to end — and it went unnoticed for four months.

Anchored with `match`, not `search`: a refusal OPENS with its tag, and answers in this base
quote each other constantly (a stored entry's body, a curation excerpt). `search` would
count a successful answer that merely mentions one.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from mcp_server.telemetry.fingerprints import _ERROR_TAG, default_result_fingerprint

#: Conventions this file ENFORCES — the reverse pointer, machine-readable.
ENFORCES = ()

ROOT = Path(__file__).resolve().parents[3]
TOOLS = ROOT / "services" / "mcp-server" / "src" / "mcp_server" / "tools"

#: An error tag as it appears in a tool's own source, e.g. `"<knowledge_error>`.
#: Read from the literal the tool RETURNS, so the population is whatever ships.
_TAG_IN_SOURCE = re.compile(r'["\']<([a-z0-9_]*error[a-z0-9_]*)>')


def _tags_the_tools_emit() -> set[str]:
    """Every `<..._error>` opening tag any tool module returns."""
    tags: set[str] = set()
    for path in sorted(TOOLS.glob("*.py")):
        tags.update(_TAG_IN_SOURCE.findall(path.read_text(encoding="utf-8")))
    return tags


def test_the_tools_were_actually_read() -> None:
    """Anti-vacuum: an empty vocabulary makes every check below pass on nothing."""
    tags = _tags_the_tools_emit()
    assert len(tags) >= 2, (
        f"only {sorted(tags)} error tags found under {TOOLS} — the scan has stopped "
        "matching the sources, so its verdict proves nothing"
    )
    assert "knowledge_error" in tags, (
        "knowledge_error is the tag this defect was found on and the one used at 16 "
        "sites; not seeing it means the extraction is wrong, not that it is gone"
    )


@pytest.mark.parametrize("tag", sorted(_tags_the_tools_emit()))
def test_every_refusal_tool_emits_is_visible_to_the_detector(tag: str) -> None:
    """The derived population: whatever the tools return today."""
    answer = f"<{tag}>the tool refused and said why</{tag}>"
    assert default_result_fingerprint(answer)["error"] is True, (
        f"a tool answer opening with <{tag}> is recorded as a SUCCESS. Every refusal "
        "through that tag is invisible to every metric built on this column, and the "
        "direction is toward health — nothing downstream can notice it is wrong."
    )


def test_the_old_spelling_would_have_missed_all_of_them() -> None:
    """The regression, pinned as its own statement.

    Without this, someone could 'simplify' the pattern back to a prefix test and every
    parametrised case above would still need the tag to start with `<error` to fail —
    which is exactly the shape that shipped for four months.
    """
    missed = [t for t in _tags_the_tools_emit() if not f"<{t}>".startswith("<error")]
    assert missed, (
        "no tool tag would have been missed by startswith('<error') — either the "
        "vocabulary changed or the extraction is wrong; this test's premise is gone"
    )
    for tag in missed:
        assert default_result_fingerprint(f"<{tag}>x")["error"] is True


def test_a_successful_answer_is_not_called_a_refusal() -> None:
    """The negative control. A detector that says True to everything is not a detector."""
    for healthy in (
        "<knowledge_stored fqn='x'>ok</knowledge_stored>",
        "<brief target='y'>content</brief>",
        "plain text with no markup at all",
        "",
    ):
        assert default_result_fingerprint(healthy)["error"] is False, (
            f"a healthy answer was recorded as a refusal: {healthy[:40]!r}"
        )


def test_a_quoted_tag_inside_a_healthy_answer_is_not_a_refusal() -> None:
    """Why the pattern is anchored.

    Tool answers in this base quote each other — a stored entry's body, a curation
    report's excerpt. `search` instead of `match` would turn every answer that MENTIONS a
    refusal into one, which is the same defect pointing the other way.
    """
    quoting = (
        "<knowledge_stored fqn='x'>\n"
        "  the entry explains what <knowledge_error> means for a caller\n"
        "</knowledge_stored>"
    )
    assert default_result_fingerprint(quoting)["error"] is False
    # And the control proving the fixture would otherwise trip the detector.
    assert _ERROR_TAG.search(quoting) is not None, (
        "the fixture does not contain a tag at all, so it cannot demonstrate anything "
        "about anchoring"
    )

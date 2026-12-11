"""A literal grep that found nothing, for a pattern written as a regex, says what the regex finds.

`grep_code` matches LITERAL text unless told `regex=true` — chosen on 2026-07-06 so that `foo(` or
`a.b` searches for what it says. Agents do not write for that default: they write ripgrep, where a
pattern IS a regex. Measured 2026-09-28 over every host-job transcript on this machine: 20 of 20
literal-mode calls whose pattern carried regex syntax (nearly all `A|B|C`) came back with 0 matches
— `toBriefRepresentation|toRepresentation` on keycloak among them. One run, after a chain of such
zeros, reached for the built-in `Grep` on `/tmp`; that refusal is the five rows on System Health →
Agent impediments. And a zero like that is the answer an agent then writes into the knowledge base
as "the code does not contain it".

So on exactly that input — literal, nothing found, the scan complete, regex syntax in the pattern —
the tool asks the regex reading as well, and the answer says it did. The controls are the inputs
the rule must leave alone: a pattern with no regex syntax, a literal search that found something,
a scan that stopped early, and a pattern that is not a valid regex at all.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import patch

import httpx
import pytest
from mcp_server.telemetry.fingerprints import RESULT_REGISTRY
from mcp_server.tools.search import grep_code

from tests.unit.gateway_double import gateway_double

_PROJECT = "11111111-1111-1111-1111-111111111111"
_PROJECTS = {"projects": [{"id": _PROJECT, "name": "keycloak", "language": "java"}]}

_HIT = {
    "file_path": "services/src/main/java/org/keycloak/Mapper.java",
    "line_number": 42,
    "line_content": "    return toRepresentation(model);",
}


def _answer(pattern: str, matches: list[dict[str, Any]], *, truncated: bool = False) -> dict[str, Any]:
    return {
        "matches": matches, "query": pattern, "total": len(matches), "truncated": truncated,
        "truncation_reason": "max_files" if truncated else "",
    }


async def _grep(
    pattern: str, *, literal: dict[str, Any], as_regex: dict[str, Any] | BaseException | None = None,
    regex: bool = False,
) -> tuple[str, list[bool]]:
    """Run the tool against a gateway that answers each reading as told; return what it asked."""
    asked: list[bool] = []

    async def code_search(_project_id: str, _pattern: str, **kwargs: Any) -> dict[str, Any]:
        asked.append(bool(kwargs.get("regex")))
        if not kwargs.get("regex"):
            return literal
        if isinstance(as_regex, BaseException):
            raise as_regex
        assert as_regex is not None, "the regex reading was asked for, and this test forbids it"
        return as_regex

    client = gateway_double(list_projects=_PROJECTS, code_search={})
    client.code_search.side_effect = code_search
    with (
        patch("mcp_server.client.get_client", return_value=client),
        patch("mcp_server.tools.search.get_client", return_value=client),
    ):
        return await grep_code(pattern, _PROJECT, glob="*.java", regex=regex), asked


def _bad_regex() -> httpx.HTTPStatusError:
    request = httpx.Request("GET", "http://gw/api/v1/projects/x/code-search")
    response = httpx.Response(
        400, json={"detail": {"error": "bad_request", "message": "invalid regex"}}, request=request,
    )
    return httpx.HTTPStatusError("400", request=request, response=response)


@pytest.mark.asyncio
class TestTheRegexReading:
    async def test_an_alternation_that_found_nothing_is_read_as_a_regex(self) -> None:
        pattern = "toBriefRepresentation|toRepresentation"
        out, asked = await _grep(
            pattern, literal=_answer(pattern, []), as_regex=_answer(pattern, [_HIT]),
        )

        assert asked == [False, True]
        assert 'read_as="regex"' in out
        assert "REGEX matches" in out, out
        assert "regex=true" in out
        assert "return toRepresentation(model);" in out
        assert "<no_matches" not in out

    async def test_neither_reading_found_anything_and_the_answer_says_both_were_tried(self) -> None:
        pattern = "Dilithium|ML_DSA"
        out, asked = await _grep(
            pattern, literal=_answer(pattern, []), as_regex=_answer(pattern, []),
        )

        assert asked == [False, True]
        assert "as literal text, nor as a regex" in out, out
        assert 'read_as="regex"' not in out

    async def test_the_delivered_matches_are_what_telemetry_counts(self) -> None:
        """`entries` is what the answer carries — the regex reading's matches, not the literal zero."""
        pattern = "a|b"
        out, _ = await _grep(pattern, literal=_answer(pattern, []), as_regex=_answer(pattern, [_HIT]))
        assert RESULT_REGISTRY["grep_code"](out)["entries"] == 1


@pytest.mark.asyncio
class TestWhatTheRuleLeavesAlone:
    async def test_a_pattern_without_regex_syntax_is_asked_once(self) -> None:
        """The control: `SAMEDOMAIN` found nothing, and that zero is the whole answer."""
        out, asked = await _grep("SAMEDOMAIN", literal=_answer("SAMEDOMAIN", []))

        assert asked == [False]
        assert "Nothing matched as literal text" in out

    async def test_a_dotted_name_is_not_taken_for_a_regex(self) -> None:
        """A `.` is how a literal search for `config.get` looks; it must not trigger a re-read."""
        _, asked = await _grep("config.get", literal=_answer("config.get", []))
        assert asked == [False]

    async def test_a_literal_search_that_found_something_is_asked_once(self) -> None:
        out, asked = await _grep("a|b", literal=_answer("a|b", [_HIT]))

        assert asked == [False]
        assert 'read_as="regex"' not in out

    async def test_a_scan_that_stopped_early_is_not_read_again(self) -> None:
        """A zero from a scan that gave up says nothing, and a second scan would give up too."""
        out, asked = await _grep("a|b", literal=_answer("a|b", [], truncated=True))

        assert asked == [False]
        assert 'scan="incomplete"' in out

    async def test_a_pattern_that_is_no_valid_regex_keeps_the_literal_answer(self) -> None:
        out, asked = await _grep("(a|b", literal=_answer("(a|b", []), as_regex=_bad_regex())

        assert asked == [False, True]
        assert "Nothing matched as literal text" in out
        assert "<error>" not in out

    async def test_an_asked_regex_that_found_nothing_is_not_called_literal_text(self) -> None:
        """The answer used to say "as literal text" about a regex search, whatever was asked."""
        pattern = r"def \w+"
        out, asked = await _grep(
            pattern, literal=_answer(pattern, []), as_regex=_answer(pattern, []), regex=True,
        )

        assert asked == [True]
        assert "Nothing matched as a regex" in out, out
        assert "as literal text" not in out

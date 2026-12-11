"""The reader the two delivery fields were added for.

`RuleIdentity` refuses a rule with no text, so a caller that could not read a
rule's `content_hash` cannot express it. That refusal is only useful if the
caller then refuses too — trimming the unreadable rule out and signing what is
left produces a perfectly valid fingerprint over a SMALLER set, the unit reads as
covered, and nothing anywhere says which rules were dropped.

So every test below is an input where "refuse the set" and "return what I could
read" answer differently:

    every rule signable       -> the set, and the unit can be fingerprinted
    one rule with no hash     -> None, and the reason names the rule
    the call failed           -> None, and the reason names the cause
    no rule binds here        -> EMPTY, which is an ordinary answer and resolves

The last is the one a defensive implementation gets wrong. An empty tuple and
`None` differ by everything: one says "no rule applies to this file", the other
says "we do not know which rules apply". `fingerprint` treats the first as a
fact and the second as unusable.

Since ADR-169 the paths travel in batches (`GetConventionsForPaths`), and every
answer above is still PER PATH: a rule that cannot be signed refuses the paths it
reaches and no other, and a path the batch answer does not mention is "not read",
never "no rules". The payloads are built by the producer's own packer
(`graph_service.domain.conventions.pack_rules_by_path`), not by hand — a fixture
written beside the decoder would agree with it by construction.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from ai_council_proto.ai_council.graph.v1 import (
    ConventionsForPathsRequest,
    DomainJsonResponse,
)
from graph_service.domain.conventions import pack_rules_by_path
from review_service.domain.unit_identity import RuleIdentity
from review_service.rules_reader import RULES_READ_CHUNK, ReviewRuleSetReader, RuleSet

_LINE = {"project_id": "pid", "repo_id": "repo", "branch": "feat/x"}


class _Graph:
    """A graph-service stub answering the batch RPC with a real `DomainJsonResponse`.

    ``payload`` is what the producer delivers to EVERY asked path — a list of rows, packed by
    the producer's own `pack_rules_by_path` — or, per path, a mapping from path to rows
    (`_PerPath`). `_Raw` goes on the wire as it is: that is how a test says "the contract
    changed". A bare dict is sent as it is too.
    """

    def __init__(self, payload: object | Exception) -> None:
        self._payload = payload
        self.requests: list[ConventionsForPathsRequest] = []

    async def get_conventions_for_paths(
        self, request: ConventionsForPathsRequest,
    ) -> DomainJsonResponse:
        self.requests.append(request)
        if isinstance(self._payload, Exception):
            raise self._payload
        paths = list(request.file_paths)
        if isinstance(self._payload, list):
            wire: object = pack_rules_by_path({p: self._payload for p in paths})
        elif isinstance(self._payload, _PerPath):
            wire = pack_rules_by_path({p: self._payload.rows.get(p, []) for p in paths})
        elif isinstance(self._payload, _Raw):
            wire = self._payload.wire
        else:
            wire = self._payload
        # The RPC returns free-form JSON as a STRING. Handing the reader a dict
        # would test it against a wire shape the server never sends.
        return DomainJsonResponse(json_payload=json.dumps(wire))


class _PerPath:
    """Rows that differ by path — the input on which a per-batch answer and a per-path one
    disagree."""

    def __init__(self, rows: dict[str, list[dict[str, Any]]]) -> None:
        self.rows = rows


class _Raw:
    """A wire payload sent exactly as given, bypassing the producer's packer."""

    def __init__(self, wire: object) -> None:
        self.wire = wire


def _rule(fqn: str, content_hash: str = "h", scope: str = "entity") -> dict[str, Any]:
    """A delivered row, in the shape the delivery queries project, with the road that
    delivered it (``scope``), which the packer moves onto the path's reference."""
    return {
        "fqn": fqn, "name": fqn.rsplit("/", 1)[-1], "description": "body",
        "severity": "must", "category": "architecture", "author_ids": [],
        "content_hash": content_hash, "scope": scope,
    }


async def _read(payload: object | Exception, path: str = "src/a.py") -> RuleSet:
    graph = _Graph(payload)
    reader = ReviewRuleSetReader(graph)  # type: ignore[arg-type]
    answer = await reader.rules_for(**_LINE, paths=[path])
    return answer[path]


# --- the four answers, each on a discriminating input ------------------------


@pytest.mark.asyncio
async def test_a_readable_set_becomes_signable_identities() -> None:
    result = await _read([_rule("p::convention/a"), _rule("p::convention/b", "h2")])

    assert result.readable
    assert result.identities == (
        RuleIdentity(fqn="p::convention/a", content_hash="h"),
        RuleIdentity(fqn="p::convention/b", content_hash="h2"),
    )
    assert result.reason == ""


@pytest.mark.asyncio
async def test_one_unsignable_rule_refuses_the_whole_set() -> None:
    """The load-bearing test.

    A reader that skipped the bad row would return one identity and a fingerprint
    that resolves — and the unit would be scored against half its rulebook with
    no trace. This is AF-31's shape at the caller: there a projection did not ask
    for the field and 354 verdicts signed `sha256("")`.
    """
    result = await _read([
        _rule("p::convention/a"),
        _rule("p::convention/no-hash", content_hash=""),
    ])

    assert result.rules is None, (
        "the reader kept the rules it could sign and dropped the one it could "
        "not — a smaller set hashes to something perfectly valid"
    )
    assert "must be reviewed rather than reused" in result.reason
    assert "no content hash" in result.reason


@pytest.mark.asyncio
async def test_a_failed_read_is_refused_rather_than_answered_empty() -> None:
    """An empty tuple here would say 'no rule applies to this file' about a file
    nobody managed to ask about."""
    result = await _read(RuntimeError("graph-service is down"))

    assert result.rules is None
    assert "graph-service is down" in result.reason


@pytest.mark.asyncio
async def test_no_rule_binding_here_is_an_ordinary_answer() -> None:
    """The control against a reader that refuses whenever it sees nothing.

    Without it, an implementation returning `None` on every empty answer would
    pass all three tests above and would make every unbound file permanently
    unfingerprintable.
    """
    result = await _read([])

    assert result.readable
    assert result.rules == ()
    assert result.reason == ""


@pytest.mark.asyncio
async def test_a_payload_that_is_not_the_batch_shape_is_refused() -> None:
    """The batch contract is ``{rules, paths}``. Anything else — the single-path RPC's
    list among them — means it changed, and signing whatever came back would sign
    nothing."""
    for wire in ({"error": "not found"}, [_rule("p::convention/a")]):
        result = await _read(_Raw(wire))

        assert result.rules is None, wire
        assert "batch shape" in result.reason, result.reason


@pytest.mark.asyncio
async def test_a_path_the_answer_does_not_mention_was_not_read() -> None:
    """The tri-state across a batch: the producer names every path it was asked
    about, an unanswered one as ``[]``. A path MISSING from the answer is therefore
    not "no rules" — reading it as empty would sign it as ruleless."""
    graph = _Graph({"rules": [], "paths": {"src/a.py": []}})
    answer = await ReviewRuleSetReader(graph).rules_for(  # type: ignore[arg-type]
        **_LINE, paths=["src/a.py", "src/b.py"])

    assert answer["src/a.py"].rules == ()
    assert answer["src/b.py"].rules is None
    assert "did not mention src/b.py" in answer["src/b.py"].reason


@pytest.mark.asyncio
async def test_a_reference_outside_the_rule_list_refuses_its_path() -> None:
    graph = _Graph({"rules": [], "paths": {"src/a.py": [[3, "entity"]]}})
    answer = await ReviewRuleSetReader(graph).rules_for(  # type: ignore[arg-type]
        **_LINE, paths=["src/a.py"])

    assert answer["src/a.py"].rules is None
    assert "rule 3" in answer["src/a.py"].reason


# --- the request asks the right question -------------------------------------


@pytest.mark.asyncio
async def test_the_reader_names_itself_a_review_reader() -> None:
    """Without this the producer answers with the AUTHORING rulebook — a valid
    set, the wrong one, and silent. It is the whole reason the field exists."""
    graph = _Graph([])
    await ReviewRuleSetReader(graph).rules_for(  # type: ignore[arg-type]
        **_LINE, paths=["src/a.py"])

    sent = graph.requests[0]
    assert sent.reader_audience == "review"
    assert sent.reader_audience != "both", (
        "`both` is what a RULE may say; a reader is one thing or the other, and "
        "the producer refuses the confusion by name"
    )


@pytest.mark.asyncio
async def test_the_line_of_development_travels_with_the_question() -> None:
    """A file that exists only on this branch is not findable under the base FQN
    at all, so a rule set read without the branch is empty for exactly the files
    a review is about (ADR-061 §9)."""
    graph = _Graph([])
    await ReviewRuleSetReader(graph).rules_for(  # type: ignore[arg-type]
        **_LINE, paths=["src/a.py"])

    sent = graph.requests[0]
    assert (sent.branch, sent.repo_id) == ("feat/x", "repo")
    assert list(sent.file_paths) == ["src/a.py"]


@pytest.mark.asyncio
async def test_each_path_gets_its_own_set_from_one_call() -> None:
    """Rules bind per file. One answer for a group would give every member the
    union, and a rule bound to one file would stale every unit beside it — so the
    batch is one CALL, never one SET."""
    graph = _Graph(_PerPath({
        "src/a.py": [_rule("p::convention/only-a"), _rule("p::convention/all", scope="project")],
        "src/b.py": [_rule("p::convention/all", scope="project")],
    }))
    answer = await ReviewRuleSetReader(graph).rules_for(  # type: ignore[arg-type]
        **_LINE, paths=["src/a.py", "src/b.py"])

    assert len(graph.requests) == 1
    assert [i.fqn for i in answer["src/a.py"].identities or ()] == [
        "p::convention/only-a", "p::convention/all",
    ]
    assert [i.fqn for i in answer["src/b.py"].identities or ()] == ["p::convention/all"]


@pytest.mark.asyncio
async def test_an_unsignable_rule_refuses_only_the_paths_it_reaches() -> None:
    """The whole-set refusal is per PATH. Refusing the whole batch would re-review
    files the bad rule never touched; refusing nothing would sign a smaller set."""
    graph = _Graph(_PerPath({
        "src/a.py": [_rule("p::convention/fine"), _rule("p::convention/no-hash", content_hash="")],
        "src/b.py": [_rule("p::convention/fine")],
    }))
    answer = await ReviewRuleSetReader(graph).rules_for(  # type: ignore[arg-type]
        **_LINE, paths=["src/a.py", "src/b.py"])

    assert answer["src/a.py"].rules is None
    assert "src/a.py" in answer["src/a.py"].reason
    assert answer["src/b.py"].readable, answer["src/b.py"].reason


@pytest.mark.asyncio
async def test_paths_travel_in_calls_of_at_most_the_chunk_in_order_each_once() -> None:
    """The batch is cut at the sender, into calls of a declared size (ADR-169): the
    answer and the call's time both grow with the paths it names."""
    paths = [f"src/f{i}.py" for i in range(RULES_READ_CHUNK * 2 + 3)]
    graph = _Graph([])

    answer = await ReviewRuleSetReader(graph).rules_for(  # type: ignore[arg-type]
        **_LINE, paths=[*paths, paths[0]])

    sent = [list(r.file_paths) for r in graph.requests]
    assert [len(chunk) for chunk in sent] == [RULES_READ_CHUNK, RULES_READ_CHUNK, 3]
    assert [p for chunk in sent for p in chunk] == paths, "each path once, in order"
    assert set(answer) == set(paths)


@pytest.mark.asyncio
async def test_a_failed_call_costs_its_own_paths_and_the_next_call_is_still_made() -> None:
    class _FailsFirst(_Graph):
        async def get_conventions_for_paths(
            self, request: ConventionsForPathsRequest,
        ) -> DomainJsonResponse:
            if not self.requests:
                self.requests.append(request)
                raise ConnectionResetError("peer restarted")
            return await super().get_conventions_for_paths(request)

    paths = [f"src/f{i}.py" for i in range(RULES_READ_CHUNK + 1)]
    answer = await ReviewRuleSetReader(_FailsFirst([])).rules_for(  # type: ignore[arg-type]
        **_LINE, paths=paths)

    first, last = paths[:RULES_READ_CHUNK], paths[RULES_READ_CHUNK]
    assert all(answer[p].rules is None and "peer restarted" in answer[p].reason for p in first)
    assert answer[last].rules == ()


# --- the body travels beside the identity ------------------------------------


@pytest.mark.asyncio
async def test_the_rule_s_whole_body_travels_for_the_prompt() -> None:
    """A rule reaches a unit twice: its identity signs the fingerprint, its TEXT is
    what the model is given to judge against. Both come out of the same delivered
    row, so both travel together — reading the set twice, or carrying two parallel
    tuples, is how a set of N identities meets a set of N-1 texts."""
    payload = [
        {**_rule("p::convention/a"), "description": "a gateway is a thin proxy"},
        {**_rule("p::convention/b", "h2"), "description": "commits use the format"},
    ]

    result = await _read(payload)

    assert result.texts == (
        "a gateway is a thin proxy", "commits use the format",
    )
    assert len(result.texts) == len(result.identities or ())


@pytest.mark.asyncio
async def test_a_rule_delivered_without_a_body_refuses_the_whole_set() -> None:
    """A name is not a rule.

    The project's never-truncate MUST binds every delivery surface, and a prompt
    builder is one: a model handed `convention/no-smart-gateway` is asked to judge
    against a string it cannot read. Dropping just that rule would be worse — the
    set signs perfectly well and reviews against less than it claims, which is the
    same argument the missing-hash refusal rests on.
    """
    payload = [_rule("p::convention/a"), {**_rule("p::convention/b"), "description": "  "}]

    result = await _read(payload)

    assert result.readable is False
    assert result.rules is None
    assert "no body" in result.reason
    assert "p::convention/b" in result.reason


@pytest.mark.asyncio
async def test_an_unreadable_set_offers_no_texts_to_build_a_prompt_from() -> None:
    """`texts` is empty for an unreadable set AND for a genuinely empty one, so a
    caller must branch on `readable` first. Asserted here because the two are one
    keystroke apart at the call site, and picking wrong builds a prompt that
    reviews against nothing while looking like a review."""
    unreadable = await _read(RuntimeError("graph-service is down"))
    empty = await _read([])

    assert unreadable.texts == () and empty.texts == ()
    assert unreadable.readable is False
    assert empty.readable is True, "no rule bound is an ordinary answer"

"""Tests for the rag-service commit-message prompt assembler (T8.2.b.1).

The assembler is the Council-side glue that turns a staged diff plus
project context into the one-shot prompt that gets shipped to a VM
runner via ``SuggestCommitMessage`` (T8.2.a). Concretely:

  1. Fetch all project conventions via graph-service.
  2. Find the one named ``commit-message-format``.
  3. Pass its ``description`` into ``build_commit_message_prompt`` as
     the project convention text.
  4. Whenever step 1 or 2 fails, fall back to passing
     ``convention_text=None`` so the bridge's `_FALLBACK_CONVENTION`
     paragraph kicks in. Falling back is **always** preferred over
     surfacing a graph-service error to the user — the «Generate
     Message» button must not break because of unrelated infra blips.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, cast

import pytest
from grpclib import GRPCError, Status
from rag_service.commit_prompt_assembler import (
    GraphStubFactory,
    assemble_commit_message_prompt,
)

SAMPLE_DIFF = """\
diff --git a/foo.py b/foo.py
@@ -1,2 +1,2 @@
-x = 1
+x = 2
"""


@dataclass
class _DomainJsonResponse:
    """Mimics ``ai_council_proto.ai_council.graph.v1.DomainJsonResponse``."""

    json_payload: str


def _conv(name: str, description: str = "") -> dict[str, Any]:
    return {
        "fqn": f"proj::convention/{name}",
        "name": name,
        "description": description,
        "severity": "must",
        "category": "code",
    }


class _StubStub:
    """Minimal stand-in for ``GraphServiceStub`` — only ``get_project_conventions``."""

    def __init__(
        self,
        *,
        conventions: list[dict[str, Any]] | None = None,
        raises: BaseException | None = None,
    ) -> None:
        self._conventions = conventions or []
        self._raises = raises
        self.calls: list[dict[str, Any]] = []

    async def get_project_conventions(self, request: Any) -> _DomainJsonResponse:
        self.calls.append(
            {
                "project_id": getattr(request, "project_id", None),
                "caller_user_id": getattr(request, "caller_user_id", ""),
            }
        )
        if self._raises is not None:
            raise self._raises
        return _DomainJsonResponse(json_payload=json.dumps(self._conventions))


def _stub_factory(stub: _StubStub) -> Any:
    """Wrap an instance into a factory the assembler can call."""

    def factory() -> _StubStub:
        return stub

    return factory


# ---------------------------------------------------------------------------
# Convention found → injected as convention_text
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_uses_commit_message_format_description_when_present() -> None:
    description = (
        "Header MUST start with [TICKET-XXX] and be no longer than 60 chars."
    )
    stub = _StubStub(
        conventions=[
            _conv("no-smart-api-gateway", "Gateway is a thin proxy."),
            _conv("commit-message-format", description),
            _conv("verify-before-claiming-results", "Always verify."),
        ],
    )
    prompt = await assemble_commit_message_prompt(
        project_id="proj-1",
        diff=SAMPLE_DIFF,
        graph_stub_factory=_stub_factory(stub),
    )
    assert description in prompt
    # Built-in fallback paragraph must NOT appear when project convention
    # is supplied — the project rule wins per T8.1 builder semantics.
    assert "Conventional Commits 1.0.0" not in prompt
    # Stub was actually called.
    assert stub.calls == [{"project_id": "proj-1", "caller_user_id": ""}]


# ---------------------------------------------------------------------------
# Convention NOT found → fallback (no convention_text → built-in paragraph)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_falls_back_when_convention_missing_in_project() -> None:
    stub = _StubStub(
        conventions=[
            _conv("no-smart-api-gateway", "thin proxy"),
            _conv("verify-before-claiming-results", "verify"),
        ],
    )
    prompt = await assemble_commit_message_prompt(
        project_id="proj-1",
        diff=SAMPLE_DIFF,
        graph_stub_factory=_stub_factory(stub),
    )
    # Fallback paragraph from build_commit_message_prompt's _FALLBACK_CONVENTION.
    assert "Conventional Commits" in prompt


@pytest.mark.asyncio
async def test_falls_back_when_project_has_no_conventions() -> None:
    stub = _StubStub(conventions=[])
    prompt = await assemble_commit_message_prompt(
        project_id="proj-1",
        diff=SAMPLE_DIFF,
        graph_stub_factory=_stub_factory(stub),
    )
    assert "Conventional Commits" in prompt


# ---------------------------------------------------------------------------
# Graph failure → fallback (always)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_falls_back_on_graph_unavailable() -> None:
    stub = _StubStub(raises=GRPCError(Status.UNAVAILABLE, "graph down"))
    prompt = await assemble_commit_message_prompt(
        project_id="proj-1",
        diff=SAMPLE_DIFF,
        graph_stub_factory=_stub_factory(stub),
    )
    assert "Conventional Commits" in prompt


@pytest.mark.asyncio
async def test_falls_back_on_unexpected_exception() -> None:
    """Any other exception (json decode, attribute error, network blip)
    must NOT propagate — the click must succeed with the fallback."""
    stub = _StubStub(raises=RuntimeError("something broke"))
    prompt = await assemble_commit_message_prompt(
        project_id="proj-1",
        diff=SAMPLE_DIFF,
        graph_stub_factory=_stub_factory(stub),
    )
    assert "Conventional Commits" in prompt


@pytest.mark.asyncio
async def test_falls_back_on_malformed_json_payload() -> None:
    """If json_payload is not valid JSON, fall back rather than crashing."""

    class _BadJsonStub:
        async def get_project_conventions(
            self, request: Any
        ) -> _DomainJsonResponse:
            return _DomainJsonResponse(json_payload="this is not json")

    prompt = await assemble_commit_message_prompt(
        project_id="proj-1",
        diff=SAMPLE_DIFF,
        graph_stub_factory=cast(GraphStubFactory, lambda: _BadJsonStub()),
    )
    assert "Conventional Commits" in prompt


@pytest.mark.asyncio
async def test_falls_back_when_payload_is_not_a_list() -> None:
    """get_project_conventions returns a list — anything else is a bug
    upstream, but the assembler must degrade to fallback rather than
    blow up."""

    class _DictStub:
        async def get_project_conventions(
            self, request: Any
        ) -> _DomainJsonResponse:
            return _DomainJsonResponse(json_payload=json.dumps({"not": "a list"}))

    prompt = await assemble_commit_message_prompt(
        project_id="proj-1",
        diff=SAMPLE_DIFF,
        graph_stub_factory=cast(GraphStubFactory, lambda: _DictStub()),
    )
    assert "Conventional Commits" in prompt


# ---------------------------------------------------------------------------
# Recent commits forwarding
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_recent_commits_forwarded_into_prompt() -> None:
    stub = _StubStub(conventions=[])
    recent = ["feat(x): one", "fix(y): two", "chore: three"]
    prompt = await assemble_commit_message_prompt(
        project_id="proj-1",
        diff=SAMPLE_DIFF,
        recent_commits=recent,
        graph_stub_factory=_stub_factory(stub),
    )
    for msg in recent:
        assert msg in prompt


# ---------------------------------------------------------------------------
# Diff validation surfaces from the builder
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_empty_diff_raises_value_error() -> None:
    """Empty diff is a true caller bug (no staged changes to summarise)
    — the assembler must NOT swallow it and must NOT call graph either."""
    stub = _StubStub(conventions=[])
    with pytest.raises(ValueError, match="diff"):
        await assemble_commit_message_prompt(
            project_id="proj-1",
            diff="",
            graph_stub_factory=_stub_factory(stub),
        )
    # Fail-fast: graph must not have been called for an empty diff.
    assert stub.calls == []


# ---------------------------------------------------------------------------
# caller_user_id forwarding (so draft conventions are excluded)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_caller_user_id_forwarded_for_draft_filtering() -> None:
    """``ProjectRequest.caller_user_id`` controls draft-convention
    visibility (graph-service convention: empty = non-drafts only).
    The assembler must forward whatever the caller supplies so that
    a per-user draft of `commit-message-format` actually wins for that
    user when present."""
    stub = _StubStub(conventions=[])
    await assemble_commit_message_prompt(
        project_id="proj-1",
        diff=SAMPLE_DIFF,
        caller_user_id="user-42",
        graph_stub_factory=_stub_factory(stub),
    )
    assert stub.calls == [{"project_id": "proj-1", "caller_user_id": "user-42"}]

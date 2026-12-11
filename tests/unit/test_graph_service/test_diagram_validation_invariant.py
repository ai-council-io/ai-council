"""The validation invariant: a stored body is a body that renders (ADR-054).

A broken diagram is not a graph problem until a human opens the entry weeks
later and finds a red box where the architecture was supposed to be. So the
rule is enforced where bodies are written — in graph-service — and not in
api-gateway, which the curator and the orchestrator go around.

This file pins the policy of every writer that can put a diagram into a body.
If a new writer appears, it belongs here, with an explicit answer to: does it
validate, and if not, why not?

    create_knowledge   validates (fresh-node path)
    update_knowledge   validates (and resolves the format from the stored row)
    _upsert_existing_entry -> update_knowledge (MCP store_knowledge lands here)
    merge_knowledge    validates the concatenation against the target's format
    import_knowledge   does NOT validate, deliberately: it copies bodies from
                       another project verbatim, and rewriting them would move
                       content_hash away from the hash rag-service computed over
                       the source bundle, turning identical entries into
                       "conflicts" in the copy preview. The backfill sweep
                       stamps imported entries instead.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock

import pytest
from graph_service.diagram_validation import (
    STATE_FIXED,
    STATE_UNVALIDATED,
    STATE_VALID,
    InvalidDiagramError,
    NullDiagramValidator,
    ValidationOutcome,
)
from graph_service.domain.knowledge.entries import create_knowledge, update_knowledge
from graph_service.domain.knowledge.imports import import_knowledge
from graph_service.domain.knowledge.merge import merge_knowledge
from graph_service.domain.knowledge.revalidation import revalidate_knowledge

from tests.graph_query_doubles import with_write_transactions

PID = "proj-1"
FQN = "proj-1::knowledge/diagram/abc"

BROKEN = 'flowchart TB\n  A["gates on \\"UP\\""] --> B'
FIXED = 'flowchart TB\n  A["gates on #quot;UP#quot;"] --> B'


class RecordingValidator:
    """Validator that records what it was asked and answers as instructed."""

    def __init__(
        self,
        outcome: ValidationOutcome | None = None,
        raises: InvalidDiagramError | None = None,
    ) -> None:
        self.calls: list[tuple[str, str]] = []
        self._outcome = outcome
        self._raises = raises

    async def validate(self, content: str, fmt: str) -> ValidationOutcome:
        self.calls.append((content, fmt))
        if self._raises is not None:
            raise self._raises
        if self._outcome is not None:
            return self._outcome
        return ValidationOutcome(content=content, fmt=fmt, state=STATE_VALID)


def _repaired() -> ValidationOutcome:
    return ValidationOutcome(
        content=FIXED,
        fmt="mermaid",
        state=STATE_FIXED,
        fixes=[{"rule": "backslash-quote", "message": "Replaced 2 escaped quotes."}],
    )


def _stored_props(repo: AsyncMock) -> dict[str, Any]:
    """Properties carried by the last node write this repo received."""
    for call in reversed(repo.upsert_node.await_args_list):
        return dict(call.args[2])
    pytest.fail("no node was written")


def _set_params(repo: AsyncMock, key: str = "content") -> dict[str, Any]:
    """Parameters carried by the last write this repo received that set ``key``."""
    for call in reversed(repo.query.await_args_list):
        if key in call.kwargs:
            return dict(call.kwargs)
    pytest.fail(f"no write carried a {key}")


@pytest.fixture
def repo() -> AsyncMock:
    r = AsyncMock()
    r.query.return_value = []
    return r


@pytest.fixture
def markdown_repo() -> AsyncMock:
    """A repo holding one live MARKDOWN note (prose, no diagram)."""
    r = AsyncMock()
    r.query.return_value = [{
        "fqn": FQN,
        "type": "note",
        "title": "Note",
        "content": "Just prose.",
        "format": "markdown",
        "tags": "[]",
        "affected_patterns": "[]",
        "author_ids": "[]",
        "deleted_at": None,
    }]
    return r


@pytest.fixture
def existing_repo() -> AsyncMock:
    """A repo holding one live mermaid entry."""
    r = AsyncMock()
    row = {
        "fqn": FQN,
        "type": "diagram",
        "title": "Flow",
        "content": BROKEN,
        "format": "mermaid",
        "tags": "[]",
        "affected_patterns": "[]",
        "author_ids": "[]",
        "deleted_at": None,
    }
    r.query.return_value = [row]
    return r


class TestCreate:
    async def test_the_body_is_validated_and_the_repair_is_what_gets_stored(
        self, repo: AsyncMock,
    ) -> None:
        validator = RecordingValidator(_repaired())

        result = await create_knowledge(
            repo, PID, "diagram", "Flow", BROKEN, fmt="mermaid", validator=validator,
        )

        assert validator.calls == [(BROKEN, "mermaid")]
        assert _stored_props(repo)["content"] == FIXED
        # The caller re-indexes this into Qdrant — hand it the body we stored,
        # not the one we were given.
        assert result["content"] == FIXED
        assert result["fixes"] == _repaired().fixes
        assert result["validation_state"] == STATE_FIXED

    async def test_a_diagram_that_cannot_be_repaired_is_not_stored(
        self, repo: AsyncMock,
    ) -> None:
        validator = RecordingValidator(raises=InvalidDiagramError("line 2: broken"))

        with pytest.raises(InvalidDiagramError):
            await create_knowledge(
                repo, PID, "diagram", "Flow", BROKEN, fmt="mermaid", validator=validator,
            )

        repo.upsert_node.assert_not_awaited()

    async def test_validation_state_is_stamped_but_stays_out_of_the_content_hash(
        self, repo: AsyncMock,
    ) -> None:
        """The stamp says how we looked at the body, not what it says — so an
        entry stored while the sidecar was down must not read as a body edit
        once it is revalidated."""
        unvalidated = ValidationOutcome(
            content=BROKEN, fmt="mermaid", state=STATE_UNVALIDATED,
        )
        await create_knowledge(
            repo, PID, "diagram", "Flow", BROKEN, fmt="mermaid",
            validator=RecordingValidator(unvalidated),
        )
        first = _stored_props(repo)

        repo.upsert_node.reset_mock()
        await create_knowledge(
            repo, PID, "diagram", "Flow", BROKEN, fmt="mermaid",
            validator=RecordingValidator(
                ValidationOutcome(content=BROKEN, fmt="mermaid", state=STATE_VALID),
            ),
        )
        second = _stored_props(repo)

        assert first["validation_state"] == STATE_UNVALIDATED
        assert second["validation_state"] == STATE_VALID
        assert first["content_hash"] == second["content_hash"]


class TestUpdate:
    async def test_a_content_edit_without_a_format_validates_against_the_stored_format(
        self, existing_repo: AsyncMock,
    ) -> None:
        """The normal edit from both the UI and MCP sends content and no format.
        Validating it as markdown would wave every broken diagram through."""
        validator = RecordingValidator(_repaired())

        await update_knowledge(
            existing_repo, PID, FQN, content=BROKEN, validator=validator,
        )

        assert validator.calls == [(BROKEN, "mermaid")]

    async def test_a_format_switch_without_content_revalidates_the_stored_body(
        self, existing_repo: AsyncMock,
    ) -> None:
        """Flipping a note to mermaid makes its existing body a diagram — which
        is the moment it has to be able to render."""
        validator = RecordingValidator()

        await update_knowledge(existing_repo, PID, FQN, fmt="mermaid", validator=validator)

        assert validator.calls == [(BROKEN, "mermaid")]

    async def test_a_repair_is_written_even_though_the_caller_never_sent_content(
        self, existing_repo: AsyncMock,
    ) -> None:
        result = await update_knowledge(
            existing_repo, PID, FQN, fmt="mermaid",
            validator=RecordingValidator(_repaired()),
        )

        assert _set_params(existing_repo)["content"] == FIXED
        assert result["fixes"]

    async def test_a_format_downgrade_is_written_even_when_the_stored_format_matches_it(
        self, markdown_repo: AsyncMock,
    ) -> None:
        """An author flips a markdown NOTE to 'mermaid'. The validator downgrades it
        back to markdown — and the old code compared that verdict against the STORED
        format ('markdown'), found them equal, and skipped the write. The caller's
        'mermaid' was written over prose: format=mermaid on a body that is not a
        diagram, reported to the UI as "auto-repaired", rendered as a red parse box.
        The exact failure this feature exists to prevent, from the ordinary edit form.
        """
        downgraded = ValidationOutcome(
            content="Just prose.", fmt="markdown", state=STATE_VALID,
            fixes=[{"rule": "format-downgraded", "message": "Stored as markdown."}],
        )

        await update_knowledge(
            markdown_repo, PID, FQN, fmt="mermaid",
            validator=RecordingValidator(downgraded),
        )

        assert _set_params(markdown_repo, "fmt")["fmt"] == "markdown"

    async def test_a_metadata_only_edit_does_not_call_the_validator(
        self, existing_repo: AsyncMock,
    ) -> None:
        """Retagging an entry must not pay for a round-trip, nor rewrite a body
        the caller never touched."""
        validator = RecordingValidator()

        await update_knowledge(
            existing_repo, PID, FQN, tags=["new"], validator=validator,
        )

        assert validator.calls == []


class TestMerge:
    async def test_the_concatenation_is_validated_against_the_targets_format(
        self, existing_repo: AsyncMock,
    ) -> None:
        validator = RecordingValidator()

        await merge_knowledge(
            existing_repo, PID, FQN, [], "merged body", validator=validator,
        )

        assert validator.calls == [("merged body", "mermaid")]

    async def test_a_format_downgrade_is_persisted_with_a_matching_hash(
        self, existing_repo: AsyncMock,
    ) -> None:
        """Absorbing a sibling turns a diagram into markdown carrying fences. If
        the node kept format=mermaid, content_hash — which is computed over the
        format — would describe a node that no longer exists."""
        downgraded = ValidationOutcome(
            content="```mermaid\nflowchart TB\n  A --> B\n```",
            fmt="markdown",
            state=STATE_VALID,
        )

        await merge_knowledge(
            existing_repo, PID, FQN, [], "merged", validator=RecordingValidator(downgraded),
        )

        params = _set_params(existing_repo)
        assert params["fmt"] == "markdown"
        assert params["content"] == downgraded.content


class TestRevalidateSweep:
    """The catch-up sweep. Its whole value is that it can be run without fear —
    which it cannot be if it rewrites metadata on everything it merely looked at."""

    @staticmethod
    def _repo_with(rows: list[dict[str, Any]]) -> AsyncMock:
        r = AsyncMock()
        r.query.return_value = rows
        return r

    async def test_a_repaired_body_is_written_and_returned_for_reindexing(self) -> None:
        repo = AsyncMock()
        repo.query.side_effect = [
            [{
                "fqn": FQN, "type": "diagram", "title": "Flow", "content": BROKEN,
                "format": "mermaid", "tags": "[]", "affected_patterns": "[]",
                "validation_state": None,
            }],
            [],  # the write
        ]

        result = await revalidate_knowledge(
            repo, PID, validator=RecordingValidator(_repaired()),
        )

        assert result["checked"] == 1
        assert result["repaired"][0]["fqn"] == FQN
        # The caller re-indexes the vector, so it needs the body that was stored.
        assert result["repaired"][0]["content"] == FIXED
        assert _set_params(repo)["content"] == FIXED

    async def test_a_clean_entry_is_not_rewritten_and_keeps_its_updated_at(self) -> None:
        """A sweep that bumped updated_at on every clean entry would leave the whole
        knowledge list reading 'updated just now' and destroy the one signal that says
        which entries are actually moving."""
        repo = AsyncMock()
        repo.query.side_effect = [
            [{
                "fqn": FQN, "type": "diagram", "title": "Flow", "content": FIXED,
                "format": "mermaid", "tags": "[]", "affected_patterns": "[]",
                "validation_state": STATE_VALID,
            }],
        ]

        result = await revalidate_knowledge(
            repo, PID,
            validator=RecordingValidator(
                ValidationOutcome(content=FIXED, fmt="mermaid", state=STATE_VALID),
            ),
        )

        assert result["checked"] == 1
        assert result["repaired"] == []
        # One query total: the SELECT. Nothing was written.
        assert repo.query.await_count == 1

    async def test_the_sweep_never_touches_author_ids(self) -> None:
        """Re-checking a diagram is not authorship. Running the sweep must not quietly
        make the operator a co-author of every diagram in the project."""
        repo = AsyncMock()
        repo.query.side_effect = [
            [{
                "fqn": FQN, "type": "diagram", "title": "Flow", "content": BROKEN,
                "format": "mermaid", "tags": "[]", "affected_patterns": "[]",
                "validation_state": None,
            }],
            [],
        ]

        await revalidate_knowledge(repo, PID, validator=RecordingValidator(_repaired()))

        for call in repo.query.await_args_list:
            assert "author_ids" not in call.kwargs
            assert "author_ids" not in str(call.args)

    async def test_one_broken_diagram_does_not_abort_the_sweep(self) -> None:
        repo = AsyncMock()
        repo.query.side_effect = [
            [
                {
                    "fqn": "a", "type": "diagram", "title": "Bad", "content": BROKEN,
                    "format": "mermaid", "tags": "[]", "affected_patterns": "[]",
                    "validation_state": None,
                },
                {
                    "fqn": "b", "type": "diagram", "title": "Good", "content": BROKEN,
                    "format": "mermaid", "tags": "[]", "affected_patterns": "[]",
                    "validation_state": None,
                },
            ],
            [],
        ]

        class _FirstOneExplodes:
            def __init__(self) -> None:
                self.n = 0

            async def validate(self, content: str, fmt: str) -> ValidationOutcome:
                self.n += 1
                if self.n == 1:
                    raise InvalidDiagramError("line 2: broken")
                return _repaired()

        result = await revalidate_knowledge(repo, PID, validator=_FirstOneExplodes())

        assert result["checked"] == 2
        assert [b["fqn"] for b in result["broken"]] == ["a"]
        assert [r["fqn"] for r in result["repaired"]] == ["b"]

    async def test_entries_with_no_diagram_are_skipped_entirely(self) -> None:
        repo = self._repo_with([{
            "fqn": FQN, "type": "note", "title": "Note", "content": "Just prose.",
            "format": "markdown", "tags": "[]", "affected_patterns": "[]",
            "validation_state": None,
        }])
        validator = RecordingValidator()

        result = await revalidate_knowledge(repo, PID, validator=validator)

        assert result["checked"] == 0
        assert validator.calls == []


class TestImportIsDeliberatelyExempt:
    async def test_import_does_not_validate(self, repo: AsyncMock) -> None:
        """Not an oversight — see the module docstring. Bodies arrive from another
        project and must keep the hash identity rag-service computed for them."""
        assert "validator" not in import_knowledge.__code__.co_varnames

    async def test_an_imported_diagram_is_stamped_unvalidated_not_valid(
        self, repo: AsyncMock,
    ) -> None:
        """Not validating is the decision; claiming the body is VALID is not. Nobody
        looked at it — the sweep will. Stamping it 'valid' would be the exact lie this
        feature exists to stop telling."""
        repo.query.return_value = [{
            "final_fqn": FQN, "was_renamed": False, "was_overwritten": False,
            "was_adopted": False, "was_unchanged": False,
        }]

        await import_knowledge(
            with_write_transactions(repo),
            project_id=PID,
            target_fqn=FQN,
            source_fqn="other::knowledge/diagram/x",
            entry_type="diagram",
            title="Flow",
            content=BROKEN,
            fmt="mermaid",
            tags=[],
            affected_patterns=[],
            author_ids=[],
        )

        props = next(
            dict(c.kwargs["on_create_props"])
            for c in reversed(repo.query.await_args_list)
            if "on_create_props" in c.kwargs
        )
        assert props["validation_state"] == STATE_UNVALIDATED


class TestNoValidatorConfigured:
    async def test_a_body_nobody_looked_at_is_stamped_unvalidated_not_valid(
        self, repo: AsyncMock,
    ) -> None:
        """The default. It must not claim the body is clean — that is the lie the
        whole feature exists to stop telling."""
        await create_knowledge(
            repo, PID, "diagram", "Flow", BROKEN, fmt="mermaid",
            validator=NullDiagramValidator(),
        )

        assert _stored_props(repo)["validation_state"] == STATE_UNVALIDATED

    async def test_a_body_with_no_diagram_in_it_is_valid_without_asking_anyone(
        self, repo: AsyncMock,
    ) -> None:
        await create_knowledge(
            repo, PID, "note", "Note", "Plain prose.", fmt="markdown",
            validator=NullDiagramValidator(),
        )

        assert _stored_props(repo)["validation_state"] == STATE_VALID

"""The validator client's policy: what happens to a body in each verdict.

The rules being pinned here all exist to keep one promise — a knowledge write
never loses knowledge — while still refusing to call a body clean when nobody
checked it.
"""

from __future__ import annotations

from typing import Any

import pytest
from graph_service.diagram_validation import (
    STATE_FIXED,
    STATE_UNVALIDATED,
    STATE_VALID,
    HttpDiagramValidator,
    InvalidDiagramError,
    NullDiagramValidator,
    needs_validation,
    render_report,
)

MERMAID = 'flowchart TB\n  A["x"] --> B'


class FakeValidator(HttpDiagramValidator):
    """The HTTP client with only the wire replaced."""

    def __init__(self, verdict: dict[str, Any] | None = None, boom: Exception | None = None) -> None:
        super().__init__("http://validator:8080")
        self._verdict = verdict
        self._boom = boom
        self.calls = 0

    async def _post(self, content: str, fmt: str) -> dict[str, Any]:  # type: ignore[override]
        self.calls += 1
        if self._boom is not None:
            raise self._boom
        assert self._verdict is not None
        return self._verdict


class TestTrigger:
    def test_a_mermaid_entry_is_validated(self) -> None:
        assert needs_validation(MERMAID, "mermaid") is True

    def test_a_markdown_note_holding_a_mermaid_fence_is_validated_too(self) -> None:
        """The entry's format is not the whole story: Markdown.tsx renders a fence
        inside ANY body, so a broken fence in a plain note fails identically."""
        assert needs_validation("Intro\n\n```mermaid\nflowchart TB\n```", "markdown") is True

    def test_prose_is_not_sent_anywhere(self) -> None:
        assert needs_validation("Just a decision record.", "markdown") is False

    def test_prose_that_merely_mentions_the_fence_marker_is_not_a_diagram(self) -> None:
        """A fence is a LINE, not the marker appearing anywhere. This project's own ADR
        text mentions ```mermaid in prose; a substring test would stamp every such note
        'unvalidated' and hang an amber badge on it."""
        assert needs_validation(
            "The renderer treats a ```mermaid fence as a diagram.", "markdown",
        ) is False

    async def test_a_body_with_no_diagram_never_reaches_the_wire(self) -> None:
        validator = FakeValidator(verdict={"valid": True})

        outcome = await validator.validate("Just prose.", "markdown")

        assert validator.calls == 0
        assert outcome.state == STATE_VALID


class TestVerdicts:
    async def test_a_repaired_body_comes_back_repaired_and_stamped_fixed(self) -> None:
        fixes = [{"rule": "bare-comment", "message": "Removed 1 empty '%%' line."}]
        validator = FakeValidator({"valid": True, "content": MERMAID, "fixes": fixes})

        outcome = await validator.validate("%%\n" + MERMAID, "mermaid")

        assert outcome.content == MERMAID
        assert outcome.state == STATE_FIXED
        assert outcome.fixes == fixes
        assert outcome.was_fixed is True

    async def test_a_fenced_body_labelled_mermaid_is_relabelled_markdown(self) -> None:
        """The format is a property of the BODY, not of the label the caller attached.
        A body carrying ```mermaid fences IS markdown holding a diagram — which is what
        a curator merge produces. Leaving it labelled `mermaid` is not cosmetic: the
        format feeds knowledge_content_hash, and the NEXT merge keys off that label and
        wraps the already-fenced body in a second fence. Nested fences never parse, so
        the entry would fail every curation run forever.
        """
        fenced = "Intro\n\n```mermaid\nflowchart TB\n  A --> B\n```"
        validator = FakeValidator({"valid": True, "content": fenced, "fixes": []})

        outcome = await validator.validate(fenced, "mermaid")

        assert outcome.fmt == "markdown"
        assert outcome.content == fenced
        assert any(f["rule"] == "format-downgraded" for f in outcome.fixes)

    async def test_a_bare_chart_keeps_its_mermaid_format(self) -> None:
        validator = FakeValidator({"valid": True, "content": MERMAID, "fixes": []})

        outcome = await validator.validate(MERMAID, "mermaid")

        assert outcome.fmt == "mermaid"

    async def test_a_clean_body_is_stamped_valid_and_left_alone(self) -> None:
        validator = FakeValidator({"valid": True, "content": MERMAID, "fixes": []})

        outcome = await validator.validate(MERMAID, "mermaid")

        assert outcome.state == STATE_VALID
        assert outcome.was_fixed is False

    async def test_a_broken_diagram_is_rejected_with_a_report(self) -> None:
        validator = FakeValidator({
            "valid": False,
            "looksLikeDiagram": True,
            "error": {"line": 4, "column": 9, "message": "Parse error", "hint": "Unbalanced '[' / ']'."},
            "fixes": [],
        })

        with pytest.raises(InvalidDiagramError) as exc:
            await validator.validate(MERMAID, "mermaid")

        assert "line 4" in exc.value.report
        assert "Unbalanced" in exc.value.report

    async def test_prose_mislabelled_as_mermaid_is_stored_as_markdown_not_rejected(self) -> None:
        """Somebody left the format dropdown on 'mermaid'. Rejecting would throw
        away their writing over a wrong menu selection."""
        validator = FakeValidator({
            "valid": False,
            "looksLikeDiagram": False,
            "fenced": False,
            "error": {"message": "No diagram type detected"},
            "fixes": [],
        })

        outcome = await validator.validate("We chose gRPC because it is typed.", "mermaid")

        assert outcome.fmt == "markdown"
        assert outcome.content == "We chose gRPC because it is typed."
        assert outcome.state == STATE_VALID
        assert outcome.fixes[0]["rule"] == "format-downgraded"

    async def test_prose_inside_a_fence_is_rejected_not_downgraded(self) -> None:
        """The downgrade rescues a BARE body only. Markdown.tsx renders every
        ```mermaid fence through mermaid whatever the entry's format says, so a fence
        full of prose would still show a red box — on an entry we had just stamped
        'valid'. It has to be refused, naming the fence."""
        validator = FakeValidator({
            "valid": False,
            "looksLikeDiagram": False,
            "fenced": True,
            "error": {"message": "No diagram type detected"},
            "fixes": [],
        })

        with pytest.raises(InvalidDiagramError) as exc:
            await validator.validate("Intro\n\n```mermaid\nJust prose.\n```", "markdown")

        assert "fence" in exc.value.report.lower()


class TestDegradation:
    async def test_an_unreachable_validator_stores_the_body_and_admits_it_did_not_look(
        self,
    ) -> None:
        """Losing the knowledge is worse than storing a broken diagram. But the
        entry must not claim to be clean — a silent fail-open would quietly
        reintroduce exactly the bug this feature removes."""
        validator = FakeValidator(boom=OSError("connection refused"))

        outcome = await validator.validate(MERMAID, "mermaid")

        assert outcome.content == MERMAID
        assert outcome.state == STATE_UNVALIDATED

    async def test_the_null_validator_also_admits_it_did_not_look(self) -> None:
        outcome = await NullDiagramValidator().validate(MERMAID, "mermaid")

        assert outcome.state == STATE_UNVALIDATED
        assert outcome.content == MERMAID


class TestReport:
    def test_the_report_tells_the_author_where_what_and_how(self) -> None:
        report = render_report(
            {
                "line": 46,
                "column": 24,
                "message": "Expecting 'SQE', got 'STR'",
                "snippet": 'HC["gates on \\"UP\\""]\n       ^',
                "hint": "A quoted string ends where it was not expected.",
            },
            [{"rule": "bare-comment", "message": "Removed 1 empty '%%' comment line."}],
        )

        assert "NOT stored" in report
        assert "line 46, column 24" in report
        assert "Expecting 'SQE', got 'STR'" in report
        assert "Cause: A quoted string ends" in report
        # The fixes we managed to apply are still reported — they are edits the
        # author should keep in the next attempt.
        assert "Removed 1 empty '%%' comment line." in report
        assert "#quot;" in report

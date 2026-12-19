"""Unit tests for knowledge entry domain logic (CRUD helpers, parsing, linking)."""

from __future__ import annotations

import json
import re
from datetime import datetime
from unittest.mock import AsyncMock, patch

import pytest
from ai_council_proto.ai_council.graph.v1 import CreateKnowledgeRequest
from graph_service.domain.knowledge.entries import create_knowledge
from graph_service.domain.knowledge.line_edits import EditBasis
from graph_service.domain.knowledge.merge import (
    _collect_source_metadata,
    _Merged,
    _soft_delete_sources,
    _Union,
    _update_merge_target,
    _verify_active_entry,
)
from graph_service.domain.knowledge.node_props import _build_knowledge_props
from graph_service.domain.knowledge.rows import _entry_from_row, _knowledge_fqn, _parse_tags
from graph_service.domain.pattern_matching import (
    ensure_valid_regex as _ensure_valid_regex,
)
from graph_service.domain.pattern_matching import (
    glob_to_regex as _glob_to_regex,
)
from graph_service.domain.pattern_matching import (
    normalize_pattern_for_match as _normalize_pattern_for_match,
)
from graph_service.domain.pattern_matching import (
    validate_regex as _validate_regex,
)
from grpclib.const import Status
from grpclib.exceptions import GRPCError

# ---------------------------------------------------------------------------
# _knowledge_fqn — UUID identity (NOT derived from the title)
# ---------------------------------------------------------------------------

_UUID_HEX_RE = re.compile(r"^[0-9a-f]{32}$")


class TestKnowledgeFqn:
    """FQN generation for knowledge entries — random UUID, title-independent."""

    def test_fqn_format(self) -> None:
        fqn = _knowledge_fqn("proj-1", "decision")
        prefix, _, slug = fqn.rpartition("/")
        assert prefix == "proj-1::knowledge/decision"
        assert _UUID_HEX_RE.match(slug), f"expected uuid hex suffix, got {slug!r}"

    def test_fqn_type_in_path(self) -> None:
        for entry_type in ("note", "diagram", "changelog"):
            fqn = _knowledge_fqn("abc", entry_type)
            assert fqn.startswith(f"abc::knowledge/{entry_type}/")
            assert _UUID_HEX_RE.match(fqn.rsplit("/", 1)[1])

    def test_fqn_is_unique_per_call(self) -> None:
        # Same args twice -> different FQNs (the whole point of UUID identity).
        assert _knowledge_fqn("p", "note") != _knowledge_fqn("p", "note")

    def test_cyrillic_titles_do_not_collide(self) -> None:
        # Regression: title is no longer part of the FQN at all, so two
        # different Cyrillic-titled notes can never share an FQN (the bug
        # that silently overwrote the first entry).
        fqns = {_knowledge_fqn("p", "note") for _ in range(50)}
        assert len(fqns) == 50


# ---------------------------------------------------------------------------
# _parse_tags
# ---------------------------------------------------------------------------


class TestParseTags:
    """Parse tags from various Neo4j value forms."""

    def test_list_passthrough(self) -> None:
        assert _parse_tags(["a", "b"]) == ["a", "b"]

    def test_json_string(self) -> None:
        assert _parse_tags('["tag1", "tag2"]') == ["tag1", "tag2"]

    def test_invalid_json(self) -> None:
        assert _parse_tags("not-json") == []

    def test_json_non_list(self) -> None:
        assert _parse_tags('{"key": "val"}') == []

    def test_empty_string(self) -> None:
        assert _parse_tags("") == []

    def test_none(self) -> None:
        assert _parse_tags(None) == []

    def test_integer(self) -> None:
        assert _parse_tags(42) == []


# ---------------------------------------------------------------------------
# _entry_from_row
# ---------------------------------------------------------------------------


class TestEntryFromRow:
    """Build entry dict from a Neo4j result row."""

    def test_minimal_row(self) -> None:
        row: dict = {
            "fqn": "p::knowledge/note/foo",
            "type": "note",
            "title": "Foo",
        }
        entry = _entry_from_row(row)
        assert entry["fqn"] == "p::knowledge/note/foo"
        assert entry["type"] == "note"
        assert entry["title"] == "Foo"
        assert entry["format"] == "markdown"  # default
        assert entry["tags"] == []
        assert entry["linked_count"] == 0
        assert "content" not in entry
        assert "deleted_at" not in entry

    def test_include_content(self) -> None:
        row: dict = {
            "fqn": "p::knowledge/decision/bar",
            "type": "decision",
            "title": "Bar",
            "content": "Some content",
            "affected_patterns": '["pat1"]',
        }
        entry = _entry_from_row(row, include_content=True)
        assert entry["content"] == "Some content"
        assert entry["affected_patterns"] == ["pat1"]

    def test_deleted_at_present(self) -> None:
        row: dict = {
            "fqn": "x",
            "type": "note",
            "title": "X",
            "deleted_at": "2026-01-01T00:00:00",
        }
        entry = _entry_from_row(row)
        assert entry["deleted_at"] == "2026-01-01T00:00:00"

    def test_deleted_at_absent(self) -> None:
        row: dict = {"fqn": "x", "type": "note", "title": "X"}
        entry = _entry_from_row(row)
        assert "deleted_at" not in entry

    def test_tags_from_json_string(self) -> None:
        row: dict = {
            "fqn": "f",
            "type": "note",
            "title": "F",
            "tags": '["architecture", "grpc"]',
            "linked_count": 3,
        }
        entry = _entry_from_row(row)
        assert entry["tags"] == ["architecture", "grpc"]
        assert entry["linked_count"] == 3


# ---------------------------------------------------------------------------
# _build_knowledge_props
# ---------------------------------------------------------------------------


class TestBuildKnowledgeProps:
    """Build Neo4j property dict for knowledge entries."""

    def test_all_fields(self) -> None:
        props = _build_knowledge_props(
            entry_type="decision",
            title="Use gRPC",
            content="We chose gRPC because...",
            fmt="markdown",
            tags=["arch", "grpc"],
            affected_patterns=[".*Service.*"],
            project_id="proj-1",
            now="2026-01-01T00:00:00",
        )
        assert props["type"] == "decision"
        assert props["title"] == "Use gRPC"
        assert props["content"] == "We chose gRPC because..."
        assert props["format"] == "markdown"
        assert json.loads(props["tags"]) == ["arch", "grpc"]
        assert json.loads(props["affected_patterns"]) == [".*Service.*"]
        assert props["project_id"] == "proj-1"
        assert props["created_at"] == "2026-01-01T00:00:00"
        # `updated_at` deliberately ignores the caller's `now` and is minted here as a real
        # temporal: it is what four ORDER BY clauses sort on, and Neo4j orders type GROUPS
        # before values, so a string-typed entry used to outrank every datetime-typed one
        # whatever instant it named. Shape, not value, is the contract — see
        # tests/unit/test_graph_service/test_one_timestamp_property_cannot_carry_two_types.py
        assert isinstance(props["updated_at"], datetime)
        assert not isinstance(props["updated_at"], str)

    def test_none_tags_defaults_to_empty(self) -> None:
        props = _build_knowledge_props(
            "note", "T", "C", "md", None, None, "p", "now",
        )
        assert json.loads(props["tags"]) == []
        assert json.loads(props["affected_patterns"]) == []


# ---------------------------------------------------------------------------
# _glob_to_regex / _validate_regex / _ensure_valid_regex
# ---------------------------------------------------------------------------


class TestGlobToRegex:
    """Glob-to-regex conversion."""

    def test_double_star(self) -> None:
        assert _glob_to_regex("src/**/*.py") == "src/.*/[^/]*.py"

    def test_single_star(self) -> None:
        assert _glob_to_regex("src/*.py") == "src/[^/]*.py"

    def test_question_mark(self) -> None:
        assert _glob_to_regex("file?.txt") == "file..txt"

    def test_no_wildcards(self) -> None:
        assert _glob_to_regex("literal") == "literal"


class TestValidateRegex:
    """Regex validation."""

    def test_valid_pattern(self) -> None:
        assert _validate_regex(".*Service.*") == ".*Service.*"

    def test_invalid_pattern(self) -> None:
        assert _validate_regex("[invalid") is None


class TestEnsureValidRegex:
    """Combined glob-or-regex validation."""

    def test_valid_regex_passthrough(self) -> None:
        assert _ensure_valid_regex(".*Service.*") == ".*Service.*"

    def test_glob_conversion(self) -> None:
        result = _ensure_valid_regex("src/**/*.py")
        assert result is not None
        assert ".*" in result

    def test_invalid_pattern_returns_none(self) -> None:
        assert _ensure_valid_regex("[") is None


class TestNormalizePatternForMatch:
    """Smart normalisation used by _link_to_entities.

    Bare strings should become substring-match anchored regex; explicit
    anchors should pass through; globs and existing regex should still work.
    Each case is verified by both shape (regex prefix/suffix) and behaviour
    (re.fullmatch against a sample FQN that must / must not match).
    """

    @staticmethod
    def _matches(regex: str, sample: str) -> bool:
        import re as _re  # local alias

        return _re.fullmatch(regex, sample) is not None

    # --- bare class name ----------------------------------------------------
    def test_bare_class_name_wraps_with_substring(self) -> None:
        result = _normalize_pattern_for_match("BookRepository")
        assert result is not None
        assert result.startswith(".*") and result.endswith(".*")
        assert self._matches(
            result,
            "proj::python_class/services.shop.domain.BookRepository",
        )
        assert self._matches(
            result,
            "proj::python_function/services.shop.uc.BookRepositoryFactory",
        )
        assert not self._matches(
            result,
            "proj::python_class/services.shop.domain.OrderRepository",
        )

    # --- bare dotted Python path -------------------------------------------
    def test_bare_dotted_python_path(self) -> None:
        result = _normalize_pattern_for_match("services.foo.bar")
        assert result is not None
        assert result == ".*::.*services\\.foo\\.bar.*"
        assert self._matches(
            result,
            "proj::python_module/services.foo.bar",
        )
        assert self._matches(
            result,
            "proj::python_function/services.foo.bar.do_thing",
        )
        # Dot must be escaped — should NOT match unrelated strings with same letters
        assert not self._matches(
            result,
            "proj::python_module/services_foo_bar",
        )

    # --- bare file path -----------------------------------------------------
    def test_bare_file_path_with_extension(self) -> None:
        result = _normalize_pattern_for_match(
            "services/orchestrator/activities/knowledge_gaps.py",
        )
        assert result is not None
        assert result.startswith(".*") and result.endswith(".*")
        assert self._matches(
            result,
            "proj::file/services/orchestrator/activities/knowledge_gaps.py",
        )
        # The .py dot is escaped — does NOT match arbitrary substitutions
        assert not self._matches(
            result,
            "proj::file/services/orchestrator/activities/knowledge_gapsxpy",
        )

    # --- glob form ----------------------------------------------------------
    def test_double_star_glob(self) -> None:
        result = _normalize_pattern_for_match("**/repository.py")
        assert result is not None
        assert ".*" in result
        assert self._matches(result, "proj::file/services/foo/repository.py")
        assert self._matches(result, "proj::file/repository.py")

    def test_single_star_glob(self) -> None:
        result = _normalize_pattern_for_match("*Service*")
        assert result is not None
        # Single `*` means "single segment" via glob conversion → [^/]*
        assert self._matches(result, "proj::python_class/foo.UserService")

    # --- already-regex passthrough -----------------------------------------
    def test_existing_wildcard_regex_passthrough(self) -> None:
        # Already wrapped with .*…*.*, should not be re-escaped or double-wrapped
        result = _normalize_pattern_for_match(".*Repository.*")
        assert result == ".*::.*Repository.*"
        assert self._matches(result, "proj::python_class/foo.BookRepository")

    def test_escaped_dots_passthrough(self) -> None:
        # Hand-escaped dots are the ONLY regex-ness here — must be detected
        # as regex and passed through, NOT re-escaped into ``\\\.`` (which
        # would require a literal backslash in the FQN and match nothing).
        result = _normalize_pattern_for_match("orchestrator_service\\.workflows\\.")
        assert result == ".*::.*orchestrator_service\\.workflows\\..*"
        assert self._matches(
            result,
            "proj::python_module/orchestrator_service.workflows.analyze_project",
        )
        assert not self._matches(
            result,
            "proj::python_module/orchestrator_serviceXworkflowsX",
        )

    def test_escaped_dots_with_alternation_passthrough(self) -> None:
        result = _normalize_pattern_for_match("api_gateway\\.(main|uuid_guard)")
        assert result is not None
        assert self._matches(result, "proj::python_module/api_gateway.main")
        assert self._matches(result, "proj::python_module/api_gateway.uuid_guard")
        assert not self._matches(result, "proj::python_module/api_gateway.other")

    def test_invalid_escape_returns_none(self) -> None:
        # A backslash routes to the regex branch; an invalid escape must be
        # rejected (None) rather than silently corrupted by re.escape.
        assert _normalize_pattern_for_match("foo\\qbar") is None

    def test_partial_wildcard_left_only(self) -> None:
        # .*Foo (only left wildcard) should get a right wildcard added
        result = _normalize_pattern_for_match(".*Foo")
        assert result is not None
        assert result.endswith(".*")
        assert self._matches(result, "proj::python_class/some.Foo")
        assert self._matches(result, "proj::python_class/some.FooBar")

    # --- explicit anchors ---------------------------------------------------
    def test_explicit_anchors_are_not_escaped(self) -> None:
        # An anchored pattern is hand-written regex: never escaped or globbed.
        # The author spelled the separator, so the caret is left where it is.
        result = _normalize_pattern_for_match("^proj::file/services/foo\\.py$")
        assert result == "^proj::file/services/foo\\.py$"
        assert self._matches(result, "proj::file/services/foo.py")
        assert not self._matches(result, "xproj::file/services/foo.py")

    def test_explicit_caret_only_still_gets_a_tail(self) -> None:
        """A caret without a ``$`` anchors the start, not the whole string.

        `=~` is a FULL match, so leaving `^proj::file/` untouched made it match
        the literal string "proj::file/" and nothing else — i.e. nothing at all.
        """
        result = _normalize_pattern_for_match("^proj::file/")
        assert result == "^proj::file/.*"
        assert self._matches(result, "proj::file/scripts/run.sh")

    def test_caret_without_a_separator_anchors_the_fqn_body(self) -> None:
        """Authors write what they see; the ``<project_id>::`` prefix is ours.

        Left verbatim, `^file/` could never match `<uuid>::file/…` — the
        convention was created, displayed, and bound to nothing.
        """
        result = _normalize_pattern_for_match("^file/scripts/")
        assert result == "^.*::file/scripts/.*"
        assert self._matches(result, "proj-uuid::file/scripts/run.sh")
        assert not self._matches(result, "proj-uuid::file/docs/run.sh")

    def test_trailing_anchor_keeps_substring_semantics_at_the_start(self) -> None:
        result = _normalize_pattern_for_match("file/.*\\.sh$")
        assert result == ".*::.*file/.*\\.sh$"
        assert self._matches(result, "proj-uuid::file/scripts/run.sh")
        assert not self._matches(result, "proj-uuid::file/scripts/run.py")

    # --- edge cases ---------------------------------------------------------
    def test_empty_string_returns_none(self) -> None:
        assert _normalize_pattern_for_match("") is None

    def test_whitespace_only_returns_none(self) -> None:
        assert _normalize_pattern_for_match("   \t\n  ") is None

    def test_invalid_regex_with_anchor_returns_none(self) -> None:
        # Power-user passthrough that fails to compile → None
        assert _normalize_pattern_for_match("^[unclosed") is None

    def test_pattern_with_special_chars_escaped(self) -> None:
        # Plain text with regex-special chars → must escape
        result = _normalize_pattern_for_match("foo+bar")
        assert result is not None
        assert "foo\\+bar" in result
        assert self._matches(result, "proj::file/foo+bar.txt")
        assert not self._matches(result, "proj::file/fobar.txt")

    def test_regression_bug_2026_04_14_file_path_now_matches(self) -> None:
        """The exact pattern from the verification session bug report.

        Before the fix, this pattern was passed through ``_ensure_valid_regex``
        unwrapped → fully anchored against the FQN → 0 matches. After the fix,
        ``_normalize_pattern_for_match`` wraps it with ``.*…*.*`` and escapes
        the literal ``.``/``/`` so it matches the corresponding file FQN.
        """
        pid = "a1000000-0000-4000-8000-000000000001"
        bug_pattern = (
            "services/orchestrator/src/orchestrator_service/"
            "activities/knowledge_gaps.py"
        )
        result = _normalize_pattern_for_match(bug_pattern)
        assert result is not None
        assert self._matches(
            result,
            f"{pid}::file/services/orchestrator/src/orchestrator_service/"
            f"activities/knowledge_gaps.py",
        )


# ---------------------------------------------------------------------------
# Async helpers (mocked repository)
# ---------------------------------------------------------------------------


@pytest.fixture
def mock_repo() -> AsyncMock:
    """Create a mock Neo4jRepository with an async query method."""
    repo = AsyncMock()
    repo.query = AsyncMock()
    return repo


class TestVerifyActiveEntry:
    """_verify_active_entry — check entry existence and soft-delete status."""

    @pytest.mark.asyncio
    async def test_entry_found_and_active(self, mock_repo: AsyncMock) -> None:
        mock_repo.query.return_value = [{"fqn": "f1", "type": "note", "title": "T"}]
        result = await _verify_active_entry(mock_repo, "proj", "f1")
        assert result is not None
        assert result["fqn"] == "f1"

    @pytest.mark.asyncio
    async def test_entry_not_found(self, mock_repo: AsyncMock) -> None:
        mock_repo.query.return_value = []
        result = await _verify_active_entry(mock_repo, "proj", "f1")
        assert result is None

    @pytest.mark.asyncio
    async def test_entry_deleted(self, mock_repo: AsyncMock) -> None:
        mock_repo.query.return_value = [
            {"fqn": "f1", "deleted_at": "2026-01-01T00:00:00"},
        ]
        result = await _verify_active_entry(mock_repo, "proj", "f1")
        assert result is None


class TestCollectSourceMetadata:
    """_collect_source_metadata — verify sources and accumulate patterns/tags."""

    @pytest.mark.asyncio
    async def test_all_sources_found(self, mock_repo: AsyncMock) -> None:
        mock_repo.query.side_effect = [
            [{"affected_patterns": '["pat1"]', "tags": '["t1"]'}],
            [{"affected_patterns": '["pat2"]', "tags": '["t2"]'}],
        ]
        union = _Union(set(), set(), set())
        verified, err = await _collect_source_metadata(mock_repo, "proj", ["src1", "src2"], union)
        assert err is None
        assert verified == ["src1", "src2"]
        assert union.patterns == {"pat1", "pat2"}
        assert union.tags == {"t1", "t2"}

    @pytest.mark.asyncio
    async def test_source_not_found(self, mock_repo: AsyncMock) -> None:
        mock_repo.query.side_effect = [
            [{"affected_patterns": "[]", "tags": "[]"}],
            [],  # second source missing
        ]
        verified, err = await _collect_source_metadata(
            mock_repo, "proj", ["src1", "src2"], _Union(set(), set(), set()),
        )
        assert err is not None
        assert "not found" in err["error"]
        assert verified == []


def _merged(
    content: str, title: str | None, tags: list[str], patterns: list[str], author_ids: list[str] | None = None,
) -> _Merged:
    return _Merged(
        content=content, title=title, tags=tags, patterns=patterns, content_hash="hash-of-the-merged-body",
        assembled_from=1, author_ids=author_ids,
    )


class TestUpdateMergeTarget:
    """_update_merge_target — build and execute SET clause."""

    @pytest.mark.asyncio
    async def test_update_with_title(self, mock_repo: AsyncMock) -> None:
        mock_repo.query.return_value = [
            {"fqn": "target", "type": "decision", "title": "New Title"},
        ]
        result = await _update_merge_target(
            mock_repo, "proj", "target",
            _merged("merged content", "New Title", ["t1"], ["p1"]),
            basis=EditBasis({}), now="2026-01-01",
        )
        assert result is not None
        assert result["fqn"] == "target"
        assert result["title"] == "New Title"
        # Verify the Cypher contains title SET
        call_args = mock_repo.query.call_args
        cypher = call_args[0][0]
        assert "k.title = $title" in cypher

    @pytest.mark.asyncio
    async def test_update_without_title(self, mock_repo: AsyncMock) -> None:
        mock_repo.query.return_value = [
            {"fqn": "target", "type": "note", "title": "Old"},
        ]
        await _update_merge_target(
            mock_repo, "proj", "target",
            _merged("merged content", None, ["t1"], ["p1"]),
            basis=EditBasis({}), now="2026-01-01",
        )
        call_args = mock_repo.query.call_args
        cypher = call_args[0][0]
        assert "k.title = $title" not in cypher

    @pytest.mark.asyncio
    async def test_update_no_rows_is_nothing_written(self, mock_repo: AsyncMock) -> None:
        """No row back: the target went or moved meanwhile — the caller answers a race, not a merge."""
        mock_repo.query.return_value = []
        result = await _update_merge_target(
            mock_repo, "proj", "target",
            _merged("content", None, [], []),
            basis=EditBasis({}), now="now",
        )
        assert result is None


class TestSoftDeleteSources:
    """_soft_delete_sources — soft-delete each source entry."""

    @pytest.mark.asyncio
    async def test_deletes_all_sources(self, mock_repo: AsyncMock) -> None:
        mock_repo.query.return_value = [{"fqn": "x", "deleted_at": "now"}]
        count = await _soft_delete_sources(
            mock_repo, "proj", ["s1", "s2", "s3"], "now",
        )
        assert count == 3
        assert mock_repo.query.call_count == 3

    @pytest.mark.asyncio
    async def test_empty_sources(self, mock_repo: AsyncMock) -> None:
        count = await _soft_delete_sources(mock_repo, "proj", [], "now")
        assert count == 0
        mock_repo.query.assert_not_called()


# ---------------------------------------------------------------------------
# Author attribution (author_ids)
# ---------------------------------------------------------------------------


class TestAuthorIdsInEntryFromRow:
    """author_ids parsing in _entry_from_row."""

    def test_author_ids_from_json_string(self) -> None:
        row: dict = {
            "fqn": "p::knowledge/note/x",
            "type": "note",
            "title": "X",
            "author_ids": '["uid-1", "uid-2"]',
        }
        entry = _entry_from_row(row)
        assert entry["author_ids"] == ["uid-1", "uid-2"]

    def test_author_ids_absent_defaults_empty(self) -> None:
        row: dict = {"fqn": "x", "type": "note", "title": "X"}
        entry = _entry_from_row(row)
        assert entry["author_ids"] == []

    def test_author_ids_none_defaults_empty(self) -> None:
        row: dict = {"fqn": "x", "type": "note", "title": "X", "author_ids": None}
        entry = _entry_from_row(row)
        assert entry["author_ids"] == []


class TestAuthorIdsInBuildKnowledgeProps:
    """author_ids storage in _build_knowledge_props."""

    def test_author_ids_stored_as_json(self) -> None:
        props = _build_knowledge_props(
            "note", "T", "C", "md", None, None, "p", "now",
            author_ids=["uid-1"],
        )
        assert json.loads(props["author_ids"]) == ["uid-1"]

    def test_none_author_ids_defaults_empty(self) -> None:
        props = _build_knowledge_props(
            "note", "T", "C", "md", None, None, "p", "now",
            author_ids=None,
        )
        assert json.loads(props["author_ids"]) == []

    def test_multiple_author_ids(self) -> None:
        props = _build_knowledge_props(
            "note", "T", "C", "md", None, None, "p", "now",
            author_ids=["uid-1", "uid-2", "uid-3"],
        )
        assert json.loads(props["author_ids"]) == ["uid-1", "uid-2", "uid-3"]


class TestAuthorAccumulation:
    """Author accumulation in update and merge operations."""

    @pytest.mark.asyncio
    async def test_collect_source_metadata_accumulates_author_ids(
        self, mock_repo: AsyncMock,
    ) -> None:
        mock_repo.query.side_effect = [
            [{"affected_patterns": "[]", "tags": "[]", "author_ids": '["u1"]'}],
            [{"affected_patterns": "[]", "tags": "[]", "author_ids": '["u2"]'}],
        ]
        union = _Union(set(), set(), set())
        verified, err = await _collect_source_metadata(mock_repo, "proj", ["s1", "s2"], union)
        assert err is None
        assert union.author_ids == {"u1", "u2"}

    @pytest.mark.asyncio
    async def test_update_merge_target_includes_author_ids(
        self, mock_repo: AsyncMock,
    ) -> None:
        mock_repo.query.return_value = [
            {"fqn": "target", "type": "note", "title": "T"},
        ]
        await _update_merge_target(
            mock_repo, "proj", "target",
            _merged("content", None, ["t1"], ["p1"], author_ids=["u1", "u2"]),
            basis=EditBasis({}), now="now",
        )
        call_args = mock_repo.query.call_args
        cypher = call_args[0][0]
        assert "k.author_ids = $author_ids" in cypher


class TestUpdateKnowledgeAuthorAccumulation:
    """update_knowledge — author accumulation with existing entry."""

    @pytest.mark.asyncio
    async def test_appends_new_author(self, mock_repo: AsyncMock) -> None:
        """Updating with a new author_id appends it to existing list."""
        from graph_service.domain.knowledge.entries import update_knowledge

        # GET_KNOWLEDGE_CYPHER returns existing entry with author_ids
        mock_repo.query.side_effect = [
            # First call: verify entry exists (GET_KNOWLEDGE_CYPHER)
            [{
                "fqn": "p::knowledge/note/x",
                "type": "note",
                "title": "X",
                "author_ids": '["u1"]',
            }],
            # Second call: the UPDATE SET query
            [{
                "fqn": "p::knowledge/note/x",
                "type": "note",
                "title": "X",
                "tags": "[]",
            }],
            # Third call: COUNT_DOCUMENTS_EDGES_CYPHER (post-update total)
            [{"linked": 0}],
        ]
        await update_knowledge(
            mock_repo, "proj", "p::knowledge/note/x",
            author_ids=["u2"],
        )
        # Verify SET clause includes merged author_ids
        update_call = mock_repo.query.call_args_list[1]
        cypher = update_call[0][0]
        assert "k.author_ids = $author_ids" in cypher
        # Merged: existing ["u1"] + new ["u2"] = ["u1", "u2"]
        params = update_call[1]
        assert json.loads(params["author_ids"]) == ["u1", "u2"]

    @pytest.mark.asyncio
    async def test_deduplicates_existing_author(self, mock_repo: AsyncMock) -> None:
        """Updating with same author_id does not create duplicates."""
        from graph_service.domain.knowledge.entries import update_knowledge

        mock_repo.query.side_effect = [
            [{
                "fqn": "p::knowledge/note/x",
                "type": "note",
                "title": "X",
                "author_ids": '["u1"]',
            }],
            [{"fqn": "p::knowledge/note/x", "type": "note", "title": "X", "tags": "[]"}],
            # COUNT_DOCUMENTS_EDGES_CYPHER (post-update total)
            [{"linked": 0}],
        ]
        await update_knowledge(
            mock_repo, "proj", "p::knowledge/note/x",
            author_ids=["u1"],
        )
        update_call = mock_repo.query.call_args_list[1]
        params = update_call[1]
        assert json.loads(params["author_ids"]) == ["u1"]


class TestUpdateKnowledgeLinkedCount:
    """update_knowledge — linked_count must reflect post-update total.

    Regression: omitting ``affected_patterns`` previously returned
    ``linked_count=0`` even when existing DOCUMENTS edges were
    preserved, which read as if the edges had been wiped.  The fix
    re-counts existing edges via COUNT_DOCUMENTS_EDGES_CYPHER when
    patterns are omitted so the response always shows the real total.
    """

    @pytest.mark.asyncio
    async def test_omitted_patterns_preserves_edges_and_returns_real_total(
        self, mock_repo: AsyncMock,
    ) -> None:
        """Omitting affected_patterns must NOT delete edges, and the
        response must report the actual edge count from the graph."""
        from graph_service.domain.knowledge.entries import update_knowledge
        from graph_service.domain.knowledge.linking import LINK_DOCUMENTS_CYPHER, LINK_DOCUMENTS_NO_LITERAL_CYPHER
        from graph_service.domain.knowledge.queries import RELEASE_DOCUMENTS_CYPHER

        mock_repo.query.side_effect = [
            # Phase 1: GET_KNOWLEDGE_CYPHER (verify entry exists)
            [{
                "fqn": "p::knowledge/note/x",
                "type": "note",
                "title": "X",
                "author_ids": "[]",
            }],
            # Phase 2: UPDATE SET (content-only edit)
            [{
                "fqn": "p::knowledge/note/x",
                "type": "note",
                "title": "X",
                "tags": "[]",
            }],
            # Phase 3: COUNT_DOCUMENTS_EDGES_CYPHER (post-update total)
            [{"linked": 42}],
        ]

        result = await update_knowledge(
            mock_repo, "proj", "p::knowledge/note/x",
            content="updated body",
            # affected_patterns intentionally omitted
        )

        assert result["linked_count"] == 42
        # No statement that replaces the entry's links may have been issued.
        for call in mock_repo.query.call_args_list:
            assert call[0][0] not in (
                LINK_DOCUMENTS_CYPHER, LINK_DOCUMENTS_NO_LITERAL_CYPHER, RELEASE_DOCUMENTS_CYPHER,
            ), "Omitting affected_patterns must not delete existing edges"

    @pytest.mark.asyncio
    async def test_provided_patterns_relinks_and_returns_relink_count(
        self, mock_repo: AsyncMock,
    ) -> None:
        """When affected_patterns is provided, edges are recreated via
        _link_to_entities and ``linked_count`` reflects that count
        (existing behaviour preserved)."""
        from graph_service.domain.knowledge.entries import update_knowledge

        mock_repo.query.side_effect = [
            # Phase 1: GET_KNOWLEDGE_CYPHER
            [{
                "fqn": "p::knowledge/note/x",
                "type": "note",
                "title": "X",
                "author_ids": "[]",
            }],
            # Phase 2: UPDATE SET
            [{
                "fqn": "p::knowledge/note/x",
                "type": "note",
                "title": "X",
                "tags": "[]",
            }],
            # Phase 3: per-pattern match COUNT (precision guard) — 7 ≤ cap, kept.
            [{"idx": 0, "cnt": 7}],
            # Phase 4: the link — the old :DOCUMENTS edges go inside it (ADR-193)
            [{"linked": 7}],
        ]

        result = await update_knowledge(
            mock_repo, "proj", "p::knowledge/note/x",
            affected_patterns=["FooBar"],
        )

        assert result["linked_count"] == 7


@pytest.mark.asyncio
class TestLinkToEntitiesCap:
    """The precision guard: a pattern matching too many entities is a topic word,
    not a reference, and creates NO :DOCUMENTS edges."""

    async def test_over_broad_pattern_dropped(self, mock_repo: AsyncMock) -> None:
        from graph_service.domain.knowledge.counting import _MAX_PATTERN_MATCHES
        from graph_service.domain.knowledge.linking import _link_to_entities

        mock_repo.query.side_effect = [
            [{"idx": 0, "cnt": _MAX_PATTERN_MATCHES + 100}],  # COUNT — over-broad
            [{"linked": 0}],  # the release: nothing kept, so the old edges go
        ]
        outcome = await _link_to_entities(
            mock_repo, "proj", "p::knowledge/note/x", ["examplepay"],
        )
        assert outcome.linked == 0
        # The link query was never issued — only COUNT + the release ran.
        from graph_service.domain.knowledge.queries import RELEASE_DOCUMENTS_CYPHER

        assert [c.args[0] for c in mock_repo.query.await_args_list][1:] == [RELEASE_DOCUMENTS_CYPHER]

    async def test_specific_pattern_kept(self, mock_repo: AsyncMock) -> None:
        from graph_service.domain.knowledge.linking import _link_to_entities

        mock_repo.query.side_effect = [
            [{"idx": 0, "cnt": 5}],  # COUNT — specific
            [{"linked": 5}],        # the link: old edges out, new edges in, one statement
        ]
        outcome = await _link_to_entities(
            mock_repo, "proj", "p::knowledge/note/x",
            ["raw_incremental_examplepay_payments"],
        )
        assert outcome.linked == 5
        assert mock_repo.query.await_count == 2

    async def test_mixed_keeps_specific_drops_broad(
        self, mock_repo: AsyncMock,
    ) -> None:
        from graph_service.domain.knowledge.counting import _MAX_PATTERN_MATCHES
        from graph_service.domain.knowledge.linking import _link_to_entities

        mock_repo.query.side_effect = [
            # COUNT — one query per pattern, so each is bounded by its own time (ADR-137)
            [{"idx": 0, "cnt": _MAX_PATTERN_MATCHES + 100}],  # pattern 0 broad
            [{"idx": 0, "cnt": 4}],                            # pattern 1 specific
            [{"linked": 4}],  # LINK (only the kept pattern)
        ]
        outcome = await _link_to_entities(
            mock_repo, "proj", "p::knowledge/note/x",
            ["examplepay", "raw_incremental_examplepay_payments"],
        )
        assert outcome.linked == 4
        # Only the specific pattern reached the link query — and it travels by the
        # author's spelling, which is what the edge is stamped with.
        link_call = mock_repo.query.await_args_list[2]
        assert link_call.kwargs["patterns"] == ["raw_incremental_examplepay_payments"]
        assert len(link_call.kwargs["regexes"]) == 1


# ---------------------------------------------------------------------------
# create_knowledge — UUID identity + upsert-by-title branching
# ---------------------------------------------------------------------------

_KN = "graph_service.domain.knowledge.entries"
# HK-7.31: the upsert-by-title search moved to its own module, so the call site a patch has to
# stand at moved with it.
_TITLE_ROAD = "graph_service.domain.knowledge.title_road"


class TestCreateKnowledgeIdentity:
    """upsert_by_title=False always mints a fresh, collision-proof node."""

    @pytest.mark.asyncio
    async def test_create_generates_uuid_fqn(self, mock_repo: AsyncMock) -> None:
        result = await create_knowledge(
            mock_repo, "proj", "note", "Любой заголовок", "content",
        )
        prefix, _, slug = result["fqn"].rpartition("/")
        assert prefix == "proj::knowledge/note"
        assert _UUID_HEX_RE.match(slug)
        mock_repo.upsert_node.assert_awaited_once()
        label, fqn, _props = mock_repo.upsert_node.await_args.args
        assert label == "KnowledgeEntry"
        assert fqn == result["fqn"]

    @pytest.mark.asyncio
    async def test_two_creates_same_cyrillic_title_distinct_fqns(
        self, mock_repo: AsyncMock,
    ) -> None:
        # Regression for the reported data loss: two notes with the SAME
        # Cyrillic title+type must not share an FQN. Before the fix both
        # slugified to ".../note/" and the second MERGE clobbered the first.
        r1 = await create_knowledge(
            mock_repo, "proj", "note", "Наследования шаблонных требований", "a",
        )
        r2 = await create_knowledge(
            mock_repo, "proj", "note", "Наследования шаблонных требований", "b",
        )
        assert r1["fqn"] != r2["fqn"]

    @pytest.mark.asyncio
    async def test_upsert_false_does_not_look_up(self, mock_repo: AsyncMock) -> None:
        with patch(f"{_TITLE_ROAD}._find_entry_by_title_type") as find:
            await create_knowledge(
                mock_repo, "proj", "note", "T", "c", upsert_by_title=False,
            )
            find.assert_not_called()


def _lookup(*, fqn: str = "", was_deleted: bool = False, blocked_by_source: str = "") -> object:
    """A `_find_entry_by_title_type` answer, built through the real type.

    Constructed rather than faked with a tuple: the lookup grew a third answer
    ("a same-titled entry exists but belongs to another source", AF-147), and a
    test that hand-rolls the shape would keep passing while the caller reads a
    field the fake never carries.
    """
    from graph_service.domain.knowledge.rows import _TitleLookup

    return _TitleLookup(fqn=fqn, was_deleted=was_deleted, blocked_by_source=blocked_by_source)


class TestCreateKnowledgeUpsert:
    """upsert_by_title=True reuses an existing (title, type) entry."""

    @pytest.mark.asyncio
    async def test_upsert_updates_existing_active(self, mock_repo: AsyncMock) -> None:
        sentinel = {"fqn": "existing", "upserted": True}
        with (
            patch(
                f"{_TITLE_ROAD}._find_entry_by_title_type",
                AsyncMock(return_value=_lookup(fqn="existing")),
            ),
            patch(
                f"{_KN}._upsert_existing_entry",
                AsyncMock(return_value=sentinel),
            ) as upsert,
            patch(f"{_KN}._clear_deleted_at", AsyncMock()) as clear,
        ):
            result = await create_knowledge(
                mock_repo, "proj", "note", "T", "c", upsert_by_title=True,
            )
        assert result is sentinel
        clear.assert_not_called()                  # active entry: no restore
        mock_repo.upsert_node.assert_not_called()  # no new node minted
        assert upsert.await_args is not None
        assert upsert.await_args.kwargs["found"].was_deleted is False

    @pytest.mark.asyncio
    async def test_upsert_restores_soft_deleted(self, mock_repo: AsyncMock) -> None:
        with (
            patch(
                f"{_TITLE_ROAD}._find_entry_by_title_type",
                AsyncMock(return_value=_lookup(fqn="dead", was_deleted=True)),
            ),
            patch(
                f"{_KN}._upsert_existing_entry",
                AsyncMock(return_value={"fqn": "dead"}),
            ) as upsert,
            patch(f"{_KN}._clear_deleted_at", AsyncMock()) as clear,
        ):
            await create_knowledge(
                mock_repo, "proj", "note", "T", "c", upsert_by_title=True,
            )
        clear.assert_awaited_once_with(mock_repo, "dead")
        assert upsert.await_args is not None
        assert upsert.await_args.kwargs["found"].was_deleted is True

    @pytest.mark.asyncio
    async def test_upsert_not_found_creates_new(self, mock_repo: AsyncMock) -> None:
        with patch(
            f"{_TITLE_ROAD}._find_entry_by_title_type",
            AsyncMock(return_value=_lookup()),
        ):
            result = await create_knowledge(
                mock_repo, "proj", "note", "T", "c", upsert_by_title=True,
            )
        assert _UUID_HEX_RE.match(result["fqn"].rsplit("/", 1)[1])
        mock_repo.upsert_node.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_draft_mode_never_upserts(self, mock_repo: AsyncMock) -> None:
        # In draft mode upsert_by_title is ignored: always mint a fresh draft
        # node so a draft can never silently mutate a shared/published entry.
        with patch(f"{_TITLE_ROAD}._find_entry_by_title_type") as find:
            result = await create_knowledge(
                mock_repo, "proj", "note", "T", "c",
                upsert_by_title=True, is_draft=True, draft_owner_id="u1",
            )
        find.assert_not_called()
        mock_repo.upsert_node.assert_awaited_once()
        assert result.get("is_draft") is True
        assert _UUID_HEX_RE.match(result["fqn"].rsplit("/", 1)[1])

    @pytest.mark.asyncio
    async def test_a_draft_requires_an_owner_before_any_write(self, mock_repo: AsyncMock) -> None:
        from graph_service.servicer import GraphServiceImpl

        service = GraphServiceImpl(repository=mock_repo)
        with pytest.raises(GRPCError, match="draft_owner_id") as caught:
            await service.create_knowledge(CreateKnowledgeRequest(
                project_id="proj", title="A draft", content="body", is_draft="true", author_ids='["u1"]',
            ))

        assert caught.value.status is Status.INVALID_ARGUMENT
        mock_repo.upsert_node.assert_not_awaited()

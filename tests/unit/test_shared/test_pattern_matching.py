"""Unit tests for convention/knowledge pattern normalisation.

The rules here decide whether a user-written binding pattern ever matches
anything. Getting them wrong fails silently: the convention is created, the UI
shows it, and it simply never reaches an agent. Two live MUST conventions in
this project were bound to zero entities for exactly that reason.
"""

from __future__ import annotations

import re

import pytest
from ai_council_shared.pattern_matching import (
    PROJECT_FQN_SEPARATOR,
    normalize_pattern_for_match,
)

# Every FQN Neo4j stores has this shape; ``=~`` is a FULL match against it.
_FQN = f"proj-uuid{PROJECT_FQN_SEPARATOR}file/ai-council/scripts/hooks/kb-gate.sh"
_MODULE_FQN = f"proj-uuid{PROJECT_FQN_SEPARATOR}python_module/services.api.main"


def _matches(pattern: str, value: str, *, target: str = "fqn") -> bool:
    """Mirror Neo4j: the normalised regex is applied as a FULL match."""
    normalised = normalize_pattern_for_match(pattern, target=target)
    assert normalised is not None, f"pattern was rejected: {pattern!r}"
    return re.fullmatch(normalised, value) is not None


class TestAnchoredFqnPatterns:
    """``^`` anchors the FQN BODY, not the raw stored string.

    A stored FQN starts with ``<project_id>::``, which the author of a binding
    condition neither knows nor should have to spell. Passing an anchored
    pattern through verbatim — the old rule — meant ``^file/...`` could never
    match anything, and the convention silently bound to nothing.
    """

    def test_leading_anchor_matches_the_body(self) -> None:
        assert _matches(r"^file/", _FQN)

    def test_leading_anchor_still_anchors(self) -> None:
        # "scripts/" appears in the body, but not at its start.
        assert not _matches(r"^scripts/", _FQN)

    def test_trailing_anchor_no_longer_kills_the_prefix(self) -> None:
        """The regression that started this: a bare ``$`` bound nothing.

        With no leading ``^``, the pattern is a substring match — but the old
        rule treated ANY anchor as "hands off", so the ``<uuid>::`` prefix was
        never accounted for and the full match could not succeed.
        """
        assert _matches(r"file/.*\.sh$", _FQN)

    def test_both_anchors(self) -> None:
        assert _matches(r"^file/.*\.sh$", _FQN)
        assert not _matches(r"^file/.*\.py$", _FQN)

    def test_trailing_anchor_is_honoured(self) -> None:
        assert not _matches(r"kb-gate$", _FQN)  # the FQN ends in ".sh"
        assert _matches(r"kb-gate\.sh$", _FQN)

    def test_author_may_still_spell_the_separator(self) -> None:
        """A pattern that already names ``::`` is left to the author."""
        assert _matches(r"^proj-uuid::file/", _FQN)


class TestAnchoredNamePatterns:
    """``name`` carries no project prefix — its anchors mean what they say."""

    def test_exact_name(self) -> None:
        assert _matches(r"^create_app$", "create_app", target="name")
        assert not _matches(r"^create_app$", "create_app_factory", target="name")

    def test_alternation(self) -> None:
        pattern = r"^(create_app|enforce_uuid_path_params)$"
        assert _matches(pattern, "create_app", target="name")
        assert not _matches(pattern, "main", target="name")

    def test_name_anchor_is_not_rewritten_with_the_separator(self) -> None:
        normalised = normalize_pattern_for_match(r"^create_app$", target="name")
        assert normalised == r"^create_app$"


class TestUnanchoredPatterns:
    """Unchanged behaviour: substring semantics for plain text, globs, regex."""

    def test_plain_text_is_a_literal_substring(self) -> None:
        assert _matches("kb-gate.sh", _FQN)
        # The dot is escaped, so it cannot stand for any character.
        assert not _matches("kb-gateXsh", _FQN)

    def test_regex_form(self) -> None:
        assert _matches(r"services\.api\.main", _MODULE_FQN)

    def test_glob_form(self) -> None:
        assert _matches("file/**/*.sh", _FQN)

    def test_empty_is_rejected(self) -> None:
        assert normalize_pattern_for_match("   ") is None

    def test_invalid_regex_is_rejected(self) -> None:
        assert normalize_pattern_for_match("^(unclosed") is None


class TestTargetDefault:
    def test_defaults_to_fqn(self) -> None:
        assert normalize_pattern_for_match(r"^file/") == normalize_pattern_for_match(
            r"^file/", target="fqn",
        )


@pytest.mark.parametrize(
    "pattern",
    [r"^file/.*\.sh$", r"file/.*\.sh$", r"^file/", "kb-gate.sh", "file/**/*.sh"],
)
def test_every_realistic_form_matches_the_intended_file(pattern: str) -> None:
    assert _matches(pattern, _FQN)


class TestTheProjectIdIsNotPartOfAnyPattern:
    """A pattern is matched against what the author can SEE, never against the stored prefix.

    The module promises this in its own docstring — *"authors write conventions against what they
    see … and must not have to know that a project UUID is glued in front of every stored FQN"* —
    and the anchored branch honoured it while the substring branch did not.

    Measured on this project, whose id happens to contain ``c4``::

        .*c4.*  against the full FQN    55 607 of 55 610 entities   (99.99 %)
        .*c4.*  against the body             193                    ( 0.35 %)

    That pattern held 27 349 ``:DOCUMENTS`` edges, the largest single fan in the base, and its
    author had written something reasonable about C4 diagrams.

    These assert BEHAVIOUR against real FQN strings rather than the shape of the produced regex.
    The nine tests that broke when this was fixed all pinned the literal output, and a literal
    cannot tell a fix from a regression — it only says the string changed.
    """

    PID = "a1000000-0000-4000-8000-000000000001"

    def _matches(self, pattern: str, body: str) -> bool:
        rx = normalize_pattern_for_match(pattern)
        assert rx is not None, pattern
        return re.fullmatch(rx, f"{self.PID}::{body}", re.IGNORECASE) is not None

    def test_a_pattern_colliding_with_the_project_id_does_not_match_everything(self) -> None:
        # "c4" appears in the project id and in nothing else about this entity.
        assert not self._matches("c4", "python_module/app.services.billing")
        assert not self._matches(".*c4.*", "file/app/README.md")

    def test_the_same_pattern_still_matches_a_real_occurrence_in_the_body(self) -> None:
        assert self._matches("c4", "function/app.diagrams.c4_render")
        assert self._matches(".*c4.*", "file/app/docs/c4-model.md")

    def test_ordinary_patterns_are_unaffected(self) -> None:
        assert self._matches("servicer", "python_module/app.state_service.servicer")
        assert self._matches("services/graph-service", "directory/repo/services/graph-service")
        assert not self._matches("servicer", "python_module/app.state_service.repository")

    def test_an_anchored_pattern_keeps_its_meaning(self) -> None:
        assert self._matches("^file/ui/", "file/ui/App.tsx")
        assert not self._matches("^file/ui/", "file/api/App.tsx")

    def test_a_name_target_has_no_prefix_to_protect(self) -> None:
        # ``target="name"`` matches a bare name, so there is no separator to anchor to and
        # forcing one would break every name pattern.
        rx = normalize_pattern_for_match("c4", target="name")
        assert rx is not None
        assert re.fullmatch(rx, "c4_render") is not None

    def test_an_author_who_spells_the_separator_is_left_alone(self) -> None:
        rx = normalize_pattern_for_match(".*::file/ui/.*")
        assert rx is not None
        assert rx.count("::") == 1, "the separator must not be doubled"
        assert re.fullmatch(rx, f"{self.PID}::file/ui/App.tsx") is not None

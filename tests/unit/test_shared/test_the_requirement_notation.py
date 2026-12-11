"""The requirement notation is read one way by the analysis and by graph-service (KC-2.13, ADR-195).

A requirement is a knowledge entry tagged `requirement` whose title starts with its number; a test
names the numbers it checks; a tracker item names the numbers it closes on its «Требования:» line.
Every reader of those three facts goes through `ai_council_shared.requirements`, so a test the
analysis attributes to R-KR-05 is the same test graph-service counts for R-KR-05.
"""
from __future__ import annotations

import re

import pytest
from ai_council_shared import program_status, requirements
from ai_council_shared.requirements import (
    REQUIREMENTS_NAMED_RULE,
    Marker,
    item_status_of,
    markers_in,
    requirement_id_of,
    requirements_named,
    status_of,
)

pytestmark = pytest.mark.requirement("R-KR-45")


def _another_reading(body: str) -> frozenset[str]:
    return frozenset(re.findall(r"R-\d+", body))


class TestARequirementIsNamedByTheNumberItsTitleStartsWith:
    @pytest.mark.parametrize(("title", "number"), [
        ("R-KR-45 · Покрытие требований тестами", "R-KR-45"),
        ("  R-AUTH-3: login is refused after five tries", "R-AUTH-3"),
        ("R-KR-05 [реализовано]", "R-KR-05"),
    ])
    def test_the_leading_number(self, title: str, number: str) -> None:
        assert requirement_id_of(title) == number

    @pytest.mark.parametrize("title", [
        "Покрытие требований R-KR-45",  # a number further in names nothing
        "ADR195 without a dash",
        "",
    ])
    def test_no_leading_number_is_no_requirement(self, title: str) -> None:
        assert requirement_id_of(title) == ""


class TestATestNamesItsRequirements:
    def test_a_pytest_decorator_names_the_function_below_it(self) -> None:
        text = (
            "import pytest\n"
            "\n"
            "@pytest.mark.integration\n"
            "@pytest.mark.requirement(\"R-KR-05\", 'R-KR-06')\n"
            "async def test_a_change_is_reviewed(graph) -> None:\n"
            "    ...\n"
        )
        assert markers_in("tests/test_x.py", text) == (
            Marker("R-KR-05", "test_a_change_is_reviewed", 4),
            Marker("R-KR-06", "test_a_change_is_reviewed", 4),
        )

    def test_a_decorated_class_names_the_class(self) -> None:
        text = "@pytest.mark.requirement('R-KR-12')\nclass TestTheQueue:\n    pass\n"
        assert markers_in("tests/test_x.py", text) == (Marker("R-KR-12", "TestTheQueue", 1),)

    @pytest.mark.parametrize("line", [
        'pytestmark = pytest.mark.requirement("R-KR-38")',
        'pytestmark = [pytest.mark.integration, pytest.mark.requirement("R-KR-38")]',
    ])
    def test_a_module_mark_names_the_module(self, line: str) -> None:
        assert markers_in("tests/test_x.py", f"import pytest\n{line}\n") == (Marker("R-KR-38", "<module>", 2),)

    def test_a_mark_inside_a_pytestmark_list_names_the_module(self) -> None:
        text = 'pytestmark = [\n    pytest.mark.integration,\n    pytest.mark.requirement("R-KR-38"),\n]\n'
        assert markers_in("tests/test_x.py", text) == (Marker("R-KR-38", "<module>", 3),)

    def test_a_typescript_comment_names_the_it_below_it(self) -> None:
        text = (
            "describe('Settings', () => {\n"
            "  // requirement: R-KR-38\n"
            "  it('saves the reviewer the person picked', async () => {\n"
        )
        assert markers_in("ui/src/Settings.test.tsx", text) == (
            Marker("R-KR-38", "saves the reviewer the person picked", 2),
        )

    def test_a_smoke_comment_names_the_marker_below_it(self) -> None:
        text = (
            "  # requirement: R-KR-30\n"
            '  _kr_pass "knowledge-review[other-code-is-reviewed]" "the sweep raised it"\n'
        )
        assert markers_in("scripts/internal/knowledge-review-leg.sh", text) == (
            Marker("R-KR-30", "knowledge-review[other-code-is-reviewed]", 1),
        )

    def test_a_comment_with_nothing_below_names_its_line(self) -> None:
        assert markers_in("tests/test_x.sh", "# requirement: R-KR-30\n") == (Marker("R-KR-30", "line 1", 1),)

    @pytest.mark.parametrize(("path", "text"), [
        # Documentation quoting the notation is not a test.
        ("docs/troubleshooting.md", "- `@pytest.mark.requirement('R-KR-05')`\n# requirement: R-KR-05\n"),
        # A docstring quoting it is not either: the mark is a decorator, the comment a comment.
        ("src/pkg/notation.py", '"""Mark a test: `@pytest.mark.requirement("R-KR-05")`."""\n'),
        ("src/pkg/notation.py", 'EXAMPLE = "// requirement: R-KR-38"\n'),
        # A file without the word costs nothing and says nothing.
        ("tests/test_x.py", "def test_nothing():\n    pass\n"),
    ])
    def test_a_quotation_is_not_a_mark(self, path: str, text: str) -> None:
        assert markers_in(path, text) == ()

    def test_a_number_named_twice_for_one_test_is_one_mark(self) -> None:
        text = "@pytest.mark.requirement('R-KR-05', 'R-KR-05')\ndef test_x():\n    pass\n"
        assert markers_in("tests/test_x.py", text) == (Marker("R-KR-05", "test_x", 1),)


class TestAnItemNamesTheRequirementsItCloses:
    def test_a_list_and_a_range(self) -> None:
        body = "**Пункт KC-2.8.**\n\n- Требования: R-KR-15, R-KR-28…33.\n- Что: …\n"
        assert requirements_named(body) == frozenset(
            {"R-KR-15", "R-KR-28", "R-KR-29", "R-KR-30", "R-KR-31", "R-KR-32", "R-KR-33"},
        )

    @pytest.mark.parametrize("line", [
        "- Требования: R-KR-01…06.",
        "Требования: R-KR-01...06",
        "Requirements: R-KR-01–06",
        "- **Требования:** R-KR-01..R-KR-06",
    ])
    def test_every_spelling_of_a_range(self, line: str) -> None:
        assert requirements_named(line) == frozenset(f"R-KR-0{n}" for n in range(1, 7))

    def test_a_number_on_another_line_closes_nothing(self) -> None:
        """The spec: «Нужен для:» names a requirement without closing it."""
        body = "- Требования: R-KR-42.\n- Нужен для: R-KR-43, R-KR-44.\nСм. R-KR-45.\n"
        assert requirements_named(body) == frozenset({"R-KR-42"})


class TestTheReadingOfAnItemHasAnIdentity:
    """The numbers an item names are stored with the entry beside the identity of the rule that read them (KR-51):
    a list read by another rule is unread. So every part of the rule is part of its identity — a change of the
    notation that kept the identity would leave every stored list saying what the rule no longer reads."""

    def test_the_identity_is_the_rule_s_own_and_stable(self) -> None:
        assert requirements._rule_identity() == REQUIREMENTS_NAMED_RULE  # noqa: SLF001
        assert re.fullmatch(r"[0-9a-f]{16}", REQUIREMENTS_NAMED_RULE), REQUIREMENTS_NAMED_RULE

    @pytest.mark.parametrize(("part", "replacement"), [
        ("_ID", r"[A-Z]+-\d+"),
        ("REQUIREMENT_ID", re.compile(r"\b([A-Z]+-\d+)\b")),
        ("_ITEM_LINE", re.compile(r"^\s*(?:Требования|Requirements)\s*:(.*)$")),
        ("_RANGE", re.compile(r"(R-\d+)\s*…\s*(\d+)")),
        ("requirements_named", _another_reading),
        ("_numbers_in", _another_reading),
        ("_expand", _another_reading),
    ])
    def test_a_change_of_any_part_of_the_rule_changes_it(
        self, monkeypatch: pytest.MonkeyPatch, part: str, replacement: object,
    ) -> None:
        monkeypatch.setattr(requirements, part, replacement)

        assert requirements._rule_identity() != REQUIREMENTS_NAMED_RULE, part  # noqa: SLF001

    def test_the_case_a_line_is_read_in_is_part_of_it(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """The same pattern read with and without `IGNORECASE` names different lines."""
        monkeypatch.setattr(requirements, "_ITEM_LINE", re.compile(requirements._ITEM_LINE.pattern))  # noqa: SLF001

        assert requirements._rule_identity() != REQUIREMENTS_NAMED_RULE  # noqa: SLF001


class TestAStatusIsReadOffTheTags:
    @pytest.mark.parametrize(("tags", "status"), [
        (["requirement", "implemented"], "implemented"),
        (["requirement", "partially-implemented"], "partially-implemented"),
        (["requirement", "not-implemented"], "not-implemented"),
        (["requirement", "withdrawn", "implemented"], "withdrawn"),
        (["requirement", "kc-2"], "unstated"),
    ])
    def test_the_status(self, tags: list[str], status: str) -> None:
        assert status_of(tags) == status


class TestAnItemStatusIsReadOffItsStatusTag:
    """A tracker item says whether it is still to be done with a `status-*` tag (KC-2.23)."""

    @pytest.mark.parametrize(("tags", "status"), [
        (["kc-item", "status-open"], "open"),
        (["kc-item", "status-done"], "done"),
        (["kc-item", "status-withdrawn"], "withdrawn"),
        (["kc-item", "status-open", "status-withdrawn"], "withdrawn"),
        (["kc-item", "status-done", "status-open"], "done"),
        (["kc-item"], "unstated"),
        # A word no item status is: unknown, not open — read as open it would hide the gap.
        (["kc-item", "status-later"], "unstated"),
        # A requirement's status words are not an item's.
        (["kc-item", "implemented"], "unstated"),
        # Taken or put off, an item is still to be done (ADR-236, RM-2.4): it will still close what it names.
        (["kc-item", "status-in-progress"], "open"),
        (["kc-item", "status-deferred"], "open"),
        (["kc-item", "status-in-progress", "status-done"], "done"),
        (["kc-item", "status-deferred", "status-withdrawn"], "withdrawn"),
        # A decision's word is not an item's.
        (["kc-decision", "status-decided"], "unstated"),
    ])
    def test_the_status(self, tags: list[str], status: str) -> None:
        assert item_status_of(tags) == status

    @pytest.mark.parametrize("word", sorted(program_status.ITEM_STATUSES))
    def test_every_status_a_program_s_item_may_carry_is_read(self, word: str) -> None:
        """The population is the programs' own vocabulary, so a word added there is read here or this is red —
        an item the report cannot read is listed as having no status, and the requirement it closes stops
        counting as open."""
        read = item_status_of(["kc-item", f"status-{word}"])

        assert read == (word if word in requirements.ITEM_CLOSED else requirements.ITEM_OPEN)

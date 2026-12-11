"""What script a text is in — the fact retrieval compares against a model's coverage (AF-260).

Small module, and the tests are here rather than folded into a retrieval test because the
sentence it produces is load-bearing: it is what stops an agent reading an empty page as
"the project knows nothing about this" when the real cause is that the index cannot match
across writing systems.
"""

from __future__ import annotations

import pytest
from ai_council_shared.text_script import CYRILLIC, LATIN, script_label, script_of, script_of_letter, scripts_in


class TestTheDominantScript:
    @pytest.mark.parametrize(
        ("text", "expected"),
        [
            ("how does an edge get versioned", LATIN),
            ("почему у события телеметрии две оси времени", CYRILLIC),
            ("", ""),
            ("   \n\t ", ""),
            ("12345 / 6789", ""),
            ("bookshop::python_class/src.domain.ports", LATIN),
        ],
    )
    def test_the_clear_cases(self, text: str, expected: str) -> None:
        assert script_of(text) == expected

    def test_prose_is_not_decided_by_one_identifier(self) -> None:
        """The case this base is full of: Russian prose carrying a Latin technical term.

        `grpc` must not turn a Cyrillic question into a Latin one — that would silence the
        language note on exactly the questions that need it.
        """
        assert script_of("как выразить отсутствие дедлайна для стримингового grpc-вызова") == (
            CYRILLIC
        )

    def test_a_near_tie_is_called_mixed_rather_than_won_by_two_letters(self) -> None:
        """A genuine property of this base's prose, reported rather than rounded away."""
        assert script_of("Cypher граница") == "mixed"

    def test_a_number_only_query_is_not_latin_by_default(self) -> None:
        """An FQN-shaped or numeric query makes no language claim, so neither does this.

        Returning `latin` for text with no letters would make every such query look like a
        statement about writing systems, and the note downstream would fire on it.
        """
        assert script_of("2026-08-20") == ""


class TestEveryScriptPresent:
    def test_both_are_reported_when_both_are_there(self) -> None:
        assert scripts_in("Cypher граница") == {LATIN, CYRILLIC}

    def test_neither_is_reported_for_letterless_text(self) -> None:
        assert scripts_in("42 :: 7") == frozenset()

    def test_the_extended_cyrillic_block_counts(self) -> None:
        """Ukrainian and Serbian letters live outside the basic `А-Я` range.

        A regex written as `[А-Яа-яЁё]` — which is what the rest of this repository uses for
        counting Cyrillic titles — misses `і`, `ї`, `ђ`, `њ`. It is right for counting, and it
        would be wrong here: this answer decides whether a reader is warned at all.
        """
        assert scripts_in("їжа") == {CYRILLIC}
        assert scripts_in("њега") == {CYRILLIC}


class TestAnyScript:
    """Defect 77534ec1: this module knew two scripts, and every reader built on it said "the other
    alphabet". A script is now Unicode's own property, confirmed letter by letter — nothing lists
    the scripts this product "supports"."""

    @pytest.mark.parametrize(
        ("letter", "script"),
        [
            ("λ", "greek"), ("あ", "hiragana"), ("カ", "katakana"), ("漢", "han"), ("ع", "arabic"),
            ("ע", "hebrew"), ("अ", "devanagari"), ("ก", "thai"), ("ა", "georgian"), ("Ա", "armenian"),
            ("ñ", LATIN), ("Ａ", LATIN), ("𐌀", "old_italic"),
        ],
    )
    def test_a_letter_is_named_by_its_unicode_script(self, letter: str, script: str) -> None:
        assert script_of_letter(letter) == script

    @pytest.mark.parametrize("not_a_letter", ["5", "-", " ", "ー", "ʰ", "ab"])
    def test_what_is_not_a_letter_of_one_script_names_none(self, not_a_letter: str) -> None:
        """`ー` is Common (used by both kana); `ʰ`'s name does not carry its script — the answer is
        empty rather than guessed. `ab` is not one letter."""
        assert script_of_letter(not_a_letter) == ""

    def test_a_japanese_title_holds_three_scripts(self) -> None:
        assert scripts_in("東京タワーとTokyo") == {"han", "katakana", "hiragana", LATIN}

    def test_a_third_script_can_dominate(self) -> None:
        assert script_of("Αθήνα και η πόλη API") == "greek"

    def test_a_near_tie_between_any_two_scripts_is_mixed(self) -> None:
        assert script_of("Αθήνα Tokyo") == "mixed"

    @pytest.mark.parametrize(("script", "label"), [(LATIN, "Latin"), ("old_italic", "Old Italic")])
    def test_a_script_is_named_to_a_person_by_its_words(self, script: str, label: str) -> None:
        assert script_label(script) == label

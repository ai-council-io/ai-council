"""The reviewer writes what a person reads in the project's language (ADR-165).

The instruction is ONE declaration with two readers: the host worker sends it and
review-service signs it into every verdict's fingerprint. So the language has to be
part of that one text — a sentence a worker added on its own would be a prompt the
signature does not know about, and a verdict written in Russian would be reused for a
project that asked for English.

What a language may change is the prose a person reads. What the reply is MATCHED by
must not move: the quote places the finding and is compared with the diff byte for
byte, the file is compared with the listed paths, and severity and verdict are read
against fixed vocabularies. A translated quote is a finding nobody can place.
"""

from __future__ import annotations

import pytest
from ai_council_shared.agent_job_contract import (
    AGENT_JOB_CONTRACT_VERSION,
    DEFAULT_REVIEW_LANGUAGE,
    REVIEW_EXAMINED_FIELDS,
    REVIEW_FINDING_FIELDS,
    REVIEW_INSTRUCTION,
    REVIEW_LANGUAGES,
    ReviewGroupInput,
    review_instruction,
)

#: The reply fields a person reads — the ones the language governs.
_PROSE = (
    REVIEW_FINDING_FIELDS["title"],
    REVIEW_FINDING_FIELDS["comment"],
    REVIEW_FINDING_FIELDS["category"],
    REVIEW_FINDING_FIELDS["suggestion"],
    REVIEW_FINDING_FIELDS["reasoning"],
    REVIEW_EXAMINED_FIELDS["reason"],
)
#: The reply fields the reply is matched by — the ones no language may touch.
_MATCHED = (
    REVIEW_FINDING_FIELDS["fragment"],
    REVIEW_FINDING_FIELDS["file_path"],
    REVIEW_FINDING_FIELDS["severity"],
    REVIEW_EXAMINED_FIELDS["verdict"],
)
_OTHERS = sorted(code for code in REVIEW_LANGUAGES if code != DEFAULT_REVIEW_LANGUAGE)


class TestTheDefaultLanguageChangesNothing:
    """English is what the instruction is already written in, so it adds no sentence —
    and the verdicts every project stored before this setting existed stay signed by
    the text they were taken under."""

    @pytest.mark.parametrize("in_tree", [False, True])
    def test_english_is_the_instruction_as_it_was(self, in_tree: bool) -> None:
        text = review_instruction(in_tree=in_tree, language=DEFAULT_REVIEW_LANGUAGE)

        assert text.startswith(REVIEW_INSTRUCTION)
        assert not any(REVIEW_LANGUAGES[code] in text for code in _OTHERS)

    def test_the_default_is_offered(self) -> None:
        assert DEFAULT_REVIEW_LANGUAGE in REVIEW_LANGUAGES


class TestAnotherLanguageIsOneSentence:
    @pytest.mark.parametrize("code", _OTHERS)
    def test_the_sentence_names_the_language_and_every_field_a_person_reads(
        self, code: str,
    ) -> None:
        text = review_instruction(in_tree=False, language=code)
        added = text.removeprefix(REVIEW_INSTRUCTION)

        assert text.startswith(REVIEW_INSTRUCTION), "the base instruction must stay whole"
        assert REVIEW_LANGUAGES[code] in added
        for wire in _PROSE:
            assert f"`{wire}`" in added, f"the language sentence does not govern `{wire}`"

    @pytest.mark.parametrize("code", _OTHERS)
    def test_what_the_reply_is_matched_by_is_kept_as_it_is(self, code: str) -> None:
        added = review_instruction(in_tree=False, language=code).removeprefix(
            REVIEW_INSTRUCTION,
        )

        for wire in _MATCHED:
            assert f"`{wire}`" in added, (
                f"the language sentence does not say `{wire}` stays untranslated — a "
                "translated quote or path is a finding nobody can place"
            )
        assert "verbatim" in added

    def test_two_languages_are_two_instructions(self) -> None:
        """The fingerprint folds the instruction by value: a project that switches
        language must not reuse verdicts written in the other one."""
        texts = {review_instruction(in_tree=True, language=code) for code in REVIEW_LANGUAGES}

        assert len(texts) == len(REVIEW_LANGUAGES)

    def test_the_sighted_posture_keeps_its_investigation(self) -> None:
        blind = review_instruction(in_tree=False, language="ru")
        sighted = review_instruction(in_tree=True, language="ru")

        assert "Your working directory is a checkout" in sighted
        assert "Your working directory is a checkout" not in blind
        assert REVIEW_LANGUAGES["ru"] in sighted


class TestALanguageNobodyOffersIsRefused:
    @pytest.mark.parametrize("code", ["", "  ", "xx", "Russian", "RU"])
    def test_refused_rather_than_read_as_english(self, code: str) -> None:
        """A silent fallback would sign an English review with an instruction nobody
        asked for, and the project would read English findings under its own choice."""
        with pytest.raises(ValueError, match="language"):
            review_instruction(in_tree=False, language=code)


class TestTheLanguageTravelsWithTheGroup:
    def test_the_group_carries_a_language(self) -> None:
        assert ReviewGroupInput().language == ""

    def test_the_contract_moved_with_it(self) -> None:
        """A v7 worker decodes this payload fine, drops the language and reviews in
        English under the signature of the Russian instruction."""
        assert AGENT_JOB_CONTRACT_VERSION >= 8

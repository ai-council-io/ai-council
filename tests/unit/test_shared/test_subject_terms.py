"""The searchable terms of an entry, and the two things the rule must not become.

`subject_terms` exists because a title carries one of its body's commonest identifiers about 15%
of the time on this project's own base, so an entry can be perfectly stored and still unfindable
by anyone who does not already know its name.

The rule is one line of code and easy to "improve" into uselessness in two specific directions,
so both are pinned here rather than described:

* accepting bare words turns it into a measure of the shared vocabulary — `project` and `entry`
  are the commonest words in nearly every body and the subject of none;
* returning a long list makes it contain the right word by accident.
"""

from __future__ import annotations

import pytest
from ai_council_shared.subject_terms import (
    DEFAULT_LIMIT,
    subject_terms,
    title_carries_subject,
    title_is_judgeable,
)

BODY = (
    "The avg_lcom metric is recomputed by expert_review on every pass. avg_lcom is stored on "
    "the node, and expert_review reads it back. searchTokens is mentioned once. ADR-080 too. "
    "This project stores the entry in the knowledge base for the session."
)


def test_it_reports_the_identifiers_the_body_leans_on() -> None:
    assert subject_terms(BODY, limit=2) == ("avg_lcom", "expert_review")


def test_a_bare_word_can_never_be_a_search_term() -> None:
    """The control that decides whether this measures the entry or the vocabulary.

    `project`, `entry`, `knowledge` and `session` all appear in BODY, and `project` appears in
    most bodies this base holds. Measured over 1553 entries, a rule that admits bare words scores
    32.4% on real title/body pairs and 31.4% on pairs deliberately MISMATCHED — i.e. it says
    almost nothing about the entry it is looking at. Admitting one bare word here would move
    this rule into that state without any test noticing.
    """
    terms = subject_terms(BODY, limit=10)

    for bare in ("project", "entry", "knowledge", "session", "the", "metric", "The", "Absence"):
        assert bare not in terms, (
            f"{bare!r} became a search term — the shape rule now admits bare words, and the "
            f"measure has turned into a count of the corpus vocabulary"
        )


@pytest.mark.parametrize(
    ("word", "why"),
    [
        ("snake_case_name", "snake_case"),
        ("searchTokens", "camelCase"),
        ("ListKnowledge", "PascalCase — every proto message and RPC in this codebase"),
        ("ListKnowledgeRequest", "PascalCase with three humps"),
        ("HTTPServer", "acronym-led PascalCase"),
        ("MCPServer", "acronym-led, short acronym"),
        ("ADR-080", "a decision tag"),
    ],
)
def test_shapes_that_must_stay_admitted(word: str, why: str) -> None:
    """The other side of the control: excluding too much makes it silent, not safe.

    Every case here is WHOLE-word on purpose. The defect this parametrisation was written after
    was not a miss but a MUTILATION: with only a lowercase-led camelCase branch, `ListKnowledge`
    matched one character in and was reported as `istKnowledge`. The hint then named a word that
    does not occur in the author's text and advised putting it in the title — worse than saying
    nothing. An assertion of "is not empty" would have passed on that.

    Found by session 0d by USING the feature on an entry about `ListKnowledge`, minutes after it
    shipped; the author's own trial entry happened to contain only snake_case and camelCase.
    """
    assert subject_terms(f"{word} {word}", limit=1) == (word,), why


def test_the_order_is_stable_between_identical_writes() -> None:
    """A hint that reshuffles reads as a change that did not happen."""
    tied = "aa_bb once. cc_dd once. ee_ff once."
    assert subject_terms(tied) == subject_terms(tied)
    assert subject_terms(tied) == ("aa_bb", "cc_dd", "ee_ff")


def test_a_body_with_no_identifier_offers_nothing() -> None:
    """Empty is an answer. Inventing a term from prose is exactly the failure above."""
    assert subject_terms("ordinary english prose about a project and its entries") == ()


@pytest.mark.parametrize("limit", [1, DEFAULT_LIMIT, 10])
def test_the_list_never_exceeds_the_limit(limit: int) -> None:
    assert len(subject_terms(BODY, limit=limit)) <= limit


class TestWhetherTheTitleCarriesIt:
    def test_a_title_naming_the_subject_carries_it(self) -> None:
        assert title_carries_subject("avg_lcom is never reported as zero", BODY)

    def test_a_title_naming_only_its_conclusion_does_not(self) -> None:
        """The case the whole thing exists for — a real title from this base's own corpus."""
        assert not title_carries_subject("Absence is collapsed at the last hop", BODY)

    def test_a_body_with_no_terms_carries_nothing_rather_than_everything(self) -> None:
        """`False` here means "nothing was carried", and the caller must be able to say why.

        A `True` (vacuously, no terms to miss) would tell an author their title names the
        subject when nothing checked it.
        """
        assert not title_carries_subject("Any title at all", "prose with no identifiers")

    def test_it_reads_the_terms_it_reports(self) -> None:
        """Derived rather than restated: whatever `subject_terms` returns is what is looked for.

        Written this way so the two cannot drift — a test naming its own expected words would
        keep passing if the reported list and the checked list stopped being the same list.
        """
        terms = subject_terms(BODY)
        for term in terms:
            assert title_carries_subject(f"prefix {term} suffix", BODY)
        assert not title_carries_subject("nothing of the sort", BODY)


class TestHowMuchToTrustATerm:
    """The confidence signal, which costs nothing and separates by a factor of four.

    Measured by session f2 over 1543 entries: a top term used three or more times with no tie
    separates at 20.1; one used once or twice, or tied, at 5.2. A third of entries are in each
    weak class, so a bare list of terms hands the author two very different things looking alike.
    """

    def test_it_reports_how_often_each_term_is_used(self) -> None:
        from ai_council_shared.subject_terms import subject_terms_ranked

        ranked = subject_terms_ranked("aa_bb " * 7 + "cc_dd " * 4 + "ee_ff", limit=3)

        assert [(t.term, t.count) for t in ranked] == [("aa_bb", 7), ("cc_dd", 4), ("ee_ff", 1)]

    def test_a_tie_broken_by_spelling_says_so(self) -> None:
        """Alphabetical order decides nothing about the entry, so it is disclosed, not hidden.

        Suppressing the tie is not an option: the order has to stay deterministic, or the hint
        reshuffles between two identical writes and reads as a change that did not happen.
        """
        from ai_council_shared.subject_terms import subject_terms_ranked

        ranked = subject_terms_ranked("aa_bb once. cc_dd once. ee_ff once.", limit=3)

        assert all(t.count == 1 for t in ranked)
        assert all(t.tied for t in ranked), "three terms at one use each is a tie, and it shows"

    def test_a_clear_winner_is_not_marked_tied(self) -> None:
        """The control: without it, "mark everything tied" passes the test above."""
        from ai_council_shared.subject_terms import subject_terms_ranked

        ranked = subject_terms_ranked("aa_bb " * 5 + "cc_dd ee_ff", limit=3)

        assert ranked[0].tied is False, "a clear winner must not be marked arbitrary"
        assert ranked[1].tied is True and ranked[2].tied is True, (
            "the two terms sharing one use each ARE decided by spelling"
        )

    def test_a_tie_is_ordered_by_case_because_case_is_the_measured_signal(self) -> None:
        """At equal use-count, capitalised first — and this is measured, not stylistic.

        Session f2 measured the tie itself: the shipped `sorted` order scored 9.9 separation,
        by rarest corpus frequency 6.3, by commonest 6.7 (the reverse control — df carries no
        signal at all), and crediting any tied term 16.2. The reason the accidental order won
        is ASCII: capitals sort first, and a capitalised identifier reaches its entry's title
        4.5 % of the time against 1.3 % for a lowercase one. Ordering lowercase first halves
        the separation to 4.9, which is how the effect was confirmed rather than assumed.
        """
        from ai_council_shared.subject_terms import subject_terms_ranked

        ranked = subject_terms_ranked(
            "avg_lcom once. zz_top once. ClickHouse once. ADR-080 once.", limit=3,
        )

        assert [t.term for t in ranked] == ["ADR-080", "ClickHouse", "avg_lcom"], (
            "a lowercase term outranked a capitalised one at the same use-count — the case "
            "ordering is the whole signal of this tie-break, and losing it halves it"
        )
        assert all(t.tied for t in ranked)

    def test_use_count_still_outranks_case(self) -> None:
        """The control: capitals must not jump a term that is genuinely used more."""
        from ai_council_shared.subject_terms import subject_terms_ranked

        ranked = subject_terms_ranked("avg_lcom " * 7 + "ClickHouse ClickHouse", limit=2)

        assert [t.term for t in ranked] == ["avg_lcom", "ClickHouse"]
        assert not any(t.tied for t in ranked)

    def test_the_plain_form_still_returns_bare_terms(self) -> None:
        """`subject_terms` is what the measured 15.2/24.0 cells were computed with."""
        from ai_council_shared.subject_terms import subject_terms, subject_terms_ranked

        body = "aa_bb " * 4 + "cc_dd " * 2
        assert subject_terms(body) == tuple(t.term for t in subject_terms_ranked(body))


class TestWhetherTheTitleCanBeJudgedAtAll:
    """The measure's own blind spot, expressed as a predicate rather than left to a reader.

    Every branch of the shape rule needs at least one Latin letter (`[A-Za-z]`) — snake_case,
    camelCase, PascalCase and the acronym-led form are built from `[a-z]`/`[A-Z]` classes, and
    the tag branch is literally `ADR|AM|AF|T`. So a title written entirely in another script cannot
    satisfy `title_carries_subject` no matter what it says, and a `False` from that function
    means "could not be judged" rather than "was judged and failed".

    Measured on the live base 2026-09-09 (3 122 live entries): 115 titles (3.68 %) carry no
    Latin letter at all, and 109 of those have bodies that DO yield identifiers — i.e. 109
    authors were being told to rename a title that could never have passed. Probe:

        MATCH (k:KnowledgeEntry) WHERE k.deleted_at IS NULL
        RETURN count(*),
               sum(CASE WHEN k.title =~ '(?s).*[A-Za-z].*' THEN 0 ELSE 1 END)

    The class is NOT "a Russian title" — that reading is refuted by the control below and by
    `knowledge/decision/b0eca9996ed04284aa739ed7f0b523f6`, which measured Russian-titled
    entries carrying a top-3 identifier 16.7 % of the time against 23.0 % for English ones.
    An identifier does not translate; `avg_lcom` is the same token in either sentence.
    """

    def test_a_title_with_no_latin_letter_cannot_be_judged(self) -> None:
        assert not title_is_judgeable("Гейт читается зелёным по двум независимым осям")

    def test_the_same_title_becomes_judgeable_the_moment_it_carries_one(self) -> None:
        """The control that decides this is about the VOCABULARY, not about the language.

        Without it the predicate would read as "Cyrillic titles are exempt", which is both
        wrong and insulting to the 16.7 % that already carry a handle.
        """
        assert title_is_judgeable("Гейт и ADR-033: реестр протёк за границу процесса")
        assert title_carries_subject(
            "Гейт и ADR-033: реестр протёк за границу процесса",
            "ADR-033 is the decision. ADR-033 again. ADR-033 once more.",
        )

    def test_an_english_title_that_simply_names_no_identifier_stays_judgeable(self) -> None:
        """The negative control: the ordinary failing case must NOT be swallowed by this.

        This is the title the whole advisor exists for. If the predicate returned False here,
        the fix for a wrong verdict would have deleted the right one.
        """
        assert title_is_judgeable("Absence is collapsed at the last hop")
        assert not title_carries_subject("Absence is collapsed at the last hop", BODY)

    def test_the_predicate_agrees_with_the_rule_it_speaks_for(self) -> None:
        """Derived from the matcher, not restated beside it.

        A title the predicate calls unjudgeable must be one `subject_terms` can extract nothing
        from, whatever it contains — otherwise the two have drifted and the predicate is
        exempting titles that the rule could in fact have read.
        """
        unjudgeable = [
            "Гейт читается зелёным по двум независимым осям",
            "Ответ, полученный без захода в механизм",
            "Прибор, выбрасывающий свой вывод",
            "第一次测量",
            "— · —",
        ]
        for title in unjudgeable:
            assert not title_is_judgeable(title), title
            assert subject_terms(title) == (), title

    def test_no_string_without_a_latin_letter_can_ever_match(self) -> None:
        """The link `title_is_judgeable` rests on, asserted against the matcher rather than restated.

        The predicate asks `text_script.scripts_in` whether a title carries a Latin letter, and
        that answer only means "judgeable" while every branch of the shape rule needs one.
        Reading the five branches says so today; this asserts it, so a sixth branch written in
        another script fails here instead of turning the predicate into a lie that exempts
        exactly the titles it was meant to serve.

        The alphabet deliberately carries digits, punctuation, underscores and hyphens — the
        characters the tag and snake_case branches also use — so a match would have to come from
        the Latin-letter requirement being absent, not from the string being featureless.
        """
        import random

        from ai_council_shared.subject_terms import _IDENTIFIER

        alphabet = (
            "абвгдеёжзийклмнопрстуфхцчшщъыьэюя"
            "АБВГДЕЁЖЗИЙКЛМНОПРСТУФХЦЧШЩЪЫЬЭЮЯ"
            "0123456789 _-.:,;()«»—"
        )
        rng = random.Random(7)
        for _ in range(20_000):
            probe = "".join(rng.choice(alphabet) for _ in range(rng.randint(1, 40)))
            assert not _IDENTIFIER.search(probe), probe

        assert _IDENTIFIER.findall("Гейт ADR-033 протёк") == ["ADR-033"], (
            "control: the same alphabet with one Latin token spliced in DOES match, so the "
            "loop above is measuring the letter requirement rather than a dead matcher"
        )


def test_a_heading_in_any_script_gives_its_words() -> None:
    """Defect 77534ec1: heading words were Latin or Cyrillic only, so a Greek heading gave none."""
    from ai_council_shared.subject_terms import section_heading_words

    assert section_heading_words("## Η πύλη πέρασε\n\nbody\n\n## Шаг 2: grep_code") == (
        "πύλη", "πέρασε", "шаг", "grep_code",
    )

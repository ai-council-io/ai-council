"""A prefilter literal must never exclude a string the regex would have matched.

Neo4j's ``=~`` can use no index, so a substring match scans every entity — ~215 ms per pattern
on this project's 55 610 nodes, and a knowledge rebind counts 6 395 pattern occurrences, which
is the 26 minutes measured with a stopwatch. ``CONTAINS`` against a TEXT index is served by
``NodeIndexContainsScan``; measured in one driver session over the same ten patterns:

    =~        2 155 ms          CONTAINS   230 ms          9.4x, identical counts

So the plan becomes "narrow with CONTAINS, confirm with =~". The regex stays the authority.

The whole safety of that rests on one property: **the literal must be mandatory**. A literal
that is merely usual excludes rows the regex would have accepted, and the failure is silent —
an entry stops reaching code it documents, with nothing anywhere saying why.

These tests therefore do not check that the extractor is clever. They check that it is never
wrong, by generating strings from the regex's own alphabet and asserting the implication
``regex matches  ⇒  literal present`` over every one. A conservative ``None`` always passes;
only a WRONG literal fails.
"""
from __future__ import annotations

import importlib
import random
import re
import string
from typing import Any

import pytest
from ai_council_shared.pattern_matching import (
    mandatory_literal,
    normalize_pattern_for_match,
)

# Regexes whose shapes actually occur in this project's stored anchors, plus the constructs
# that make a literal optional and must therefore be refused.
REGEXES = [
    r".*::.*servicer.*",
    r".*::.*state_service\.servicer.*",
    r".*::.*services/graph-service.*",
    r"^.*::file/ui/.*",
    r".*::.*[a-z]+_tool.*",
    r".*::.*knowledge(_gaps)?.*",
    r".*::.*task|.*::.*job",
    r".*::.*colou?r.*",
    r".*::.*ab*c.*",
    r".*::.*x{0,3}yz.*",
    r".*::.*x{2,}yz.*",
    r".*::.*\.py$",
    r".*::.*a+bc.*",
    r".*::.*",
    r".*::.*e\.g.*",
]

ALPHABET = string.ascii_lowercase[:6] + "._/:-"


def _samples(seed: int, count: int = 400) -> list[str]:
    """Deterministic pseudo-random strings — no Date/random at import, reproducible on failure."""
    out: list[str] = []
    state = seed
    for _ in range(count):
        state = (state * 1103515245 + 12345) & 0x7FFFFFFF
        length = 4 + state % 24
        chars = []
        s = state
        for _ in range(length):
            s = (s * 1103515245 + 12345) & 0x7FFFFFFF
            chars.append(ALPHABET[s % len(ALPHABET)])
        out.append("".join(chars))
    return out


@pytest.mark.parametrize("regex", REGEXES)
def test_a_matching_string_always_contains_the_literal(regex: str) -> None:
    """The implication that makes the prefilter safe, checked over generated strings."""
    lit = mandatory_literal(regex)
    if lit is None:
        return  # refusing is always safe; the caller falls back to the plain scan

    compiled = re.compile(regex)
    for candidate in _samples(seed=len(regex) * 7919):
        if compiled.fullmatch(candidate):
            assert lit in candidate, (
                f"regex {regex!r} matched {candidate!r} but the prefilter would have "
                f"excluded it: literal {lit!r} is absent"
            )


@pytest.mark.parametrize("regex", REGEXES)
def test_the_same_holds_for_strings_built_to_match(regex: str) -> None:
    """Random strings rarely match a real anchor, so also test strings made from the literal.

    Without this the previous test passes vacuously on most rows: nothing in 400 random
    samples matches ``.*::.*state_service\\.servicer.*``.
    """
    lit = mandatory_literal(regex)
    if lit is None:
        return

    compiled = re.compile(regex)
    built = [
        f"proj::file/{lit}",
        f"proj::{lit}",
        f"proj::a/{lit}/b.py",
        f"proj::{lit}.py",
        lit,
    ]
    for candidate in built:
        if compiled.fullmatch(candidate):
            assert lit in candidate


def test_alternation_is_refused_outright() -> None:
    """One branch's mandatory literal is another branch's absent one."""
    assert mandatory_literal(r".*::.*task|.*::.*job") is None


class TestTheThreeAnswersThatWereWrong:
    """Each of these returned a literal before session f2's inline-flag test arrived.

    None was found by reading the code; each needed a case that made the wrongness visible.
    They are kept as separate named tests rather than a parametrised list because they fail
    for three different reasons, and a future reader deciding to "simplify" the refusal needs
    to see all three.
    """

    def test_a_case_insensitive_pattern_yields_nothing(self) -> None:
        """Neo4j's ``CONTAINS`` is case-SENSITIVE; ``(?i)`` regex is not.

        ``Routes.PY`` matches the pattern and fails ``CONTAINS 'routes.py'``, so the prefilter
        would drop a real match. This corpus holds no ``(?i)`` pattern today — the property
        held by coincidence, and this is what makes it hold on purpose. (f2)
        """
        assert mandatory_literal(r"(?i).*::.*routes/tasks\.py.*") is None

    def test_the_contents_of_an_optional_group_are_not_mandatory(self) -> None:
        """``(abcdefg)?`` may appear zero times; the old scanner collected it anyway."""
        assert mandatory_literal(r".*::.*(abcdefg)?xy.*") is None

    def test_a_character_class_is_alternatives_not_a_literal(self) -> None:
        """``[abcdefgh]`` matches ONE of eight characters, not the string ``abcdefgh``."""
        assert mandatory_literal(r".*::.*[abcdefgh]xy.*") is None

    def test_an_escaped_bracket_is_an_ordinary_character(self) -> None:
        """The refusal is about REGEX constructs; an escaped bracket is just text.

        Without this the rule would read "any bracket anywhere", and a pattern for a file
        literally named ``config[1].py`` would lose its prefilter for no reason.
        """
        assert mandatory_literal(r".*::.*config\[1\]\.py.*") is not None


@pytest.mark.parametrize(
    "regex",
    [r".*::.*colou?r.*", r".*::.*ab*c.*", r".*::.*x{0,3}yz.*"],
)
def test_an_optional_character_is_never_part_of_the_literal(regex: str) -> None:
    """``u?``, ``b*`` and ``x{0,3}`` may all appear zero times."""
    lit = mandatory_literal(regex)
    if lit is None:
        return
    compiled = re.compile(regex)
    without = {
        r".*::.*colou?r.*": "proj::color",
        r".*::.*ab*c.*": "proj::ac",
        r".*::.*x{0,3}yz.*": "proj::yz",
    }[regex]
    assert compiled.fullmatch(without), "fixture is wrong: this should match"
    assert lit in without, f"literal {lit!r} would exclude {without!r}"


def test_a_quantifier_brace_drops_only_the_character_it_quantifies() -> None:
    """``x{2,}abcde`` guarantees ``abcde``; ``x`` itself may be quantified away (``{0,n}``).

    This replaced a test asserting the REFUSAL, written when refusing was cheaper than reasoning
    and instructing its own deletion once the scanner reasoned across ``{n,}`` — with the three
    wrong answers above still refused, which they are.
    """
    assert mandatory_literal(r".*::.*x{2,}abcde.*") == "abcde"
    assert mandatory_literal(r".*::.*abcd{0,1}efg.*") == "abc"
    assert mandatory_literal(r".*::.*x{2,abcde.*") is None, "a brace that never closes"


def test_a_plus_keeps_the_character_before_it() -> None:
    """``a+`` requires at least one ``a``, unlike ``a*`` and ``a?``.

    Easy to get backwards, and getting it backwards yields a literal one character too long —
    which is exactly the silent kind of wrong. (Named by f2 as the thing they tripped on.)
    """
    assert mandatory_literal(r".*::.*a+bcde.*") == "bcde"
    assert mandatory_literal(r".*::.*routes/exports.*") == "routes/exports"


def test_a_pattern_with_nothing_literal_returns_none() -> None:
    assert mandatory_literal(r".*::.*") is None
    assert mandatory_literal("") is None


def test_the_literal_is_long_enough_to_be_worth_a_scan() -> None:
    """A one- or two-character literal returns most of the store and costs more than it saves."""
    assert mandatory_literal(r".*::.*ab.*") is None


@pytest.mark.parametrize(
    "author_pattern",
    [
        "servicer",
        "state_service.servicer",
        "services/graph-service",
        "AgentRpcDispatcher",
        ".*knowledge.*",
        "^file/ui/",
        "**/repository.py",
    ],
)
def test_real_author_patterns_survive_normalisation_and_yield_a_literal(
    author_pattern: str,
) -> None:
    """End to end: what an author writes must still be prefilterable after normalisation.

    Derived from the producer rather than from hand-written regexes — the extractor runs on
    whatever ``normalize_pattern_for_match`` emits, not on what a test author imagines it emits.
    """
    regex = normalize_pattern_for_match(author_pattern)
    assert regex is not None
    lit = mandatory_literal(regex)
    assert lit is not None, f"{author_pattern!r} normalised to {regex!r} with no usable literal"
    assert lit in regex.replace("\\", ""), "the literal must come from the regex itself"


class TestALiteralOutsideAConstructIsStillMandatory:
    """A group, a class or a brace is skipped WHOLE: nothing inside it is ever claimed, and a
    literal outside it is claimed because every match passes through it.

    The patterns are the stand's own. Measured 2026-09-30, every enabled entity rule on the
    stand: of the ``fqn_match`` conditions with no literal, 555 held a group, one a class, one a
    top-level ``|`` — and a rule with one such condition was asked about every entity of every
    branch file (`conventions._literal_prefilter`).
    """

    @pytest.mark.parametrize(("author_pattern", "literal"), [
        (r"api_gateway\.(main|uuid_guard)", "api_gateway."),
        (r"\.repository($|\.)", ".repository"),
        (r"scripts/(pg|qdrant)_migrate\.py", "_migrate.py"),
        (r".*/mod4/(pkg4|lib4)/.*", "/mod4/"),
        (r".*ui/src/.*(Input|Compose|Editor|Draft|Form).*\.tsx", "ui/src/"),
        (r"agent_gateway.*(registry|servicer|prompt_persistence)", "agent_gateway"),
        (r"[Cc]onvention", "onvention"),
    ])
    def test_the_stand_s_grouped_patterns_keep_their_outside_literal(
        self, author_pattern: str, literal: str,
    ) -> None:
        regex = normalize_pattern_for_match(author_pattern)
        assert regex is not None
        assert mandatory_literal(regex) == literal

    def test_a_group_whose_outside_is_short_still_yields_nothing(self) -> None:
        assert mandatory_literal(r".*::.*ab(c|d)ef.*") is None

    def test_a_bracket_inside_a_class_or_a_group_does_not_end_it(self) -> None:
        """The end of a construct is found by its own rules — an escape, a ``)`` inside a class."""
        assert mandatory_literal(r".*::.*a([)]b)cdef.*") == "cdef"
        assert mandatory_literal(r".*::.*(a\)b)cdef.*") == "cdef"
        assert mandatory_literal(r".*::.*[a\]b]xyz.*") == "xyz"
        assert mandatory_literal(r".*::.*[a|b]cdef.*") == "cdef", "a | inside a class is a member"
        assert mandatory_literal(r".*::.*a((b|c)d)efg.*") == "efg"

    def test_a_lookaround_or_a_quantified_group_claims_nothing_of_its_own(self) -> None:
        assert mandatory_literal(r".*::.*(?=abc)defg.*") == "defg"
        assert mandatory_literal(r".*::.*(abcdefgh)+xyz.*") == "xyz"
        assert mandatory_literal(r".*::.*x(abcdefgh)*yyy.*") == "yyy"


class TestWhatStillRefuses:
    """Each of these has no provable literal, or no end the scanner can find by counting."""

    @pytest.mark.parametrize("regex", [
        r".*::.*abc(?i)defgh.*",
        r".*::.*(?i:abc)defgh.*",
        r".*::.*(?-i:abc)defgh.*",
    ])
    def test_an_inline_flag_anywhere_refuses(self, regex: str) -> None:
        """A flag changes what CONTAINS would compare — ``(?i)`` makes the case not matter."""
        assert mandatory_literal(regex) is None

    def test_a_top_level_alternation_refuses(self) -> None:
        assert mandatory_literal(r".*Room.*save.*|.*update_rooms.*|.*recalcDefer.*") is None

    @pytest.mark.parametrize("regex", [
        r".*::.*(abcdef.*",
        r".*::.*[abcdef.*",
        r".*::.*[a-z&&[^b]]cdefg.*",
        r".*::.*[]a]bcdefg.*",
    ])
    def test_a_construct_whose_end_cannot_be_counted_refuses(self, regex: str) -> None:
        """Unclosed, a Java nested class (``[a[b]]``), or a class opening with ``]``, which the
        two dialects do not read alike."""
        assert mandatory_literal(regex) is None


# -- The property, on strings built to MATCH ---------------------------------------------------
#
# Random strings over a small alphabet almost never match a real anchor, so the tests above that
# sample them pass vacuously on most rows. These are generated FROM the regex's own parse tree
# (Python's `re._parser`, the grammar the stored patterns share with Java's): every choice an
# alternation, an optional group or a class offers is taken at random, and a string is kept only
# when the regex really matches it. A literal the regex does not force fails here.

_WIDE = string.ascii_letters + string.digits + "._/:-$|()[]{}"

#: The grammar Python itself parses a regex with. Imported by name: typeshed carries no stub for
#: ``re._parser``, and its predecessor ``sre_parse`` is deprecated since 3.11.
sre_parser: Any = importlib.import_module("re._parser")


def _in_class(items: list[tuple[Any, Any]], ch: str) -> bool:
    negate = False
    hit = False
    for op, av in items:
        name = str(op)
        if name == "NEGATE":
            negate = True
        elif name == "LITERAL":
            hit = hit or ch == chr(av)
        elif name == "RANGE":
            hit = hit or av[0] <= ord(ch) <= av[1]
        elif name == "CATEGORY":
            hit = hit or bool(re.fullmatch(_CATEGORY[str(av)], ch))
    return hit != negate


_CATEGORY = {
    "CATEGORY_DIGIT": r"\d", "CATEGORY_NOT_DIGIT": r"\D", "CATEGORY_WORD": r"\w",
    "CATEGORY_NOT_WORD": r"\W", "CATEGORY_SPACE": r"\s", "CATEGORY_NOT_SPACE": r"\S",
}


def _emit(items: Any, rng: random.Random, *, fold: bool = False) -> str:  # noqa: ANN401 - a parse tree
    """One string the tree matches; ``fold`` — under ``(?i)`` — gives each letter a random case."""
    out: list[str] = []
    for op, av in items:
        name = str(op)
        if name == "LITERAL":
            out.append(rng.choice([chr(av).lower(), chr(av).upper()]) if fold else chr(av))
        elif name == "NOT_LITERAL":
            out.append(rng.choice([c for c in _WIDE if ord(c) != av]))
        elif name == "ANY":
            out.append(rng.choice(_WIDE))
        elif name == "IN":
            out.append(rng.choice([c for c in _WIDE if _in_class(av, c)] or ["a"]))
        elif name == "CATEGORY":
            out.append(rng.choice([c for c in _WIDE if re.fullmatch(_CATEGORY[str(av)], c)]))
        elif name == "BRANCH":
            out.append(_emit(rng.choice(av[1]), rng, fold=fold))
        elif name == "SUBPATTERN":
            _group, add_flags, _del_flags, inner = av
            out.append(_emit(inner, rng, fold=fold or bool(add_flags & re.IGNORECASE)))
        elif name in ("MAX_REPEAT", "MIN_REPEAT", "POSSESSIVE_REPEAT"):
            low, high, inner = av
            count = rng.randint(low, min(high, low + 3))
            out.extend(_emit(inner, rng, fold=fold) for _ in range(count))
        # AT (anchors), ASSERT and ASSERT_NOT (lookarounds) consume nothing; a string they make
        # unmatchable is dropped by the fullmatch below.
    return "".join(out)


_BUILT_TO_MATCH = [
    *REGEXES,
    r".*::.*api_gateway\.(main|uuid_guard).*",
    r".*::.*\.repository($|\.)",
    r".*::.*scripts/(pg|qdrant)_migrate\.py.*",
    r".*::.*/mod4/(pkg4|lib4)/.*",
    r".*::.*ui/src/.*(Input|Compose|Editor|Draft|Form).*\.tsx.*",
    r".*::.*[Cc]onvention.*",
    r".*::.*x{2,}abcde.*",
    r".*::.*abcd{0,1}efg.*",
    r".*::.*a([)]b)cdef.*",
    r".*::.*(a\)b)cdef.*",
    r".*::.*[a\]b]xyz.*",
    r".*::.*[a|b]cdef.*",
    r".*::.*a((b|c)d)efg.*",
    r".*::.*(?=abc)abcdefg.*",
    r".*::.*(abcdefgh)+xyz.*",
    r".*::.*x(abcdefgh)*yyy.*",
    r".*::.*(abcdefg)?xyz.*",
    r".*::.*[abcdefgh]xyz.*",
    r".*::.*colou?rful.*",
    r"(?i).*::.*routes/tasks\.py.*",
    r".*::.*(?i:abc)defgh.*",
]


@pytest.mark.parametrize("regex", _BUILT_TO_MATCH)
def test_every_string_built_to_match_carries_the_literal(regex: str) -> None:
    """The implication the prefilter rests on — ``matches ⇒ contains the literal`` — over strings
    the regex's own grammar produced, with a known-answer control: enough of them must really
    match, or the check measured nothing."""
    literal = mandatory_literal(regex)
    compiled = re.compile(regex)
    rng = random.Random(len(regex) * 7919)
    tree = sre_parser.parse(regex)
    fold = bool(tree.state.flags & re.IGNORECASE)
    matched = 0
    for _ in range(300):
        candidate = _emit(tree, rng, fold=fold)
        if not compiled.fullmatch(candidate):
            continue
        matched += 1
        if literal is not None:
            assert literal in candidate, (
                f"{regex!r} matched {candidate!r}, which the prefilter would exclude: "
                f"{literal!r} is absent"
            )
    assert matched >= 100, f"only {matched} of 300 generated strings matched {regex!r}"

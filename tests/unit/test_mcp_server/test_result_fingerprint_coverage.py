"""Every tool reports what it delivered — no classifier, no list (AM-2.1.b).

The obvious design was a "delivering tools" set: work out which tools hand content
back, and require a result extractor for those. It was measured before being
built, and it does not hold up.

Deriving the set from what a module renders finds 23 tools across 5 modules and
MISSES `search_code`, which delegates its rendering to `formatters.py` and so
shows none of the markup locally. A classifier with false negatives is the wrong
failure direction here: the tools it silently excuses are exactly the ones nobody
will notice are unmeasured. And the project forbids a registry whose completeness
is required for correctness, preferring the guarantee to travel with the code.

So there is no classifier and no list. `result_extractor_for` returns a specific
extractor when one is registered and a universal default otherwise, which means a
tool cannot exist without one — including a tool added next month by someone who
never reads this file. Specific extractors are refinements, not the mechanism.

The default measures only what is true of any answer: how big it was, whether it
was empty, whether it declared degradation, whether it was an error. Counting
"entries" needs per-tool knowledge of the markup, which is precisely what a
refinement is for.
"""

from __future__ import annotations

import pytest
from ai_council_shared.telemetry.mcp_middleware import sanitise_result_fingerprint
from mcp_server.telemetry.fingerprints import (
    REGISTRY,
    RESULT_REGISTRY,
    default_result_fingerprint,
    result_extractor_for,
)

#: Five of these are LONG or MARKED-UP, and `sanitise_result_fingerprint` drops every one of them
#: on its own — measured, all five. Against those the gate asserts that an extractor does not echo
#: something the backstop would have removed anyway: true, and the half of the protection that is
#: reliable by construction.
#:
#: The last one is the half that is NOT. The sanitiser accepts `^[a-z][a-z_-]{0,31}$`, so a short
#: lowercase token is structurally indistinguishable from a legitimate enum (`decision`, `false`)
#: and nothing downstream can tell a branch name from a category. Measured: `stable`, `main` and
#: `fingerprints` all survive `sanitise_result_fingerprint` untouched. There the ONLY thing between
#: a user's branch name and the `mcp_tool_call` table is the extractor's own discipline — which is
#: what this gate exists to check and, until AF-57, never did.
#:
#: `acmecorp-stable` is branch-shaped rather than a bare word on purpose: a common noun could occur
#: inside a legitimate enum some future extractor returns, and a spurious red teaches people to
#: weaken the gate rather than to fix the leak.
PII_MARKERS = (
    "SECRET_TOKEN_abc123",
    "/etc/passwd",
    "-----BEGIN PRIVATE KEY-----",
    "feat/ACME-4412-customer-migration",
    "def transfer_funds(account, amount):",
    "acmecorp-stable",
)


def _registered_tool_names() -> list[str]:
    """The live registry, not a list written here — the point of the exercise."""
    names = sorted(REGISTRY._extractors)  # noqa: SLF001
    assert len(names) > 30, f"registry looks empty ({len(names)}); the gate would pass vacuously"
    return names


#: The measurement every reader of `mcp_tool_call` assumes is present on every row.
#: `get_tool_usage` counts `empty`/`degraded`/`error` across all tools at once, so a tool
#: missing one of them contributes to the denominator and never to that numerator — a
#: permanent zero that reads as "this never happens" rather than "this is not measured".
UNIVERSAL_FIELDS = ("chars", "empty", "degraded", "error")

#: Quoted in the failure message so the reader is told what shape to add, not merely that
#: something is missing. Kept in step with `_SAFE_ENUM` in mcp_middleware by that test's
#: own assertion — this string is a hint, never the rule.
_SAFE_ENUM_SHAPE = "^[a-z][a-z_-]{0,31}$"

SAMPLE_ANSWER = '<result><entry title="t">body</entry></result>'


@pytest.mark.parametrize("tool_name", _registered_tool_names())
def test_every_tool_reports_the_universal_fields(tool_name: str) -> None:
    """Universal by construction — and the earlier version of this test could not fail.

    It asserted `result_extractor_for(...) is not None`, but that function has a default
    and never returns `None`, so it passed for every tool no matter what the extractor
    did. Under it, three refinements replaced the baseline instead of extending it and
    stayed green for their whole life (AF-10).
    """
    fingerprint = sanitise_result_fingerprint(result_extractor_for(tool_name)(SAMPLE_ANSWER))
    missing = [f for f in UNIVERSAL_FIELDS if f not in fingerprint]
    assert not missing, (
        f"{tool_name}'s extractor dropped {missing} — those counters can never move for "
        f"it, while `measured_count` says the rows were measured"
    )


@pytest.mark.parametrize("tool_name", _registered_tool_names())
def test_emptiness_means_the_same_thing_for_every_tool(tool_name: str) -> None:
    """`empty` means "the tool answered with nothing", never anything tool-specific.

    The proto says so on `empty_count`, `followup.py::entries_from_fingerprint` reads it
    that way, and the panel renders it that way. A refinement that reuses the key for its
    own notion of emptiness — "the note body is blank" — puts two opposite meanings in
    one column, and nothing downstream can tell them apart.
    """
    extractor = result_extractor_for(tool_name)
    assert extractor(SAMPLE_ANSWER)["empty"] is False
    assert extractor("")["empty"] is True, (
        f"{tool_name} reports the same emptiness for an answer and for nothing at all"
    )


def test_at_least_one_marker_survives_the_sanitiser_alone() -> None:
    """The control on the MARKER SET, without which the gate above can go vacuous silently.

    `sanitise_result_fingerprint` is a structural filter: long values, uppercase, slashes,
    spaces and punctuation are dropped whatever an extractor does with them. So a marker set
    made only of such values tests the backstop, not the extractors — every tool passes because
    the sanitiser cleans up after it, and a tool that DID echo its input would pass too.

    Measured 2026-08-25 (AF-57): the five original markers were all of that kind. Each is
    dropped by the sanitiser on its own, so 5 x 52 assertions all held for a reason unrelated
    to the code they were pointed at.

    This asserts the opposite property directly: at least one marker must get PAST the
    sanitiser, so that at least one column of the matrix is decided by extractor discipline.
    Without it the set can drift back — a "tidy up the fixtures" commit is enough — and nothing
    anywhere turns red.
    """
    survivors = [
        marker
        for marker in PII_MARKERS
        if "echo" in sanitise_result_fingerprint({"echo": marker})
    ]

    assert survivors, (
        "every PII marker is stripped by sanitise_result_fingerprint itself, so "
        f"test_no_result_extractor_echoes_content passes without testing any extractor. "
        f"Add a short lowercase token (matching {_SAFE_ENUM_SHAPE}) that the sanitiser cannot "
        f"remove. Current markers: {list(PII_MARKERS)}"
    )


@pytest.mark.parametrize("tool_name", _registered_tool_names())
@pytest.mark.parametrize("marker", PII_MARKERS)
def test_no_result_extractor_echoes_content(tool_name: str, marker: str) -> None:
    """Applied to a realistic rendered answer, not a bare string.

    A response holds knowledge bodies, file content and code — more dangerous
    material than any request. The sanitiser is the backstop; this asserts the
    whole path, extractor plus sanitiser, on every tool at once.
    """
    rendered = (
        f'<result>\n  <entry title="{marker}">\n    {marker}\n  </entry>\n'
        f"  <fragment>{marker}</fragment>\n</result>"
    )
    extractor = result_extractor_for(tool_name)
    assert extractor is not None

    fingerprint = sanitise_result_fingerprint(extractor(rendered))

    joined = " ".join(f"{k}={v}" for k, v in fingerprint.items())
    assert marker not in joined, f"{tool_name} echoed {marker!r}: {fingerprint}"
    # Also catch a partial echo: any run of the marker long enough to identify it.
    assert marker[:16] not in joined, f"{tool_name} echoed a prefix of {marker!r}: {fingerprint}"


class TestTheDefault:
    def test_it_reports_size_and_emptiness(self) -> None:
        fp = sanitise_result_fingerprint(default_result_fingerprint("<x>hello</x>"))
        assert fp["chars"] == "12"
        assert fp["empty"] == "false"

    def test_an_empty_answer_is_reported_as_empty(self) -> None:
        fp = sanitise_result_fingerprint(default_result_fingerprint("   "))
        assert fp["empty"] == "true"
        assert fp["chars"] == "3"

    def test_it_reports_declared_degradation(self) -> None:
        """Continues AM-1.6.b-1 into measurement.

        An incomplete answer looked identical to a thin one in every metric the
        table carried; now the difference is queryable over time.
        """
        fp = sanitise_result_fingerprint(
            default_result_fingerprint('<brief>\n  <degraded note="…">…</degraded>\n</brief>'),
        )
        assert fp["degraded"] == "true"

    def test_it_reports_an_error_answer(self) -> None:
        fp = sanitise_result_fingerprint(default_result_fingerprint("<error>nope</error>"))
        assert fp["error"] == "true"

    def test_a_non_string_result_does_not_crash_it(self) -> None:
        """Tools mostly return strings, but nothing in the type system says so."""
        for value in (None, 42, {"a": 1}, ["x"]):
            fp = sanitise_result_fingerprint(default_result_fingerprint(value))
            assert "chars" in fp

    def test_it_never_reports_a_count_it_cannot_know(self) -> None:
        """`entries` needs per-tool markup knowledge, so the default omits it.

        Emitting a guessed count would be worse than omitting one: a wrong number
        is indistinguishable from a right one in a dashboard.
        """
        fp = sanitise_result_fingerprint(default_result_fingerprint("<a><b/><c/></a>"))
        assert "entries" not in fp


class TestRefinements:
    """Specific extractors add what the default cannot know."""

    def test_list_knowledge_counts_entries(self) -> None:
        rendered = (
            '<knowledge shown="2" total="7">\n'
            "  <entry type=\"note\"><title>a</title></entry>\n"
            "  <entry type=\"decision\"><title>b</title></entry>\n"
            "</knowledge>"
        )
        fp = sanitise_result_fingerprint(result_extractor_for("list_knowledge")(rendered))
        assert fp["entries"] == "2"
        assert fp["empty"] == "false"

    def test_check_conventions_counts_rules_delivered(self) -> None:
        rendered = (
            "<convention_check>\n"
            '  <project_convention severity="must" name="x">body</project_convention>\n'
            '  <project_convention severity="must" name="y">body</project_convention>\n'
            '  <path file="a.py"></path>\n'
            "</convention_check>"
        )
        fp = sanitise_result_fingerprint(
            result_extractor_for("check_conventions_before_editing")(rendered),
        )
        assert fp["rules"] == "2"
        assert fp["paths"] == "1"

    @pytest.mark.parametrize("tool_name", sorted(RESULT_REGISTRY))
    def test_a_refinement_still_reports_the_universal_fields(self, tool_name: str) -> None:
        """A refinement extends the baseline; it must not replace it.

        Parametrised over the WHOLE registry. It used to name `list_knowledge` alone —
        one hand-picked tool out of thirteen — which is why two refinements that replaced
        the baseline outright never tripped it.
        """
        fp = sanitise_result_fingerprint(RESULT_REGISTRY[tool_name]("<x/>"))
        for field in UNIVERSAL_FIELDS:
            assert field in fp, (
                f"{tool_name}'s refinement dropped the universal field {field!r}"
            )

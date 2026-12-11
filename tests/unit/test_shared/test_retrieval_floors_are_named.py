"""A similarity floor is a named constant with a measurement, never a float in an argument.

Four floors sat on one retrieval path as bare literals — 0.3, 0.3, 0.4, 0.5 — next to a fifth
(0.62) that had a measurement behind it. A float in a `score_threshold=` argument reads as
considered whether or not anyone considered it, so telling them apart meant going to look for a
measurement and not finding one. The sweep then showed that 0.3, 0.4 and 0.5 removed **no rows
at all** on any question of the corpus: they were not cautious floors, they were not floors.

## The file set is DERIVED, and that is the actual lesson (AF-225)

The obvious model for this gate was `test_vector_collection_registry.py`, which forbids a
collection name written as a literal. That gate is parametrised over a **hand-written list of
six files** — and that is exactly why it never saw
`api_gateway/routes/knowledge.py`, where `"architecture_insights"` is still spelled out. A gate
built against "four authors and four omissions" was itself built on a list maintained from
memory, and it had the same omission within months.

So this one walks the trees instead of naming files. A new service, a new module, a new call
site is covered the moment it exists.
"""

from __future__ import annotations

import ast
import pathlib
from collections.abc import Iterator

import pytest
from ai_council_shared import retrieval_floors
from ai_council_shared.embedding_model import BGE_SMALL_EN

REPO_ROOT = pathlib.Path(__file__).resolve().parents[3]

#: Trees whose Python this project writes. Generated stubs and tests are out: stubs are output,
#: and a test is allowed to name the number it is asserting about.
_SOURCE_ROOTS = ("services", "packages/shared/src", "packages/analysis-plugins/src")
_SKIP_PARTS = {"__pycache__", "node_modules", ".venv", "build", "dist", "tests", "genproto"}

#: Keyword arguments that carry a similarity cutoff. Not "any float": a limit, a weight or a
#: timeout is not a floor, and a gate that flags every number is a gate somebody silences.
_FLOOR_ARGUMENTS = frozenset({"min_score", "min_similarity"})

#: The registry's function that applies a code-side floor to an answer (ADR-199). Since
#: `SearchRequest.score_threshold` was removed no floor travels to vector-service: a code floor
#: reaches a search as this call's first argument, beside the collection whose answer it reads.
_CODE_FLOOR_APPLIER = "code_floor_on"

#: The module allowed to hold the numbers — it is the registry.
_REGISTRY = "packages/shared/src/ai_council_shared/retrieval_floors.py"


def _python_sources() -> list[pathlib.Path]:
    return [
        path
        for root in _SOURCE_ROOTS
        for path in (REPO_ROOT / root).rglob("*.py")
        if path.is_file() and not _SKIP_PARTS.intersection(path.parts)
    ]


def _literal_floors(path: pathlib.Path) -> list[str]:
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except (OSError, SyntaxError, UnicodeDecodeError):
        return []
    found: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Compare):
            # Since ADR-199 a floor is applied to the answer, so its literal form is a comparison:
            # `r.score >= 0.62` reads as measured exactly as `score_threshold=0.62` did.
            sides = [node.left, *node.comparators]
            if any(_is_score(side) for side in sides):
                found.extend(
                    f"{_where(path)}:{node.lineno} — score compared with {side.value}"  # type: ignore[attr-defined]
                    for side in sides if _is_number(side)
                )
        elif isinstance(node, ast.Call):
            if _called_name(node) == _CODE_FLOOR_APPLIER and node.args and _is_number(node.args[0]):
                found.append(
                    f"{_where(path)}:{node.lineno} — "
                    f"{_CODE_FLOOR_APPLIER}({node.args[0].value}, ...)",  # type: ignore[attr-defined]
                )
            for keyword in node.keywords:
                if keyword.arg in _FLOOR_ARGUMENTS and _is_number(keyword.value):
                    found.append(
                        f"{_where(path)}:{node.lineno} — "
                        f"{keyword.arg}={keyword.value.value}",  # type: ignore[attr-defined]
                    )
        elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            # A DEFAULT is a floor too, and this is where the ones that survived were hiding.
            #
            # The first version of this gate walked calls only, so `min_similarity=0.85` as a
            # parameter default was invisible — and that is exactly the form the curator's
            # clustering bar took, in four files across three services, beside a proto comment
            # promising a fifth number. A default is MORE load-bearing than a call argument,
            # not less: every caller that says nothing inherits it.
            for name, default in _defaults(node):
                if name in _FLOOR_ARGUMENTS and _is_number(default):
                    found.append(
                        f"{_where(path)}:{default.lineno} — "
                        f"{name}={default.value} (default)",  # type: ignore[attr-defined]
                    )
    return found


def _where(path: pathlib.Path) -> str:
    """Repo-relative when it can be, absolute otherwise.

    The absolute branch is not defensive padding: the control tests plant a file in `tmp_path`
    to prove this detector still detects, and a reporter that raised on any path outside the
    repository would make its own control impossible to write.
    """
    try:
        return str(path.relative_to(REPO_ROOT))
    except ValueError:
        return str(path)


def _is_score(node: ast.expr) -> bool:
    """`<row>.score` — the cosine a search answer carries."""
    return isinstance(node, ast.Attribute) and node.attr == "score"


def _called_name(node: ast.Call) -> str:
    func = node.func
    if isinstance(func, ast.Name):
        return func.id
    return func.attr if isinstance(func, ast.Attribute) else ""


def _is_number(node: ast.expr) -> bool:
    return (
        isinstance(node, ast.Constant)
        and isinstance(node.value, int | float)
        and not isinstance(node.value, bool)
    )


def _defaults(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
) -> Iterator[tuple[str, ast.expr]]:
    """Every (parameter name, default) pair of a signature, positional and keyword-only.

    Both halves, because `*, min_score: float = 0.7` is the same defect as
    `min_score: float = 0.7` and a check that walked only `args.defaults` would pass one of
    the two real offenders this gate was extended to catch.
    """
    args = node.args
    positional = [*args.posonlyargs, *args.args]
    for arg, default in zip(positional[len(positional) - len(args.defaults):],
                            args.defaults, strict=True):
        yield arg.arg, default
    for arg, kw_default in zip(args.kwonlyargs, args.kw_defaults, strict=True):
        if kw_default is not None:
            yield arg.arg, kw_default


class TestTheDetectorActuallyDetects:
    """The control for the sweep above, which passes on a clean tree either way.

    `test_no_similarity_floor_is_written_as_a_literal` is green when the tree is clean AND
    when the detector is broken, and those two must never look the same. This plants each
    shape the detector claims to catch and requires it to be found — including the shape the
    detector was BLIND to until AF-271, so a future simplification back to call-arguments-only
    fails here instead of silently reopening the hole.
    """

    @pytest.mark.parametrize(
        ("source", "why"),
        [
            ("find(query, min_score=0.62)", "call keyword"),
            ("rows = [r for r in answer.results if r.score >= 0.62]", "comparison with a score"),
            ("floor = code_floor_on(0.3, model)", "a code floor applied as a number"),
            ("def curate(project, min_similarity: float = 0.85): ...", "positional default"),
            ("def find(query, *, min_score: float = 0.7): ...", "keyword-only default"),
        ],
    )
    def test_a_planted_literal_is_found(
        self, source: str, why: str, tmp_path: pathlib.Path,
    ) -> None:
        planted = tmp_path / "planted.py"
        planted.write_text(source, encoding="utf-8")
        assert _literal_floors(planted), f"the detector missed a {why}: {source}"

    @pytest.mark.parametrize(
        "source",
        [
            "find(query, min_score=FLOOR)",
            "rows = [r for r in answer.results if r.score >= floor]",
            "floor = code_floor_on(CODE_SIMILARITY_FLOOR, model)",
            "if attempt.count >= 3: ...",
            "def duplicates(entry, min_similarity: float = PAIR_BAR): ...",
            "def page(project, limit: int = 50): ...",
            "def toggle(project, min_score: bool = False): ...",
        ],
    )
    def test_a_named_floor_is_not_flagged(
        self, source: str, tmp_path: pathlib.Path,
    ) -> None:
        """The other half of the control: a detector that flagged everything would pass above.

        `limit=50` is here because the argument NAME is what makes a number a floor — a gate
        that flagged every numeric default would be unusable and would be turned off.
        """
        planted = tmp_path / "planted.py"
        planted.write_text(source, encoding="utf-8")
        assert not _literal_floors(planted)


def test_there_are_sources_to_check() -> None:
    """Guard against the sweep walking an empty tree and reporting success."""
    sources = _python_sources()
    assert len(sources) > 100, f"only {len(sources)} python files — the roots moved"
    assert any(
        f"{_CODE_FLOOR_APPLIER}(" in path.read_text(encoding="utf-8") for path in sources
    ), f"no file calls {_CODE_FLOOR_APPLIER} — this check has nothing to guard"


def test_no_similarity_floor_is_written_as_a_literal() -> None:
    offenders = [
        line
        for path in _python_sources()
        if path.relative_to(REPO_ROOT).as_posix() != _REGISTRY
        for line in _literal_floors(path)
    ]
    assert not offenders, (
        "a similarity floor is written as a literal: " + "; ".join(offenders)
        + ". Import it from ai_council_shared.retrieval_floors, where each floor carries what "
        "it removes and what that costs — a number in an argument reads as measured whether "
        "or not anyone measured it, which is the whole of AF-201."
    )


class TestTheRegistryStaysHonest:
    def test_every_floor_says_what_it_is_worth(self) -> None:
        """A floor with no prose is a floor with no reason, which is what this replaced.

        Derived from `__all__` rather than from a list here: adding a floor without explaining
        it is exactly the omission worth catching, and a list in this file would have to be
        updated by the same person making that omission.
        """
        source = pathlib.Path(retrieval_floors.__file__).read_text(encoding="utf-8")
        undocumented = []
        checked = 0
        for name in retrieval_floors.__all__:
            exported = getattr(retrieval_floors, name)
            if callable(exported):
                # A helper that RESOLVES a floor rather than being one. Its obligation is a
                # docstring: it is checked here rather than skipped, because "the registry
                # exports something nobody explained" is the omission worth catching whatever
                # shape the something has.
                checked += 1
                if len((exported.__doc__ or "").strip().splitlines()) < 2:
                    undocumented.append(name)
                continue
            declaration = source.find(f"\n{name}: Final")
            assert declaration > 0, f"{name} is exported but not declared"
            # The comment block immediately above the declaration.
            preceding = source[:declaration].rsplit("\n\n", 1)[-1]
            checked += 1
            if len([line for line in preceding.splitlines() if line.startswith("#:")]) < 2:
                undocumented.append(name)
        assert checked == len(retrieval_floors.__all__), (
            "some exported name was neither a declared constant nor a callable, so it was "
            "silently skipped — which is how an unexplained floor would slip through"
        )
        assert not undocumented, (
            f"{undocumented} are declared with no reason beside them. Every floor here says "
            f"either what was measured or that nothing was — an undocumented one is "
            f"indistinguishable from the literals this registry replaced."
        )

    def test_the_measured_floor_sits_in_the_band_the_sweep_allows(self) -> None:
        """Absolute, not relative to each other — on the model the sweep ran on.

        The previous version of this check compared the floor with itself plus a delta and
        survived a mutation setting it to 0.99. These bounds come from the 2026-08-20 sweep on
        bge-small: below 0.62 nothing is removed at all, and at 0.70 recall@10 collapses from
        0.375 to 0.083. (`ask_question`, `find_similar_implementations` and the unbound-rule net
        all read this one floor, by the model that answered.)
        """
        name = "relevance floor of bge-small"
        value = retrieval_floors.relevance_floor_for_model(BGE_SMALL_EN.name)
        assert value is not None
        assert 0.62 <= value < 0.70, (
            f"{name} = {value} is outside the measured band: below 0.62 it removes nothing "
            f"(so it is not a floor), at 0.70 it removes the answers. Moving it means "
            f"re-running tests/integration/test_knowledge_retrieval_sweep.py, not editing this."
        )


#: What the AF-261 sweep licenses for a floor guarding `code_elements`, keyed by what the
#: floor's QUERY is. Two bands rather than one, and that is the finding rather than a detail.
#:
#: A QUESTION against `code_elements` first costs recall at 0.62 — R@10 falls 0.963 -> 0.880 on
#: `python_clean_arch_retrieval.json`. A PATH query keeps every row until 0.75 and scores nothing
#: below 0.609 at all, so it is a different axis with a different action point. Collapsing the
#: two into one band would be the borrowing this registry exists to prevent, one level down.
#:
#: Neither band has a measured LOWER bound, and that is deliberate: the sweep shows 0.3 and 0.4
#: remove nothing, which is a fact recorded beside those constants, not a failure. A floor that
#: does nothing is honest as long as it says so; a floor raised past the measured cost is not.
_CODE_FLOOR_BANDS: dict[str, tuple[float, float]] = {
    "CODE_SIMILARITY_FLOOR": (0.0, 0.62),
    "BRIEFING_SIMILARITY_FLOOR": (0.0, 0.62),
    "POSITIVE_EXAMPLE_FLOOR": (0.0, 0.75),
}


def _floors_guarding(collection_name: str) -> dict[str, list[str]]:
    """Floor constants passed to a search that names ``collection_name``, and where.

    DERIVED from the call sites rather than listed here, for the reason the module docstring
    gives about AF-225: a gate whose subject set is written by hand acquires the same omission
    it was built to catch. A fourth floor over `code_elements` shows up here the moment it is
    written, and `_CODE_FLOOR_BANDS` then has to say what the sweep says about it.
    """
    found: dict[str, list[str]] = {}
    for path in _python_sources():
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except (OSError, SyntaxError, UnicodeDecodeError):
            continue
        for node in ast.walk(tree):
            # `code_floor_on(FLOOR, model_that_answered(resp.model, CODE_ELEMENTS))`: the floor,
            # applied to the answer of a search over the collection named beside it (ADR-199).
            if not isinstance(node, ast.Call) or _called_name(node) != _CODE_FLOOR_APPLIER:
                continue
            if not node.args or not isinstance(node.args[0], ast.Name):
                continue
            beside = [n for arg in node.args[1:] for n in ast.walk(arg)]
            if any(isinstance(n, ast.Name) and n.id == collection_name for n in beside):
                found.setdefault(node.args[0].id, []).append(f"{_where(path)}:{node.lineno}")
    return found


class TestTheCodeSideFloorsCarryTheirOwnBand:
    """AF-261 — the three floors over `code_elements`, and the band their own sweep allows.

    The knowledge floors above are pinned against the live knowledge sweep. These could not be,
    because that corpus has knowledge gold and no code gold — so until AF-261 they were pinned
    against nothing at all, which is how a floor sits unexamined for a year while looking
    considered. They are now pinned against
    `tests/integration/test_retrieval_vector_adapter.py::TestTheCodeSideFloorsAreMeasured`.
    """

    def test_the_subject_set_is_derived_and_matches_what_the_sweep_covered(self) -> None:
        """A floor over code that nobody swept must fail BY NAME, not be silently skipped."""
        derived = _floors_guarding("CODE_ELEMENTS")
        assert derived, (
            "no floor constant reaches a search naming CODE_ELEMENTS — either the call sites "
            "moved or this walk no longer sees them, and an empty subject set makes every "
            "assertion below vacuously true"
        )
        unswept = sorted(set(derived) - set(_CODE_FLOOR_BANDS))
        assert not unswept, (
            f"{unswept} guard code_elements and the AF-261 sweep says nothing about them "
            f"(seen at {[site for name in unswept for site in derived[name]]}). Add an arm to "
            f"tests/integration/test_retrieval_vector_adapter.py and record the band here."
        )
        retired = sorted(set(_CODE_FLOOR_BANDS) - set(derived))
        assert not retired, (
            f"{retired} have a measured band here but no longer guard code_elements — a band "
            f"kept for a floor nobody applies is the stalest kind of measurement"
        )

    @pytest.mark.parametrize("name", sorted(_CODE_FLOOR_BANDS))
    def test_a_code_floor_stays_inside_its_measured_band(self, name: str) -> None:
        """Absolute bounds from the sweep, and the two subjects do NOT share one.

        The upper bound is the first value the sweep measured a cost at, so crossing it is a
        product decision that needs the sweep re-run — not an edit here. The sweep's own
        instrument error points the safe way: 48 points of one small project put gold inside the
        top 10 far more easily than a real codebase does, so it understates what a high floor
        costs and these ceilings are, if anything, generous.
        """
        low, high = _CODE_FLOOR_BANDS[name]
        value = getattr(retrieval_floors, name)
        assert low <= value < high, (
            f"{name} = {value} is outside the band AF-261 measured for its query kind "
            f"[{low}, {high}). Moving it means re-running "
            f"tests/integration/test_retrieval_vector_adapter.py::"
            f"TestTheCodeSideFloorsAreMeasured, not editing this."
        )

    def test_the_two_query_kinds_did_not_get_one_band(self) -> None:
        """The control for the parametrised test above, which passes either way today.

        The whole point of AF-261's path arm is that a path query and a question query are
        different axes — 0.62 against 0.75. A later tidy-up that gives all three floors one band
        would make the test above look identical and quietly reinstate the borrowing this
        registry forbids, so the distinction is asserted rather than left to the data.
        """
        ceilings = {high for _low, high in _CODE_FLOOR_BANDS.values()}
        assert len(ceilings) > 1, (
            "every code floor now shares one ceiling — the path query's scale (all rows kept "
            "to 0.70, first cut at 0.75) and the question query's (recall falls at 0.62) were "
            "measured apart, and one band cannot describe both"
        )

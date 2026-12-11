"""Per-project scan exclusions: parsing, matching, and glob merging (ADR-040 §6.7).

The operator types ONE pattern; two consumers read it in different dialects — the
matcher (gitignore, via pathspec) drives the build-target discovery and the C#-flavor
routing, while ``sonar.exclusions`` is Ant-style. Every test below exists because a
pattern that means "this subtree" to one of them once meant "nothing" to the other,
so the UI promise ("neither analyzed nor built") was silently half true.
"""

from __future__ import annotations

import re

import pytest
from ai_council_shared.scan_exclusions import (
    build_exclusion_spec,
    is_excluded,
    merge_exclusion_globs,
    parse_exclusions,
)


class TestParseExclusions:
    def test_empty_input_yields_no_patterns(self) -> None:
        assert parse_exclusions("") == []
        assert parse_exclusions("   ") == []

    def test_splits_on_commas_and_newlines_and_strips(self) -> None:
        raw = "tests/reference/**, vendor/**\n  docs/**  "
        assert parse_exclusions(raw) == ["tests/reference/**", "vendor/**", "docs/**"]

    def test_drops_empties_and_deduplicates_preserving_order(self) -> None:
        raw = "vendor/**,,tests/**, vendor/**,"
        assert parse_exclusions(raw) == ["vendor/**", "tests/**"]

    def test_negation_is_dropped_because_sonar_cannot_express_it(self) -> None:
        # Honouring it in the matcher alone would make the build and the analyzer
        # disagree about the same path — worse than not supporting it.
        assert parse_exclusions("vendor/**, !vendor/keep/**") == ["vendor/**"]

    def test_leading_slash_is_preserved_as_the_anchor_it_means(self) -> None:
        # "/vendor" = the ROOT vendor dir, not any vendor dir at any depth.
        assert parse_exclusions("/vendor") == ["/vendor"]


#: (pattern, path it must exclude) — every shape an operator plausibly types.
_EXCLUDES = [
    ("tests/reference", "tests/reference/projects/csharp_efcore/Shop.csproj"),
    ("tests/reference/**", "tests/reference/projects/csharp_efcore/Shop.csproj"),
    ("tests/reference/", "tests/reference/projects/App.csproj"),
    ("reference", "tests/reference/projects/App.csproj"),        # slash-free: any depth
    ("Fixtures.csproj", "tests/deep/Fixtures.csproj"),           # bare filename
    ("**/vendor", "third_party/vendor/Lib.csproj"),              # any-depth directory
    ("src/*/fixtures", "src/a/fixtures/F.csproj"),               # single-segment wildcard
    ("tests/ref*", "tests/reference/App.csproj"),                # trailing wildcard dir
    ("/vendor", "vendor/Lib.csproj"),                            # anchored to the root
]


class TestBothConsumersAgree:
    """The same string must exclude the same paths for the analyzer AND the build.

    Left column: the matcher (pathspec) — what the build-target discovery and the
    flavor routing see. Right column: the Ant globs handed to ``sonar.exclusions``.
    A pattern that only one of them honours is the original defect, in a new costume.
    """

    @pytest.mark.parametrize(("pattern", "path"), _EXCLUDES)
    def test_matcher_excludes_the_path(self, pattern: str, path: str) -> None:
        spec = build_exclusion_spec(parse_exclusions(pattern))
        assert is_excluded(path, spec)

    @pytest.mark.parametrize(("pattern", "path"), _EXCLUDES)
    def test_analyzer_gets_a_glob_that_covers_the_subtree(
        self, pattern: str, path: str,
    ) -> None:
        globs = merge_exclusion_globs("", parse_exclusions(pattern)).split(",")
        # Ant matches only what it spells out, so a directory pattern must carry an
        # explicit subtree glob — otherwise the analyzer still reports every file
        # under it while the build skips them.
        assert any(g.endswith("/**") for g in globs), globs
        # And a non-anchored pattern must say "any depth" explicitly (Ant has no
        # such default), which the matcher gives for free.
        if not pattern.startswith("/") and "/" not in pattern.strip("/"):
            assert all(g.startswith("**/") for g in globs), globs


class TestAnchoring:
    def test_anchored_pattern_does_not_float_to_other_depths(self) -> None:
        # "/vendor" must NOT swallow third_party/vendor — the operator anchored it.
        spec = build_exclusion_spec(parse_exclusions("/vendor"))
        assert is_excluded("vendor/Lib.csproj", spec)
        assert not is_excluded("third_party/vendor/Lib.csproj", spec)

    def test_path_with_a_slash_is_anchored_to_the_root(self) -> None:
        spec = build_exclusion_spec(parse_exclusions("tests/reference"))
        assert is_excluded("tests/reference/App.csproj", spec)
        assert not is_excluded("deep/tests/reference/App.csproj", spec)

    def test_keeps_paths_outside_the_glob(self) -> None:
        spec = build_exclusion_spec(parse_exclusions("tests/reference/**"))
        assert not is_excluded("src/App/App.csproj", spec)
        # A sibling whose name merely starts the same way is NOT excluded.
        assert not is_excluded("tests/reference_helpers/App.csproj", spec)

    def test_suffix_glob_matches_at_any_depth(self) -> None:
        spec = build_exclusion_spec(parse_exclusions("**/*.generated.cs"))
        assert is_excluded("src/deep/nested/Model.generated.cs", spec)
        assert not is_excluded("src/deep/nested/Model.cs", spec)

    def test_no_patterns_excludes_nothing(self) -> None:
        spec = build_exclusion_spec([])
        assert spec is None
        assert not is_excluded("anything/at/all.cs", spec)


class TestMergeExclusionGlobs:
    def test_appends_user_patterns_to_the_language_baseline(self) -> None:
        merged = merge_exclusion_globs(
            "**/*.java,**/*.cs", parse_exclusions("tests/reference/**"))
        assert merged == "**/*.java,**/*.cs,tests/reference/**"

    def test_no_user_patterns_leaves_the_baseline_untouched(self) -> None:
        assert merge_exclusion_globs("**/*.java", []) == "**/*.java"

    def test_deduplicates_against_the_baseline(self) -> None:
        merged = merge_exclusion_globs(
            "**/*.java", parse_exclusions("**/*.java, vendor/**")).split(",")
        assert merged.count("**/*.java") == 1
        assert "vendor/**" in merged

    def test_a_file_pattern_also_gets_a_subtree_glob_and_that_is_fine(self) -> None:
        # The subtree form is appended by a deliberately DUMB rule (anything not
        # already ending in `**`), so a file pattern picks up a `.../**` that matches
        # nothing — harmless. The alternative, guessing "is this a file?" from a dot
        # in the name, would silently under-exclude a directory like `dist.old`.
        merged = merge_exclusion_globs("", parse_exclusions("**/*.generated.cs"))
        assert "**/*.generated.cs" in merged.split(",")


class TestDialectsAgreeDifferentially:
    """Cross-check the two dialects on a battery, not just on hand-picked cases.

    The bug this guards has now appeared twice in different costumes (a bare
    directory, then slash-free / wildcard / anchored patterns), each time because a
    fix was written for the ONE input that had bitten us. So instead of trusting a
    list of examples, model SonarQube's Ant matcher and assert it agrees with the
    real pathspec matcher for every pattern × path pair.
    """

    @staticmethod
    def _ant_regex(glob: str) -> re.Pattern[str]:
        # Ant (SonarQube): ** spans directories, * and ? do not.
        out: list[str] = []
        i = 0
        while i < len(glob):
            if glob.startswith("**/", i):
                out.append("(?:.*/)?")
                i += 3
            elif glob.startswith("**", i):
                out.append(".*")
                i += 2
            elif glob[i] == "*":
                out.append("[^/]*")
                i += 1
            elif glob[i] == "?":
                out.append("[^/]")
                i += 1
            else:
                out.append(re.escape(glob[i]))
                i += 1
        return re.compile("^" + "".join(out) + "$")

    def _ant_excluded(self, path: str, globs: list[str]) -> bool:
        return any(self._ant_regex(g).match(path) for g in globs if g)

    @pytest.mark.parametrize("pattern", [
        "tests/reference", "tests/reference/", "tests/reference/**", "reference",
        "Fixtures.csproj", "**/vendor", "src/*/fixtures", "tests/ref*", "/vendor",
        "vendor/", "**/*.generated.cs", "*.generated.cs", "src/**/fixtures",
        "/vendor*", "docs",
    ])
    @pytest.mark.parametrize("path", [
        "tests/reference/projects/csharp/Shop.csproj", "tests/reference/App.csproj",
        "deep/tests/reference/App.csproj", "src/App/App.csproj",
        "third_party/vendor/Lib.csproj", "vendor/Lib.csproj",
        "src/a/fixtures/F.csproj", "tests/deep/Fixtures.csproj",
        "src/x/Model.generated.cs", "tests/reference_helpers/App.csproj",
        "docs/a/b.md", "src/deep/fixtures/x.cs", "vendor2/Lib.csproj",
    ])
    def test_matcher_and_analyzer_exclude_exactly_the_same_paths(
        self, pattern: str, path: str,
    ) -> None:
        canonical = parse_exclusions(pattern)
        by_matcher = is_excluded(path, build_exclusion_spec(canonical))
        by_analyzer = self._ant_excluded(
            path, merge_exclusion_globs("", canonical).split(","))
        assert by_matcher == by_analyzer, (
            f"{pattern!r} excludes {path!r} for the "
            f"{'matcher' if by_matcher else 'analyzer'} but not the other")

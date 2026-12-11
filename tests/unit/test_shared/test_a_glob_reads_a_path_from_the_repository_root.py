"""A path glob is read from the repository root, whatever spelling of the path a caller sends (ADR-148).

## The defect, measured 2026-09-23

The graph stores a file's path from the PROJECT root, and every project's repositories sit there
as subdirectories: 26 of 27 base projects on the stand store `<repo>/…` (`ai-council/services/…`,
`airflow/dags/…`). The callers disagree about that segment:

    host hook      adds `<repo>/` only when the session directory is named like the repository
                   (the `ai_council` checkout is not named `ai-council`, so it sends `services/…`)
    task stand     sends `<repo>/services/…` — its working directory is the project root
    reviewer       sends the path without the segment
    check_conventions  whatever the agent types

and a glob matched against the spelling it was handed reached only the surfaces that happened to
spell the path its author's way. The ADR-140 path rule of this very project carried BOTH spellings
of every glob to get delivered at all.

## What is asserted

The repository segment is read off by the project's own repository names — never by "the first
segment", which is not a repository everywhere (`1c82898c` stores `packages/…` under a repository
named `e2e-import-target`; branch overlays store paths with no segment at all). A glob without a
repository name then governs that path in every repository; a glob that starts with one governs
that repository only.

Every row with roots carries its control: the same path and glob with NO roots, the answer
before ADR-148 — so a row that passes for the wrong reason (the roots were never consulted) shows.
"""

from __future__ import annotations

import pytest
from ai_council_shared.pattern_matching import path_matches_globs, repo_path_readings

SINGLE = ("ai-council",)
MULTI = ("airflow", "db-setup", "devenv")


class TestOneRepository:
    @pytest.mark.parametrize(
        ("path", "glob", "before"),
        [
            # the host hook's spelling against a glob written from the repository root
            ("services/api-gateway/src/main.py", "services/*/src/**", True),
            # the task stand's spelling of the same file — reached only since ADR-148
            ("ai-council/services/api-gateway/src/main.py", "services/*/src/**", False),
            # a glob written from the project root, a path from the repository root
            ("services/api-gateway/src/main.py", "ai-council/services/*/src/**", False),
            # both from the project root — reached before and after
            ("ai-council/services/api-gateway/src/main.py", "ai-council/services/*/src/**", True),
        ],
    )
    def test_every_spelling_of_one_file_is_one_file(
        self, path: str, glob: str, before: bool,
    ) -> None:
        assert path_matches_globs(path, [glob], repo_roots=SINGLE) is True
        assert path_matches_globs(path, [glob]) is before, "the control: no roots, old answer"

    @pytest.mark.parametrize(
        "path",
        [
            # the repository segment is stripped, never an arbitrary one — `docs/*.md` must not
            # claim `other/docs/x.md` through the back door
            "ai-council/other/docs/x.md",
            "other/docs/x.md",
            "ai-council/docs/nested/x.md",
        ],
    )
    def test_the_glob_stays_anchored_at_both_ends(self, path: str) -> None:
        assert path_matches_globs(path, ["docs/*.md"], repo_roots=SINGLE) is False

    def test_a_graph_stored_without_the_segment_still_matches(self) -> None:
        # `1c82898c`: one repository named `e2e-import-target`, paths stored as `packages/…`.
        roots = ("e2e-import-target",)
        assert path_matches_globs("packages/core/x.py", ["packages/**"], repo_roots=roots)
        assert path_matches_globs(
            "packages/core/x.py", ["e2e-import-target/packages/**"], repo_roots=roots,
        ), "an unprefixed path of a one-repository project belongs to that repository"


class TestSeveralRepositories:
    @pytest.mark.parametrize("path", ["airflow/dags/load.py", "db-setup/dags/load.py"])
    def test_a_glob_without_a_repository_governs_every_repository(self, path: str) -> None:
        assert path_matches_globs(path, ["dags/**"], repo_roots=MULTI) is True
        assert path_matches_globs(path, ["dags/**"]) is False, "the control: no roots, old answer"

    def test_a_glob_naming_a_repository_governs_that_repository_only(self) -> None:
        assert path_matches_globs("airflow/dags/load.py", ["airflow/dags/**"], repo_roots=MULTI)
        assert not path_matches_globs(
            "db-setup/dags/load.py", ["airflow/dags/**"], repo_roots=MULTI,
        )

    def test_a_path_that_names_no_repository_is_matched_repository_relative(self) -> None:
        # The stated blind spot: the caller did not say which repository, so a glob restricted
        # to one repository cannot be refused on evidence — it is delivered.
        assert path_matches_globs("dags/load.py", ["airflow/dags/**"], repo_roots=MULTI)
        assert path_matches_globs("dags/load.py", ["dags/**"], repo_roots=MULTI)


class TestARepositoryNamedLikeItsTopDirectory:
    """mem0ai/mem0, 2026-11-16 (defect f98e1d65): repository `mem0`, its package in `mem0/`.

    A first segment equal to the repository's name is two things at once — the repository, or the
    package directory at the repository's root. Read only as the repository, NO spelling of a glob
    reached every road: the graph stores `mem0/mem0/vector_stores/x.py`, a hook in a checkout sends
    `mem0/vector_stores/x.py`, the reviewer `vector_stores/x.py`; the glob the tool's own text asks
    for (`mem0/vector_stores/**`, "from the repository root") previewed 0 of 1 834 files.
    """

    ROOTS = ("mem0",)
    PATHS = (
        "mem0/mem0/vector_stores/qdrant.py",  # the graph and a task stand: from the project root
        "mem0/vector_stores/qdrant.py",  # a hook in a checkout: from the repository root
    )

    @pytest.mark.parametrize("glob", ["mem0/vector_stores/**", "mem0/mem0/vector_stores/**"])
    @pytest.mark.parametrize("path", PATHS)
    def test_either_spelling_of_the_glob_reaches_either_spelling_of_the_path(
        self, path: str, glob: str,
    ) -> None:
        assert path_matches_globs(path, [glob], repo_roots=self.ROOTS) is True

    @pytest.mark.parametrize("path", PATHS)
    def test_the_glob_still_names_only_that_directory(self, path: str) -> None:
        # Control: the other readings must not loosen the anchor — `llms/**` is not
        # `vector_stores/**`, and a sibling package is not the package.
        for glob in ("mem0/llms/**", "mem0/mem0/llms/**", "vector_stores/x/**"):
            assert path_matches_globs(path, [glob], repo_roots=self.ROOTS) is False, glob

    def test_the_defect_as_measured(self) -> None:
        # The measured row, so a revert to "the repository, never the directory" is red here.
        assert path_matches_globs(
            "mem0/mem0/vector_stores/qdrant.py", ["mem0/vector_stores/**"], repo_roots=self.ROOTS,
        )

    def test_another_repository_s_glob_still_stays_out(self) -> None:
        # Several repositories, one of them `mem0`: a glob naming `airflow` does not reach `mem0`.
        roots = ("mem0", "airflow")
        assert not path_matches_globs(
            "mem0/mem0/vector_stores/qdrant.py", ["airflow/vector_stores/**"], repo_roots=roots,
        )
        assert path_matches_globs(
            "mem0/mem0/vector_stores/qdrant.py", ["mem0/vector_stores/**"], repo_roots=roots,
        )


class TestTheReadings:
    @pytest.mark.parametrize(
        ("path", "roots", "expected"),
        [
            (
                "ai-council/services/x.py", SINGLE,
                (("ai-council", "services/x.py"), ("", "ai-council/services/x.py")),
            ),
            (
                "/ai-council/services/x.py", SINGLE,
                (("ai-council", "services/x.py"), ("", "ai-council/services/x.py")),
            ),
            ("services/x.py", SINGLE, (("", "services/x.py"),)),
            ("ai-council", SINGLE, (("ai-council", ""), ("", "ai-council"))),
            # a directory merely STARTING with a repository's name is not that repository
            ("ai-council-old/x.py", SINGLE, (("", "ai-council-old/x.py"),)),
            ("devenv/compose.yml", MULTI, (("devenv", "compose.yml"), ("", "devenv/compose.yml"))),
            ("services/x.py", (), (("", "services/x.py"),)),
        ],
    )
    def test_the_repository_is_read_off_by_name_and_the_directory_reading_kept(
        self, path: str, roots: tuple[str, ...], expected: tuple[tuple[str, str], ...],
    ) -> None:
        assert repo_path_readings(path, roots) == expected

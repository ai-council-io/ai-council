"""A carried verdict's quotes are read again at the new commit, from the clone (KR-12).

The orchestrator holds the clones, so the half of the carry that reads files is here: ONE
``git cat-file --batch`` per repository per pass reads every file every candidate needs, at the commit
each candidate would stand on, and every quote of a ``code`` or ``diff`` ground must be found in it
word for word (`ground_found`, R-KR-16). These tests run a real git in a temporary repository, so a
reader that asks git per file, reads the working tree instead of the commit, or takes a missing file
for an empty one answers differently.
"""

from __future__ import annotations

import subprocess
import time
from pathlib import Path

import pytest
from ai_council_proto.ai_council.graph.v1 import CarryCandidate, CarryGround
from graph_service.domain.claim_carry import CARRY_CANDIDATES_PER_PASS
from orchestrator_service.activities import claim_carry
from orchestrator_service.activities.claim_carry import Blobs, files_at, quotes_found, wanted_files

pytestmark = [pytest.mark.asyncio, pytest.mark.requirement("R-KR-16")]

REPO_NAME = "ai-council"
CODE = "def g(x):\n    return x + 1\n"
NOTES = "# set up\nSTEP = 2\n"


def _git(tree: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(tree), *args], check=True, capture_output=True, text=True,
    ).stdout.strip()


@pytest.fixture
def repository(tmp_path: Path) -> tuple[Path, str, str]:
    """A repository with ``m.py`` and ``notes.sh`` at ``first``, and ``m.py`` changed at ``second``."""
    tree = tmp_path / REPO_NAME
    tree.mkdir()
    _git(tree, "init", "-q", "-b", "main")
    _git(tree, "config", "user.email", "t@example.com")
    _git(tree, "config", "user.name", "t")
    (tree / "m.py").write_text(CODE)
    (tree / "notes.sh").write_text(NOTES)
    _git(tree, "add", ".")
    _git(tree, "commit", "-q", "-m", "first")
    first = _git(tree, "rev-parse", "HEAD")
    (tree / "m.py").write_text("def g(x):\n    return x + 2\n")
    _git(tree, "commit", "-qam", "second")
    (tree / "m.py").write_text("working tree, not a commit\n")
    return tree, first, _git(tree, "rev-parse", "HEAD")


def _candidate(sha: str, *grounds: CarryGround, files: tuple[str, ...] = ()) -> CarryCandidate:
    return CarryCandidate(request_fqn="p::claim-review/1", sha=sha, grounds=list(grounds), files=list(files))


class TestFilesAreReadAtTheirCommit:
    async def test_two_files_and_one_that_is_not_there(self, repository: tuple[Path, str, str]) -> None:
        tree, first, _ = repository

        blobs = await files_at(tree, [(first, "m.py"), (first, "notes.sh"), (first, "gone.py")])

        assert blobs.texts == {(first, "m.py"): CODE, (first, "notes.sh"): NOTES}
        assert set(blobs.missing) == {(first, "gone.py")} and "not at" in blobs.missing[(first, "gone.py")]

    async def test_each_file_is_read_at_its_own_commit_and_not_from_the_working_tree(
        self, repository: tuple[Path, str, str],
    ) -> None:
        tree, first, second = repository

        blobs = await files_at(tree, [(first, "m.py"), (second, "m.py")])

        assert blobs.texts[(first, "m.py")] == CODE
        assert blobs.texts[(second, "m.py")] == "def g(x):\n    return x + 2\n"

    async def test_a_commit_the_clone_does_not_hold_reads_nothing(self, repository: tuple[Path, str, str]) -> None:
        tree, _, _ = repository
        absent = "0" * 40

        blobs = await files_at(tree, [(absent, "m.py")])

        assert (blobs.texts, list(blobs.missing)) == ({}, [(absent, "m.py")])

    async def test_a_file_over_the_limit_is_not_read_and_says_so(
        self, repository: tuple[Path, str, str], monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        tree, first, _ = repository
        monkeypatch.setattr(claim_carry, "CARRY_FILE_MAX_BYTES", 10)

        blobs = await files_at(tree, [(first, "m.py")])

        assert blobs.texts == {} and "larger than" in blobs.missing[(first, "m.py")]

    async def test_a_path_with_a_line_break_is_not_asked_and_shifts_nothing(
        self, repository: tuple[Path, str, str],
    ) -> None:
        """A ground's ref comes from the model's answer. A line break in it would be a second line of the
        batch — git would answer two objects for one asked, and every later file would be read as its
        neighbour's. Such a path is not asked; the others keep their own text."""
        tree, first, _ = repository

        blobs = await files_at(tree, [(first, "m.py\nnotes.sh"), (first, "notes.sh")])

        assert blobs.texts == {(first, "notes.sh"): NOTES}
        assert "line break" in blobs.missing[(first, "m.py\nnotes.sh")]

    async def test_many_files_are_one_command(
        self, repository: tuple[Path, str, str], monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        tree, first, second = repository
        spawned: list[tuple[str, ...]] = []
        real = claim_carry.spawn_git  # the one site every git process starts from

        async def counting(*args: str, **kwargs: object) -> object:
            spawned.append(args)
            return await real(*args, **kwargs)  # type: ignore[arg-type]

        monkeypatch.setattr(claim_carry, "spawn_git", counting)

        await files_at(tree, [(first, "m.py"), (first, "notes.sh"), (second, "m.py"), (second, "x")])

        assert len(spawned) == 1 and "cat-file" in spawned[0]


class TestTheQuotesOfAVerdict:
    async def _blobs(self, repository: tuple[Path, str, str], candidate: CarryCandidate) -> Blobs:
        tree, _, _ = repository
        return await files_at(tree, [(candidate.sha, path) for path in wanted_files(candidate, REPO_NAME)])

    async def test_a_code_quote_in_its_file_is_found(self, repository: tuple[Path, str, str]) -> None:
        _, first, _ = repository
        candidate = _candidate(first, CarryGround(source="code", ref="m.py:2", quote="return x + 1"))

        assert quotes_found(candidate, await self._blobs(repository, candidate), REPO_NAME) == (True, "")

    async def test_a_ref_from_the_project_root_is_read_in_the_repository(
        self, repository: tuple[Path, str, str],
    ) -> None:
        _, first, _ = repository
        candidate = _candidate(first, CarryGround(source="code", ref="ai-council/m.py", quote="def g(x):"))

        assert quotes_found(candidate, await self._blobs(repository, candidate), REPO_NAME)[0] is True

    async def test_a_code_quote_no_longer_there_names_the_source_the_file_and_the_words(
        self, repository: tuple[Path, str, str],
    ) -> None:
        _, _, second = repository
        candidate = _candidate(second, CarryGround(source="code", ref="m.py", quote="return x + 1"))

        found, why = quotes_found(candidate, await self._blobs(repository, candidate), REPO_NAME)

        assert found is False
        assert "code" in why and "m.py" in why and "return x + 1" in why

    async def test_a_diff_quote_with_its_markers_is_found_in_the_file_it_names(
        self, repository: tuple[Path, str, str],
    ) -> None:
        _, first, _ = repository
        candidate = _candidate(first, CarryGround(source="diff", ref="notes.sh", quote="+STEP = 2"))

        assert quotes_found(candidate, await self._blobs(repository, candidate), REPO_NAME) == (True, "")

    async def test_a_diff_quote_naming_no_file_is_looked_for_in_the_files_the_verdict_read(
        self, repository: tuple[Path, str, str],
    ) -> None:
        _, first, _ = repository
        candidate = _candidate(
            first, CarryGround(source="diff", ref="", quote="+    return x + 1"), files=("ai-council/m.py",),
        )

        assert quotes_found(candidate, await self._blobs(repository, candidate), REPO_NAME) == (True, "")

    async def test_a_diff_quote_with_no_file_anywhere_is_not_carried(self, repository: tuple[Path, str, str]) -> None:
        _, first, _ = repository
        candidate = _candidate(first, CarryGround(source="diff", ref="", quote="return x + 1"))

        found, why = quotes_found(candidate, await self._blobs(repository, candidate), REPO_NAME)

        assert found is False and "no file" in why

    async def test_a_candidate_with_no_quote_is_not_carried(self, repository: tuple[Path, str, str]) -> None:
        _, first, _ = repository
        candidate = _candidate(first)

        assert quotes_found(candidate, await self._blobs(repository, candidate), REPO_NAME)[0] is False

    async def test_every_quote_must_be_there(self, repository: tuple[Path, str, str]) -> None:
        _, first, _ = repository
        candidate = _candidate(
            first,
            CarryGround(source="code", ref="m.py", quote="def g(x):"),
            CarryGround(source="code", ref="notes.sh", quote="STEP = 3"),
        )

        found, why = quotes_found(candidate, await self._blobs(repository, candidate), REPO_NAME)

        assert found is False and "notes.sh" in why


#: The most one pass reads for one project: the candidates a pass lists at most
#: (`CARRY_CANDIDATES_PER_PASS`, 2 500) with two files each — 5 000 paths of one commit. A bound of the
#: product, not a measurement: no carry has run on a real installation yet (KR-12).
PATHS_AT_TEN_TIMES = CARRY_CANDIDATES_PER_PASS * 2


async def test_five_thousand_files_of_one_commit_are_one_command_and_quick(tmp_path: Path) -> None:
    tree = tmp_path / REPO_NAME
    tree.mkdir()
    _git(tree, "init", "-q", "-b", "main")
    _git(tree, "config", "user.email", "t@example.com")
    _git(tree, "config", "user.name", "t")
    for i in range(PATHS_AT_TEN_TIMES):
        (tree / f"f{i}.py").write_text(f"def f{i}():\n    return {i}\n")
    _git(tree, "add", ".")
    _git(tree, "commit", "-q", "-m", "many")
    sha = _git(tree, "rev-parse", "HEAD")

    started = time.monotonic()
    blobs = await files_at(tree, [(sha, f"f{i}.py") for i in range(PATHS_AT_TEN_TIMES)])
    elapsed = time.monotonic() - started

    assert len(blobs.texts) == PATHS_AT_TEN_TIMES and not blobs.missing
    assert elapsed <= 5.0, f"{PATHS_AT_TEN_TIMES} files took {elapsed:.1f} s"

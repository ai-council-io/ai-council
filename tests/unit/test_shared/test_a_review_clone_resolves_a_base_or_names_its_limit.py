"""Council fetches the review's own material, and says what it could not reach.

Review needs a repository it can run `git` in: `changed_files` and `diff_hunks`
already exist and are built for it, and both take a `repo_dir`. Until now nothing
produced one — `accept_material` takes a `resolvable_shas` set with no producer
anywhere in the tree, so its `BASE_NOT_RESOLVED` refusal could never fire from
real data.

**Why not the analysis clone.** Three measured reasons, none of them caution:
its root is Council-managed and production has already met "target directory
exists and is not a git repo"; a second clone operation once saw a partial
repository with no readable HEAD and `rmtree`'d a live clone with its `tmp_pack`;
and the analysis tree is not where an agent's `cwd` belongs. Review reads that
clone for a path list and materialises its own tree beside it.

**Why not `export_tree`.** It uses `git archive`, which produces content and no
`.git` — so the diff readers, which are git commands, cannot run in it. That is
the same fact behind D2's rooting: `detect_repo_dirs` requires `entry/".git"`,
which neither `git archive` nor `git ls-files` produces.

**Three states, and the middle one is the whole point.** A base that is genuinely
absent from the remote and a base that is merely deeper than we fetched are the
same empty answer to `cat-file`, and only the second is fixable by trying harder.
So deepening is bounded and the refusal NAMES the limit it stopped at, rather
than saying "not found" about a repository nobody dug into.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest
from ai_council_shared.review_material import ensure_material
from ai_council_shared.staging import REVIEW_MATERIAL_AREA, StagingArea

_GIT_ENV = {
    "GIT_AUTHOR_NAME": "T", "GIT_AUTHOR_EMAIL": "t@example.test",
    "GIT_COMMITTER_NAME": "T", "GIT_COMMITTER_EMAIL": "t@example.test",
    "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null",
}


def _git(cwd: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args], cwd=str(cwd), capture_output=True, text=True,
        check=False, env={**os.environ, **_GIT_ENV},
    )
    assert result.returncode == 0, f"git {args}: {result.stderr}"
    return result.stdout.strip()


def _area(tmp_path: Path) -> StagingArea:
    """The review area on a throwaway volume.

    The path is COMPOSED from this rather than passed in — which is the whole of
    "a review run does not touch the analysis clone": there is no parameter that
    could name `<clones>/<project_id>/<repo>`.
    """
    return StagingArea(tmp_path / "volume", REVIEW_MATERIAL_AREA)


def _root(tmp_path: Path) -> Path:
    return _area(tmp_path).path("p", "r")


def _origin(tmp_path: Path, commits: int = 3) -> tuple[Path, list[str]]:
    """A real remote with a known history. Real git, because the SHAPE of every
    answer here belongs to git and not to a fixture — the module's established
    practice (`list_branches`, `changed_files`) for exactly this reason."""
    origin = tmp_path / "origin"
    origin.mkdir()
    _git(origin, "init", "--initial-branch=main")
    shas: list[str] = []
    for i in range(commits):
        (origin / "f.txt").write_text(f"{i}\n")
        _git(origin, "add", "-A")
        _git(origin, "commit", "-m", f"c{i}")
        shas.append(_git(origin, "rev-parse", "HEAD"))
    return origin, shas


@pytest.mark.asyncio
class TestWhatItCanReach:
    async def test_a_fresh_root_becomes_a_repository_and_resolves_the_tip(
        self, tmp_path: Path,
    ) -> None:
        origin, shas = _origin(tmp_path)

        outcome = await ensure_material(
            _area(tmp_path), "p", "r", remote=str(origin), wanted=[shas[-1]],
        )

        assert outcome.unreadable_reason == "", outcome.unreadable_reason
        assert outcome.resolvable == frozenset({shas[-1]})
        assert (_root(tmp_path) / ".git").exists(), (
            "the diff readers are git commands and need a real repository, which "
            "is exactly what `export_tree` cannot give them"
        )

    async def test_a_second_call_reuses_the_root(self, tmp_path: Path) -> None:
        """Idempotent by construction: the run is retried, and re-cloning would
        make every retry pay for the whole history again."""
        origin, shas = _origin(tmp_path)
        area = _area(tmp_path)

        first = await ensure_material(
            area, "p", "r", remote=str(origin), wanted=[shas[-1]])
        marker = _root(tmp_path) / ".git" / "council-marker"
        marker.write_text("x")
        second = await ensure_material(
            area, "p", "r", remote=str(origin), wanted=[shas[-1]])

        assert first.resolvable == second.resolvable
        assert marker.exists(), "the root was re-created, so every retry re-clones"


def _protocol_v0(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every git this process starts speaks protocol v0.

    A v0 upload-pack serves only what it ADVERTISED — asking for any other commit by id ends in
    "not our ref" — which is what a forge that will not serve a commit by id looks like. Set
    through `GIT_CONFIG_*` so the git that `ensure_material` spawns inherits it.
    """
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "protocol.version")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "0")


@pytest.mark.asyncio
class TestWhatItCannotReachYet:
    async def test_a_base_below_the_initial_depth_is_asked_for_by_id(
        self, tmp_path: Path,
    ) -> None:
        """A shallow fetch resolves the tip and not its grandparent; the grandparent is then
        asked for by id (ADR-181), which reaches it without digging through every head."""
        origin, shas = _origin(tmp_path, commits=4)

        outcome = await ensure_material(
            _area(tmp_path), "p", "r", remote=str(origin),
            wanted=[shas[0]], initial_depth=1, deepen_limit=64,
        )

        assert outcome.unreadable_reason == ""
        assert shas[0] in outcome.resolvable
        assert outcome.deepened is False, (
            "the oldest commit was reached by deepening the heads — the by-id fetch did not "
            "happen, so the head of a fork's pull request would never be reached either"
        )

    async def test_a_remote_that_will_not_serve_by_id_is_dug_into_as_before(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The discriminating input, and the reason deepening still exists.

        Against a remote that serves only what it advertised, the by-id fetch is refused.
        Both a commit below the depth and one that is not in the remote at all then answer
        `cat-file` identically — so a version that never deepened would report the oldest base
        unreachable and be indistinguishable from one facing a genuinely wrong sha.
        """
        origin, shas = _origin(tmp_path, commits=4)
        _protocol_v0(monkeypatch)

        outcome = await ensure_material(
            _area(tmp_path), "p", "r", remote=str(origin),
            wanted=[shas[0]], initial_depth=1, deepen_limit=64,
        )

        assert outcome.unreadable_reason == ""
        assert shas[0] in outcome.resolvable
        assert outcome.deepened is True, (
            "the oldest commit was resolved without deepening — either the fixture no longer "
            "starts shallow or the remote served it by id after all, so this row proves nothing"
        )

    async def test_the_refusal_names_the_sha_and_the_limit(
        self, tmp_path: Path,
    ) -> None:
        """`BASE_NOT_RESOLVED` is only actionable if it says how hard we tried.

        "not found" sends the reader to check the sha; "not found within N
        commits" sends them to raise N or to check the sha, which are different
        actions and the reader cannot pick without the number.
        """
        origin, shas = _origin(tmp_path, commits=4)
        absent = "0" * 40

        outcome = await ensure_material(
            _area(tmp_path), "p", "r", remote=str(origin),
            wanted=[shas[-1], absent], initial_depth=1, deepen_limit=2,
        )

        assert shas[-1] in outcome.resolvable, (
            "the reachable half must still resolve — a refusal about one sha "
            "that discards the others makes the whole run unusable"
        )
        assert absent not in outcome.resolvable
        assert absent in outcome.unresolved_reason
        assert "2" in outcome.unresolved_reason, (
            "the limit is not named, so the reader cannot tell 'wrong sha' from "
            "'dig deeper'"
        )
        assert outcome.unreadable_reason == "", (
            "an unreachable sha is git ANSWERING, not git failing"
        )


@pytest.mark.asyncio
class TestWhenItCannotAsk:
    async def test_an_unusable_remote_is_a_reason_not_an_empty_set(
        self, tmp_path: Path,
    ) -> None:
        """The third state, and the one an empty set silently swallows.

        "resolved nothing because the remote refused" and "resolved nothing
        because the shas are absent" end at the same empty frozenset, and only
        the first means the run learned nothing at all. `BranchReport` in this
        same package already draws that line the same way: an EMPTY reason means
        git answered.
        """
        outcome = await ensure_material(
            _area(tmp_path), "p", "r", remote=str(tmp_path / "nowhere"),
            wanted=["0" * 40],
        )

        assert outcome.resolvable == frozenset()
        assert outcome.unreadable_reason != "", (
            "a failed fetch reported as an ordinary empty answer — the caller "
            "will read it as 'that base does not exist'"
        )

    async def test_nothing_wanted_is_answered_without_touching_the_network(
        self, tmp_path: Path,
    ) -> None:
        """A control for every row above: an empty `wanted` must not produce a
        clone, or the refusals could be passing because the code always works
        and never because it asked the right question."""
        outcome = await ensure_material(
            _area(tmp_path), "p", "r", remote="file:///nowhere", wanted=[],
        )

        assert outcome.resolvable == frozenset()
        assert outcome.unreadable_reason == ""
        assert not _root(tmp_path).exists()


# --- "a review run does not touch the analysis clone" -------------------------


@pytest.mark.asyncio
class TestItCannotReachTheAnalysisClone:
    """The acceptance criterion, held by CONSTRUCTION rather than by a rule.

    A project's analysis clone is `<volume>/<project_id>/<repo>` and the review
    area is `<volume>/review-material` — SIBLINGS on one volume. So "compose the
    path instead of accepting one" is necessary and, on its own, not sufficient:
    `joinpath` uses segments as given, and `..` walks straight out of the area
    into a live clone that `git init` would then take over.

    That is the incident behind the separate root, not a hypothetical: a second
    clone operation once met a partial repository with no readable HEAD and
    rmtree'd a live one together with its `tmp_pack`.
    """

    async def test_a_segment_that_climbs_out_is_refused(self, tmp_path: Path) -> None:
        origin, shas = _origin(tmp_path)
        area = _area(tmp_path)

        outcome = await ensure_material(
            area, "..", "victim", remote=str(origin), wanted=[shas[-1]],
        )

        assert outcome.resolvable == frozenset()
        assert outcome.unreadable_reason != "", (
            "a path climbing out of the review area was accepted — the volume "
            "it climbs into holds every project's analysis clone"
        )
        assert not (area.volume / "victim").exists(), (
            "the escape was reported AND performed"
        )

    async def test_an_analysis_clone_beside_the_area_is_untouched(
        self, tmp_path: Path,
    ) -> None:
        """The behavioural control. Without it, "unconstructible" is proved on
        paper only — and the paper is the thing under test.

        **What this row discriminates, measured rather than claimed.** It stays
        GREEN under both mutations the siblings above catch — removing the
        containment check writes to `<volume>/victim`, and re-admitting a
        directory parameter changes nothing a caller here passes. That is not a
        gap: no edit to this module can make it name a project root, because it
        never names one. It is a floor against a future version that walks the
        volume, and it says so here rather than being read as a discriminator.
        """
        origin, shas = _origin(tmp_path)
        area = _area(tmp_path)

        # An analysis clone in its real place: a sibling of the area, under the
        # same volume, addressed by project id.
        analysis = area.volume / "11111111-2222-3333-4444-555555555555" / "repo"
        analysis.mkdir(parents=True)
        _git(analysis, "init", "--initial-branch=main")
        (analysis / "kept.txt").write_text("do not touch\n")
        _git(analysis, "add", "-A")
        _git(analysis, "commit", "-m", "base")
        before = sorted(
            (str(f.relative_to(analysis)), f.stat().st_mtime_ns)
            for f in analysis.rglob("*") if f.is_file()
        )
        assert before, "the fixture built no analysis clone, so it proves nothing"

        await ensure_material(
            area, "p", "r", remote=str(origin), wanted=[shas[-1]],
        )

        after = sorted(
            (str(f.relative_to(analysis)), f.stat().st_mtime_ns)
            for f in analysis.rglob("*") if f.is_file()
        )
        assert after == before, "the review materialisation moved the analysis clone"


def test_the_function_offers_no_way_to_name_a_directory() -> None:
    """Derived from the SIGNATURE, so the guarantee cannot be argued away later.

    The hazard is concrete: a caller passing `repo_tree(clones_dir, project_id,
    repo_name)` would make review `git init` + `fetch` + deepen inside a live
    analysis clone. Removing the parameter removes the case; a rule saying "do
    not pass that" lives only as long as the next author's attention.
    """
    import inspect

    params = inspect.signature(ensure_material).parameters
    assert len(params) >= 4, (
        "the signature read as nearly empty — this check is not reading the "
        "function, and its agreement means nothing"
    )
    # `from __future__ import annotations` makes every annotation a STRING, so
    # comparing against the class silently never matches and the check passes
    # over anything. Compared as text, with the floor above as the control.
    assert str(next(iter(params.values())).annotation) == "StagingArea", (
        "the first parameter is not the area, so the path is not composed here"
    )
    directories = [
        name for name, p in params.items()
        if "Path" in str(p.annotation)
    ]
    assert not directories, (
        f"{directories} can name a directory, and the analysis clone is a "
        f"directory — compose the path from the area instead"
    )

"""The I5 material collector measures against HEAD explicitly, and its two halves agree.

The collector is the hook program's service subcommand `council-hooks local-review-material`
(since HK-3.3, batch D2; before that `local-review-material.sh`, whose output it reproduces byte
for byte). It is not a hook: the agent runs it, as the schema of `review_local_changes` tells it.

Design decision 3a of the review mechanics (knowledge base,
`knowledge/decision/ecb8e19d4d2647658500325e170492aa`) puts this rule on the COLLECTOR rather than
on Council's handler, and says so in as many words: for sources I2 and I5 the base is always
`HEAD`, never a bare `git diff`. Nothing downstream can enforce it — Council never saw the
developer's tree, so a delta measured against the wrong base arrives perfectly well-formed.

**Why a bare `git diff` is the defect and not a style preference.** `git diff` shows only
what is UNSTAGED. A developer who has staged half their work — which is what `git add -p`
before a commit produces, i.e. exactly the pre-commit moment this source exists for — would
get a review of the unstaged half, reported as a review of their changes. The staged half
is invisible, and there is no later stage that can notice: the patch is valid, its numstat
agrees with it, and `accept_material` accepts it.

So these tests are driven against a REAL git repository with BOTH staged and unstaged
changes present. That is the input on which the broken version answers wrongly; on a tree
with only unstaged edits, `git diff` and `git diff HEAD` are byte-identical and every
version passes.
"""

from __future__ import annotations

import functools
import os
import re
import subprocess
import tempfile
from pathlib import Path

import pytest

from tests.council_hooks_program import CRATE, program
from tests.hook_invocation_gate import hook_isolation_env

_SOURCE = CRATE / "src" / "review_material.rs"


@functools.cache
def _home() -> str:
    """A HOME of the run's own: the program reads its places, and the hooks' root follows HOME."""
    return tempfile.mkdtemp(prefix="review-material-home-")


def _run(cwd: Path, **env: str) -> subprocess.CompletedProcess[str]:
    """The real collector, in ``cwd``, the way an agent runs it."""
    return subprocess.run(  # noqa: S603 — the program built from this tree
        [str(program()), "local-review-material"],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, **hook_isolation_env(), "HOME": _home(), **env},
    )


def _git(repo: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", *args], cwd=repo, capture_output=True, text=True, check=True,
    )
    return done.stdout


def _init(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "t")


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """One committed file, then a STAGED and an UNSTAGED change.

    The staged change is the discriminating half: a bare `git diff` cannot see it.
    """
    r = tmp_path / "work"
    _init(r)
    (r / "indexed_only.py").write_text("original\n")
    (r / "worktree_only.py").write_text("original\n")
    _git(r, "add", ".")
    _git(r, "commit", "-qm", "base")

    (r / "indexed_only.py").write_text("original\nstaged change\n")
    _git(r, "add", "indexed_only.py")
    (r / "worktree_only.py").write_text("original\nunstaged change\n")
    return r


def _collect(repo: Path) -> tuple[str, str]:
    """Run the real collector and split its two sections."""
    done = _run(repo)
    assert done.returncode == 0, f"collector failed: {done.stderr}"
    payload = done.stdout
    lines = payload.split("\n")
    # Split on the LAST line that IS the separator, never on the first place the text
    # occurs. Measured 2026-09-02 on this repository: the separator appeared six times in
    # one payload and only once as a line of its own — the other five were diff-body lines
    # carrying it as content (the collector's own source mentions it, and so does this
    # file). A substring split truncated the patch at the first of those and silently lost
    # 142 files. Inside a unified diff every body line is prefixed by ' ', '+' or '-', so a
    # BARE separator line is unambiguous; the substring is not.
    marker = [n for n, line in enumerate(lines) if line == "===NUMSTAT==="]
    assert marker, f"no numstat section: {payload[:200]!r}"
    cut = marker[-1]
    return "\n".join(lines[:cut]), "\n".join(lines[cut + 1 :])


class TestTheBaseIsHeadNotTheIndex:
    def test_staged_work_is_in_the_material(self, repo: Path) -> None:
        """The discriminating assertion.

        A collector using a bare `git diff` passes every other test in this file and fails
        this one, because staged work is exactly what a bare diff omits.
        """
        patch, numstat = _collect(repo)
        assert "indexed_only.py" in patch, (
            "staged work is missing from the patch — the collector measured against the "
            "index rather than HEAD, so a developer who ran `git add -p` would be "
            "reviewed on half their change with nothing saying so"
        )
        assert "indexed_only.py" in numstat

    def test_unstaged_work_is_also_in_the_material(self, repo: Path) -> None:
        """The control for the assertion above.

        Without it, a collector emitting only the index would pass the staged test while
        losing the other half — the same failure pointing the other way.
        """
        patch, numstat = _collect(repo)
        assert "worktree_only.py" in patch
        assert "worktree_only.py" in numstat

    def test_the_collector_names_head_explicitly(self) -> None:
        """Read from the source, because the behavioural tests cannot see intent.

        `git diff HEAD` and `git diff` agree on a tree with nothing staged, so the
        collector could be silently changed to the bare form and every behavioural test
        above would keep passing on a tree that happens to have no staged work. Design
        decision 3a puts this property on the collector, so it is pinned where it can be read.
        Each git call's arguments stand on one line of the module, which is what this reads.
        """
        source = _SOURCE.read_text(encoding="utf-8")
        diff_lines = [
            line.strip()
            for line in source.splitlines()
            if re.search(r'"diff"', line) and not line.strip().startswith("//")
        ]
        assert diff_lines, "no `git diff` invocation found — the collector cannot work"

        # A `--no-index` diff compares two PATHS and never consults the repository, so it
        # has no base to name; that is how an untracked file is rendered as an addition.
        # Narrowed by that flag rather than by a list of lines, so a future diff that reads
        # the repository cannot escape the rule by being new.
        against_repo = [line for line in diff_lines if '"--no-index"' not in line]
        no_index = [line for line in diff_lines if '"--no-index"' in line]

        assert against_repo, (
            "every `git diff` in the collector is now --no-index, so the tracked delta is "
            "gone — the exclusion below would then make this test vacuous"
        )
        for line in against_repo:
            assert '"HEAD"' in line, (
                f"`git diff` without an explicit HEAD: {line!r}. Design decision 3a requires the "
                f"base to be named for I5 because nothing downstream can check it."
            )

        # And the exemption is not a loophole: a `--no-index` call must be the /dev/null
        # rendering of a new file. Without this, adding `--no-index` to any diff would buy
        # silence from the rule above.
        for line in no_index:
            assert '"/dev/null"' in line, (
                f"`--no-index` without /dev/null: {line!r}. The only reason this collector "
                f"may skip naming a base is that it is rendering a new file as an "
                f"addition; any other --no-index diff is escaping the HEAD rule."
            )


class TestTheTwoHalvesAgree:
    """The pair `accept_material` checks.

    If the collector's halves can disagree on healthy material, the integrity check
    downstream fires on good input and MATERIAL_TRUNCATED stops meaning anything.
    """

    def test_every_numstat_path_appears_in_the_patch(self, repo: Path) -> None:
        patch, numstat = _collect(repo)
        declared = [
            line.split("\t")[-1]
            for line in numstat.splitlines()
            if line.strip() and "\t" in line
        ]
        assert declared, "numstat is empty on a tree with two changed files"
        for path in declared:
            assert path in patch, (
                f"{path} is declared by the numstat and absent from the patch; "
                f"accept_material would refuse this as MATERIAL_TRUNCATED"
            )

    def test_a_clean_tree_yields_empty_material_rather_than_failing(
        self, tmp_path: Path,
    ) -> None:
        """An empty delta is a FACT, not an error.

        Nothing to review is a legitimate state and must not enter the refusal taxonomy —
        refusals are for what Council could not verify, never for what the developer
        simply has not changed.
        """
        r = tmp_path / "clean"
        _init(r)
        (r / "a.py").write_text("x\n")
        _git(r, "add", ".")
        _git(r, "commit", "-qm", "base")

        patch, numstat = _collect(r)
        assert patch.strip() == ""
        assert numstat.strip() == ""


class TestItRefusesToGuessOutsideARepository:
    def test_a_non_repository_exits_non_zero_rather_than_emitting_empty_material(
        self, tmp_path: Path,
    ) -> None:
        """Empty material from a non-repository would read as "nothing changed".

        That is the same collapse the refusal taxonomy exists to prevent, one stage
        earlier: the honest answer is that no delta could be measured at all.
        """
        outside = tmp_path / "not-a-repo"
        outside.mkdir()
        done = _run(outside)
        assert done.returncode != 0
        assert "===NUMSTAT===" not in done.stdout
        assert "git will not read this tree" in done.stderr, (
            f"the refusal must say why — in git's own words — or any failure passes: {done.stderr!r}"
        )


class TestUntrackedWorkIsCarried:
    """A file the developer has just written is part of the change under review.

    `git diff HEAD` cannot see an untracked file, so before this was fixed the collector
    dropped every new file silently — the patch stayed well-formed, its numstat agreed with
    it, and `accept_material` accepted a delta with the new code missing. Measured on the
    ai_council tree 2026-09-02, with a control: the tracked modified file arrived and 159 of
    159 untracked files did not.
    """

    def _halves(self, repo: Path) -> tuple[set[str], set[str]]:
        """(declared by numstat, carried by patch) through the REAL parsers.

        The parsers `accept_material` uses, not a substring search: a path can appear in the
        patch text as part of another line, so `path in patch` passes on material the real
        integrity check would refuse.
        """
        from mcp_server.tools.local_review import _numstat_census, _patch_files

        patch, numstat = _collect(repo)
        return set(_numstat_census(numstat).named), _patch_files(patch)

    def test_untracked_files_reach_both_halves(self, repo: Path) -> None:
        """The assertion that fails on the version this fixed.

        **TWO files, and the count is load-bearing.** The list is enumerated NUL-separated,
        and a command substitution silently drops NUL bytes — bash warns and glues every
        path into one. With a single untracked file that bug is invisible: there is nothing
        to glue, the one path survives, and the test passes on a collector that would lose
        every file on a real tree. Measured while writing this: the mutation survived a
        one-file version of this test and dies on this one.
        """
        (repo / "brand_new.py").write_text("def added() -> int:\n    return 1\n")
        (repo / "also_new.py").write_text("def second() -> int:\n    return 2\n")

        declared, carried = self._halves(repo)

        for path in ("brand_new.py", "also_new.py"):
            assert path in declared, (
                f"{path} is absent from the numstat, so the review is measured over a "
                "delta that does not include the code most worth reviewing"
            )
            assert path in carried, (
                f"the numstat declares {path} and the patch does not carry it — "
                "accept_material would refuse this as MATERIAL_TRUNCATED"
            )

    def test_the_tracked_half_still_arrives(self, repo: Path) -> None:
        """The control. Without it, a collector that emitted ONLY untracked files passes."""
        (repo / "brand_new.py").write_text("x = 1\n")

        declared, carried = self._halves(repo)

        assert {"indexed_only.py", "worktree_only.py"} <= declared & carried, (
            "the staged and unstaged tracked changes must still arrive — the untracked "
            "half is an addition to the material, not a replacement for it"
        )

    def test_an_empty_new_file_is_carried_consistently(self, repo: Path) -> None:
        """An empty file has no content, and git shows it with no `+++` header at all.

        It is still part of the change — a new `__init__.py` is the ordinary case — so it
        must be declared and carried, not dropped and not half-present. Read from the `+++`
        side alone it is declared and not carried, which turns an intact delta into a
        MATERIAL_TRUNCATED refusal.
        """
        (repo / "__init__.py").write_text("")

        declared, carried = self._halves(repo)

        assert "__init__.py" in declared
        assert "__init__.py" in carried, (
            "an empty new file is declared by the numstat and invisible to the patch "
            "parser, so healthy material reads as truncated"
        )

    def test_an_ignored_file_is_not_carried(self, repo: Path) -> None:
        """`--exclude-standard` is respected: a review is not shown build output.

        This is the control on the other side. Without it a collector that enumerated
        everything under the tree would pass every assertion above.
        """
        (repo / ".gitignore").write_text("secrets.env\n")
        (repo / "secrets.env").write_text("TOKEN=nope\n")

        declared, carried = self._halves(repo)

        assert "secrets.env" not in declared
        assert "secrets.env" not in carried
        assert ".gitignore" in declared, (
            "the .gitignore itself is an ordinary untracked file and must still arrive — "
            "without this the assertions above would also pass on a collector that "
            "dropped every untracked file"
        )

    def test_a_run_from_a_subdirectory_carries_the_whole_tree(self, repo: Path) -> None:
        """`ls-files --others` covers only the directory it runs in, `git diff` the whole tree.

        Run from a subdirectory without going to the root first, the untracked half would
        shrink to wherever the agent's shell happens to sit, while both halves still agree.
        """
        (repo / "sub").mkdir()
        (repo / "sub" / "deep.py").write_text("d = 1\n")
        (repo / "top_new.py").write_text("t = 1\n")
        from mcp_server.tools.local_review import _numstat_census, _patch_files

        done = _run(repo / "sub")
        assert done.returncode == 0, done.stderr
        lines = done.stdout.split("\n")
        cut = max(n for n, line in enumerate(lines) if line == "===NUMSTAT===")
        declared = set(_numstat_census("\n".join(lines[cut + 1 :])).named)
        carried = _patch_files("\n".join(lines[:cut]))

        assert {"top_new.py", "sub/deep.py"} <= declared & carried, (
            f"run from a subdirectory, the material lost the rest of the tree: {sorted(declared)}"
        )

    def test_enumeration_does_not_touch_the_index(self, repo: Path) -> None:
        """Read-only, and asserted rather than trusted.

        The obvious way to make untracked files visible to `git diff HEAD` is `git add -N`,
        which writes to the developer's index. A review must not stage anything on the tree
        it is reviewing, and nothing in the output would reveal that it had.
        """
        (repo / "brand_new.py").write_text("x = 1\n")
        before = _git(repo, "status", "--porcelain")

        _collect(repo)

        assert _git(repo, "status", "--porcelain") == before, (
            "the collector changed the working tree's status — enumeration must be "
            "read-only, and `git add -N` is the shortcut this guards against"
        )


class TestTheSeparatorIsALineNotASubstring:
    """The section boundary must survive material that TALKS about the boundary.

    Not hypothetical: measured 2026-09-02 on the ai_council tree, where the payload carried
    the separator six times and only once as a line of its own — the collector's own source
    mentions it, and so does this file. Splitting on the first occurrence truncated the
    patch there and lost 142 files, while every half still parsed and the two sections still
    looked plausible.

    Inside a unified diff every body line carries a ' ', '+' or '-' prefix, so a BARE
    separator line cannot come from content. That is the property the split relies on, and
    this is where it is checked.
    """

    def test_a_file_containing_the_separator_does_not_split_the_material(
        self, repo: Path,
    ) -> None:
        from mcp_server.tools.local_review import _numstat_census, _patch_files

        # The name puts it FIRST among the untracked entries, and a second file follows it.
        # Both matter: a substring split cuts the payload at the separator INSIDE this
        # file's diff, and everything after that point is lost. If this file were last, its
        # own header would already have been emitted and the trailing garbage would parse
        # as nothing — the split would be broken and every assertion would still pass.
        # Measured: the mutation survives the last-position version of this test.
        (repo / "aaa_mentions_it.md").write_text("before\n===NUMSTAT===\nafter\n")
        (repo / "zzz_after_it.py").write_text("def later() -> int:\n    return 3\n")

        patch, numstat = _collect(repo)
        declared, carried = set(_numstat_census(numstat).named), _patch_files(patch)

        assert "aaa_mentions_it.md" in declared & carried, (
            "a file whose CONTENT contains the separator broke the section split; "
            "the review would be measured over a truncated patch"
        )
        assert "zzz_after_it.py" in declared & carried, (
            "the file AFTER the one carrying the separator was lost, which is exactly "
            "what a substring split does — it cuts the patch at the first mention"
        )
        assert {"indexed_only.py", "worktree_only.py"} <= declared & carried, (
            "the tracked half was lost — this is the control that shows the split moved "
            "rather than that the new file simply failed to arrive"
        )


class TestTheUntrackedExpansionIsBounded:
    """A working tree is not a change set, and the bound must be visible.

    Measured 2026-07-29 on the sibling path: a worker's package store inside a worktree made
    `ls-files --others` return 24 055 paths / 386 MB and killed the request.
    `--exclude-standard` did not help — that store was not ignored.

    This collector REFUSES where the sibling truncates and reports `untracked_omitted`. The
    sibling feeds a UI that must render something; this feeds a review, and a review shown
    part of a change it believes is whole is the failure this whole file guards against.
    """

    def _run(self, repo: Path, **env: str) -> subprocess.CompletedProcess[str]:
        return _run(repo, **env)

    def test_an_ordinary_tree_is_not_refused(self, repo: Path) -> None:
        """The control, and it is not optional.

        A cap of zero would satisfy both refusal tests below while making the collector
        useless. This is what says the caps admit real work.
        """
        (repo / "brand_new.py").write_text("x = 1\n")

        done = self._run(repo)

        assert done.returncode == 0, f"the default caps refused an ordinary tree: {done.stderr}"
        assert "brand_new.py" in done.stdout

    def test_too_many_untracked_files_refuse_and_name_the_count(self, repo: Path) -> None:
        for n in range(6):
            (repo / f"f{n}.py").write_text("x = 1\n")

        done = self._run(repo, AI_COUNCIL_REVIEW_MAX_UNTRACKED_FILES="3")

        assert done.returncode == 1
        assert "6 untracked files" in done.stderr, (
            f"the refusal must name what it counted, or the developer cannot act on it: "
            f"{done.stderr!r}"
        )
        assert "3" in done.stderr, "the refusal must name the cap it applied"
        assert not done.stdout, (
            "a refusal that also emits material lets a caller use the truncated half"
        )

    def test_too_many_untracked_bytes_refuse(self, repo: Path) -> None:
        (repo / "big.txt").write_text("x" * 4096)

        done = self._run(repo, AI_COUNCIL_REVIEW_MAX_UNTRACKED_BYTES="1024")

        assert done.returncode == 1
        assert "bytes" in done.stderr
        assert not done.stdout

    def test_the_size_is_taken_before_the_file_is_read(self, repo: Path) -> None:
        """A file too big to carry must not be read in order to discover that.

        Asserted through behaviour rather than through strace: an UNREADABLE file still
        gets its size from `stat`, so the byte cap fires on it. A collector that learned
        sizes by reading would fail differently — it could not weigh a file it cannot open.
        """
        blocked = repo / "unreadable.bin"
        blocked.write_text("y" * 4096)
        blocked.chmod(0o000)
        try:
            done = self._run(repo, AI_COUNCIL_REVIEW_MAX_UNTRACKED_BYTES="1024")
        finally:
            blocked.chmod(0o644)

        assert done.returncode == 1, (
            "the byte cap did not fire on a file whose size is knowable but whose contents "
            "are not — the size is being learned by reading"
        )
        assert "untracked files total" in done.stderr, (
            f"a refusal other than the byte cap's: {done.stderr!r}"
        )


class TestAFileGitCannotReadIsNotDropped:
    """An untracked file git cannot read is a refusal, never a silent gap.

    Measured 2026-11-25: for an unreadable file `git diff --no-index /dev/null <file>` prints
    nothing and exits 128. The bash collector read that as "an empty file" and dropped the
    path from both halves, so the material stayed self-consistent and `accept_material`
    accepted a delta without the file — the loss this collector exists to prevent.
    """

    def test_an_unreadable_untracked_file_refuses_and_names_it(self, repo: Path) -> None:
        blocked = repo / "secret_draft.py"
        blocked.write_text("x = 1\n")
        blocked.chmod(0o000)
        try:
            done = _run(repo)
        finally:
            blocked.chmod(0o644)

        assert done.returncode == 1, (
            f"an untracked file git could not read was dropped from the material: {done.stdout!r}"
        )
        assert "secret_draft.py" in done.stderr, done.stderr
        assert not done.stdout, "a refusal that also emits material lets a caller use it"

    def test_a_readable_tree_is_the_control(self, repo: Path) -> None:
        (repo / "secret_draft.py").write_text("x = 1\n")

        done = _run(repo)

        assert done.returncode == 0, done.stderr
        assert "secret_draft.py" in done.stdout


class TestACapThatIsNotANumberRefuses:
    """A cap the collector cannot read is named, not guessed.

    bash read a non-number as an arithmetic variable, that is as 0, and refused every tree
    with a sentence about "0 this review carries" that pointed nowhere.
    """

    def test_a_non_numeric_cap_names_the_variable(self, repo: Path) -> None:
        done = _run(repo, AI_COUNCIL_REVIEW_MAX_UNTRACKED_FILES="lots")

        assert done.returncode == 1
        assert "AI_COUNCIL_REVIEW_MAX_UNTRACKED_FILES" in done.stderr, done.stderr
        assert not done.stdout

    def test_an_empty_cap_takes_the_default(self, repo: Path) -> None:
        """bash's `:=` treats an empty value as unset; the control for the refusal above."""
        (repo / "brand_new.py").write_text("x = 1\n")

        done = _run(repo, AI_COUNCIL_REVIEW_MAX_UNTRACKED_FILES="")

        assert done.returncode == 0, done.stderr
        assert "brand_new.py" in done.stdout


class TestTheBudgetIsReportedBeforeItIsSpent:
    """A refusal is binary in time; a budget notice turns the cliff into a slope.

    The cap works, and works, and one day does not — and the person meeting it for the first
    time reads "over the 4194304 this review carries" as a breakage rather than as "the file
    you keep appending to got big". Measured 2026-09-02 on this repository: the single
    largest untracked file is the progress tracker itself, it is half the byte budget, and
    two readings minutes apart differed by ~2.6 KB because closing an item appends to it.
    The dominant contributor grows as a side effect of the work being reviewed.
    """

    def _run(self, repo: Path, **env: str) -> subprocess.CompletedProcess[str]:
        return _run(repo, **env)

    def test_an_ordinary_tree_says_nothing(self, repo: Path) -> None:
        """The control. A line printed on every run is noise consumers learn to discard."""
        (repo / "brand_new.py").write_text("x = 1\n")

        done = self._run(repo)

        assert done.returncode == 0
        assert done.stderr == "", (
            f"the collector chattered on an ordinary tree: {done.stderr!r} — a warning that "
            "fires always is a warning nobody reads on the day it matters"
        )

    def test_near_the_cap_it_warns_and_still_delivers(self, repo: Path) -> None:
        """The property that matters: warning is not refusing.

        A version that refused here would pass a test asserting only that stderr is
        non-empty, so the material is asserted too.
        """
        for n in range(4):
            (repo / f"f{n}.py").write_text("x = 1\n")

        done = self._run(repo, AI_COUNCIL_REVIEW_MAX_UNTRACKED_FILES="5")

        assert done.returncode == 0, f"warning became a refusal: {done.stderr}"
        assert "4/5 files" in done.stderr, (
            f"the notice must name the share, or it cannot be acted on: {done.stderr!r}"
        )
        assert "f0.py" in done.stdout, (
            "the material was withheld — this is a notice about approaching the cap, "
            "not a refusal at it"
        )


class TestARenameSurvivesTheWholeCollectorPath:
    """A `git mv` in the tree refused the ENTIRE review, and no test made one.

    Measured 2026-09-08, with a control (same corpus, renames excluded → ACCEPTED):
    git's line-oriented numstat compresses a rename into ONE display field —
    `old => new`, or `pkg/sub/{alpha.py => omega.py}` when the paths share a
    prefix — while the patch carries the two ends separately. Compared as plain
    strings the halves disagreed, and `accept_material` told the developer their
    diff "arrived incomplete".

    This class exists because the class above it — the one that checks the two
    halves agree — passed throughout: its corpus never renamed anything. A gate
    over a corpus that cannot express the defect is not a gate.
    """

    def test_a_renamed_file_does_not_refuse_the_review(self, repo: Path) -> None:
        from mcp_server.tools.local_review import accept_material

        (repo / "pkg").mkdir()
        (repo / "pkg" / "alpha.py").write_text("value = 1\n")
        (repo / "beta.py").write_text("value = 2\n")
        _git(repo, "add", "pkg/alpha.py", "beta.py")
        # Only these two paths, or the commit would swallow the fixture's staged
        # and unstaged edits and the control below would have nothing to prove.
        _git(repo, "commit", "-q", "-m", "renameable", "--", "pkg/alpha.py", "beta.py")
        _git(repo, "mv", "pkg/alpha.py", "pkg/omega.py")
        _git(repo, "mv", "beta.py", "gamma.py")

        patch, numstat = _collect(repo)
        assert " => " in numstat, (
            "the corpus no longer carries a rename, so this test would pass "
            "against the reader that could not read one"
        )

        accepted = accept_material(
            patch=patch, numstat=numstat, base_sha="HEAD",
            resolvable_shas=frozenset({"HEAD"}), granted=True,
        )

        moved = {f.path: f.previous_path for f in accepted.files if f.previous_path}
        assert moved == {"pkg/omega.py": "pkg/alpha.py", "gamma.py": "beta.py"}
        assert {"indexed_only.py", "worktree_only.py"} <= {
            f.path for f in accepted.files
        }, "the ordinary edits are the control: they must survive the rename"

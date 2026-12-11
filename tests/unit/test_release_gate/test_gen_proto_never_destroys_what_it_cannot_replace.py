"""``gen-proto.sh`` does not delete the stubs until it has better ones (AF-154/171/244).

The script used to run ``rm -rf "$OUT_DIR/ai_council"`` and only then ``buf generate``.
Two costs, both paid:

* for the whole of the generation the package was ABSENT, so anything importing it in
  that window died with ``ModuleNotFoundError`` — three aborted test runs in one session
  (AF-154/AF-171);
* on 2026-08-20 a run left the directory deleted, printed "Proto stubs generated" and
  returned **0**. A silent failure with a success exit code is the worst of the shapes,
  and it also cost a neighbouring session its unsaved work (AF-244).

## What these tests drive

The real script, with only the outside world scripted: a fake ``buf`` on ``PATH`` and a
proto tree built in a temp directory. Nothing is stubbed inside the script, because the
property under test IS its control flow — what it deletes, and when.

## Why the assertions are about the LIVE TREE and not the exit code

An exit code says the script noticed. It does not say the stubs survived, and surviving
is the whole point: a run that fails loudly and leaves the tree destroyed is no better
for the next reader than one that fails quietly. Every case below asserts on the files.
"""

from __future__ import annotations

import fcntl
import os
import queue
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
SCRIPT = REPO / "scripts" / "gen-proto.sh"


def _post_gen_helpers() -> list[str]:
    """Every `scripts/_*.py` the real script invokes, read off the script itself.

    The REAL files are copied rather than stubbed: each is a pure pass over a directory,
    so on this fixture's tree they find nothing to do, and a stub that merely printed
    would let a broken helper pass this harness.
    """
    found = re.findall(r'\$SCRIPT_DIR/(_[A-Za-z0-9_]+\.py)', SCRIPT.read_text())
    assert found, (
        f"no post-gen helper found in {SCRIPT} — either the script stopped running one, "
        f"or this pattern stopped matching. Both are silent, so say so here."
    )
    return sorted(set(found))

#: What the fake ``buf`` writes when it is pretending to work. Two packages, because a
#: partial generation is one of the cases and needs something to be partial about.
PACKAGES = ("graph", "state")


def test_the_script_is_where_this_test_thinks_it_is() -> None:
    """Without this, a moved script would make every case below vacuously green."""
    assert SCRIPT.is_file(), f"{SCRIPT} not found — these tests drive the real script"


def _fake_repo(
    tmp_path: Path,
    *,
    generates: tuple[str, ...],
    headers: dict[str, str] | None = None,
) -> tuple[Path, Path]:
    """A tree shaped like this repository, with live stubs already in place.

    Returns ``(root, live_stubs)``. ``generates`` is what the fake ``buf`` will emit —
    an empty tuple is the silent-failure case that AF-244 reproduced. ``headers`` gives a
    package's module a first line of its own (a ``# sources:`` header) instead of the
    anonymous default.
    """
    root = tmp_path / "repo"
    (root / "proto").mkdir(parents=True)
    shutil.copy(REPO / "proto" / "buf.gen.yaml", root / "proto" / "buf.gen.yaml")
    for pkg in PACKAGES:
        (root / "proto" / "ai_council" / pkg / "v1").mkdir(parents=True)
    live = root / "packages" / "proto-gen" / "src" / "ai_council_proto" / "ai_council"
    live.mkdir(parents=True)
    (live / "MARKER.py").write_text("# the stubs that were already here\n")
    # A hand-written module BESIDE the generated subtree (ADR-065) — it must survive too.
    (live.parent / "tenant_scope.py").write_text("# hand-written, not generated\n")

    (root / "scripts").mkdir()
    shutil.copy(SCRIPT, root / "scripts" / "gen-proto.sh")
    # The post-gen helpers are DERIVED from the script, not listed. A hand-written list
    # here goes stale the moment a pass is added — silently, and in the direction that
    # costs most: every test in this file would fail on the NEW pass rather than on the
    # property it guards, so the red would name the wrong thing. Measured 2026-09-11,
    # which is how this comment exists.
    for helper in _post_gen_helpers():
        shutil.copy(REPO / "scripts" / helper, root / "scripts" / helper)

    bindir = tmp_path / "bin"
    bindir.mkdir()
    header_of = headers or {}
    emit = "\n".join(
        f'mkdir -p "$OUT/ai_council/{pkg}/v1"; '
        f'echo "{header_of.get(pkg, "# generated")}" > "$OUT/ai_council/{pkg}/v1/__init__.py"'
        for pkg in generates
    )
    # `-o BASE` is prepended to the `out:` path of the template in the directory buf runs in
    # (the open one says ../packages/proto-gen/src/ai_council_proto) — the same arithmetic the
    # real buf does, reproduced rather than assumed.
    (bindir / "buf").write_text(
        "#!/usr/bin/env bash\n"
        'if [ "$1" = "lint" ]; then exit 0; fi\n'
        'BASE=""\n'
        'while [ $# -gt 0 ]; do\n'
        '  if [ "$1" = "-o" ]; then BASE="$2"; shift; fi\n'
        '  if [ "$1" = "--template" ]; then exit 0; fi\n'
        "  shift\n"
        "done\n"
        '[ -n "$BASE" ] || exit 0\n'
        'OUT="$BASE/$(sed -n \'s/^ *out: *//p\' buf.gen.yaml | head -1)"\n'
        'mkdir -p "$OUT"\n'
        f"{emit}\n"
        "exit 0\n",
    )
    (bindir / "buf").chmod(0o755)
    return root, live


def _run(root: Path, tmp_path: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ, PATH=f"{tmp_path / 'bin'}:{os.environ['PATH']}")
    return subprocess.run(  # noqa: S603 - the script under test
        ["bash", str(root / "scripts" / "gen-proto.sh"), *args],  # noqa: S607
        capture_output=True, text=True, env=env, timeout=120, check=False,
    )


def test_a_generation_that_produced_nothing_leaves_the_stubs_alone(
    tmp_path: Path,
) -> None:
    """The AF-244 reproduction: buf emits nothing and the script must not publish it."""
    root, live = _fake_repo(tmp_path, generates=())

    result = _run(root, tmp_path)

    assert result.returncode != 0, (
        "the script reported success over an empty generation — exactly the shape that "
        f"deleted the tree on 2026-08-20.\nstdout: {result.stdout}"
    )
    assert (live / "MARKER.py").is_file(), (
        "the previous stubs were destroyed by a generation that produced nothing"
    )


def test_a_partial_generation_leaves_the_stubs_alone(tmp_path: Path) -> None:
    """One package missing is still a failed generation, and half a tree is worse.

    A tree holding some packages and not others imports, so nothing announces it: the
    failure surfaces later as a missing symbol in whichever service reached for the
    package that was not written.
    """
    root, live = _fake_repo(tmp_path, generates=(PACKAGES[0],))

    result = _run(root, tmp_path)

    assert result.returncode != 0, f"a partial generation was published\n{result.stdout}"
    assert (live / "MARKER.py").is_file(), "the previous stubs were destroyed"
    assert PACKAGES[1] in result.stderr, (
        f"the refusal does not name the package that was missing: {result.stderr}"
    )


def test_a_complete_generation_replaces_the_stubs(tmp_path: Path) -> None:
    """The control. Without it this file would pass on a script that never publishes."""
    root, live = _fake_repo(tmp_path, generates=PACKAGES)

    result = _run(root, tmp_path)

    assert result.returncode == 0, f"a complete generation failed\n{result.stderr}"
    assert not (live / "MARKER.py").exists(), "the old stubs were not replaced"
    for pkg in PACKAGES:
        assert (live / pkg / "v1" / "__init__.py").is_file(), f"{pkg} was not published"
    assert (live.parent / "tenant_scope.py").is_file(), (
        "the hand-written module beside the generated subtree was deleted (ADR-065)"
    )


def test_a_proto_directory_it_is_given_generates_into_that_directory_s_own_output(tmp_path: Path) -> None:
    """Another tree of protos (the paid one, ADR-230) is generated by the same script: its stubs
    land where ITS template says, with the same checks, and the default tree is left alone."""
    root, live = _fake_repo(tmp_path, generates=("ledger",))
    other = root / "other" / "proto"
    (other / "ai_council" / "ledger" / "v1").mkdir(parents=True)
    (other / "buf.gen.yaml").write_text("version: v2\nplugins:\n  - local: x\n    out: ../stubs/src/other_proto\n")
    stubs = root / "other" / "stubs" / "src" / "other_proto" / "ai_council"

    result = _run(root, tmp_path, str(other))

    assert result.returncode == 0, f"generating the given tree failed\n{result.stderr}"
    assert (stubs / "ledger" / "v1" / "__init__.py").is_file(), (
        "the given tree's stubs are not where its template says"
    )
    assert (live / "MARKER.py").is_file(), "generating another tree replaced the default tree's stubs"
    assert not (live / "ledger").exists(), "the given tree's stubs landed in the default tree"


def test_a_given_proto_directory_whose_template_names_no_output_is_refused(tmp_path: Path) -> None:
    """No `out:` means nowhere to put stubs; the script must say so rather than guess the default."""
    root, live = _fake_repo(tmp_path, generates=("ledger",))
    other = root / "other" / "proto"
    (other / "ai_council" / "ledger" / "v1").mkdir(parents=True)
    (other / "buf.gen.yaml").write_text("version: v2\nplugins:\n  - local: x\n")

    result = _run(root, tmp_path, str(other))

    assert result.returncode != 0, f"a template with no output was accepted\n{result.stdout}"
    assert "out:" in result.stderr, f"the refusal does not name what is missing: {result.stderr}"
    assert (live / "MARKER.py").is_file(), "the default tree's stubs were touched"


def _two_protos_in_graph(root: Path) -> None:
    for name in ("a.proto", "b.proto"):
        (root / "proto" / "ai_council" / "graph" / "v1" / name).write_text('syntax = "proto3";\n')


def test_a_module_missing_one_of_its_sources_is_refused(tmp_path: Path) -> None:
    """A package holding several .proto files gets ONE ``__init__.py``, emitted once per
    proto that depends on the package — and buf keeps the FIRST occurrence and drops the
    rest. Only the occurrence generated FROM the package lists every source; one emitted
    as a dependency lists a subset and lacks the others' symbols. Measured: ``common/v1``
    was committed without ``ErrorCode`` (knowledge/note/a90bf22054d24bf9802d1f32ac1959c7),
    and nothing — pyright, tests, this script — noticed, because the module still imports.
    """
    root, live = _fake_repo(
        tmp_path, generates=PACKAGES,
        headers={"graph": "# sources: ai_council/graph/v1/b.proto"},
    )
    _two_protos_in_graph(root)

    result = _run(root, tmp_path)

    assert result.returncode != 0, f"a module missing a source was published\n{result.stdout}"
    assert (live / "MARKER.py").is_file(), "the previous stubs were destroyed"
    assert "ai_council/graph/v1/a.proto" in result.stderr, (
        f"the refusal does not name the source that went missing: {result.stderr}"
    )
    assert "ai_council/graph/v1/b.proto" not in result.stderr, (
        f"the refusal names a source that IS in the module: {result.stderr}"
    )


def test_a_module_carrying_all_its_sources_is_published(tmp_path: Path) -> None:
    """The control for the case above: the same tree, a complete header, a clean swap."""
    root, live = _fake_repo(
        tmp_path, generates=PACKAGES,
        headers={"graph": "# sources: ai_council/graph/v1/a.proto, ai_council/graph/v1/b.proto"},
    )
    _two_protos_in_graph(root)

    result = _run(root, tmp_path)

    assert result.returncode == 0, f"a complete module was refused\n{result.stderr}"
    assert not (live / "MARKER.py").exists(), "the old stubs were not replaced"


def test_nothing_is_left_behind_in_the_package(tmp_path: Path) -> None:
    """Staging and the displaced tree are temporary; a failed run must not hoard them."""
    root, _ = _fake_repo(tmp_path, generates=())

    _run(root, tmp_path)

    leftovers = sorted(
        p.name for p in (root / "packages" / "proto-gen").iterdir()
        if p.name.startswith((".gen-stage", ".gen-stale"))
    )
    assert not leftovers, f"a failed run left staging directories behind: {leftovers}"


#: Generous, and bounded for a reason: this is the one test here that waits on another
#: process. A fixed ``sleep`` would measure the machine; polling with a ceiling measures
#: whether the announcement ever arrives.
ANNOUNCE_BUDGET_S = 30.0


def test_a_second_generator_says_it_is_waiting(tmp_path: Path) -> None:
    """Two generators interleaving is how a tree ends up holding half of each.

    The lock is only half the fix; the other half is that the wait is SPOKEN. A script
    that blocks silently is indistinguishable from one that hung, and the person watching
    it has no way to tell which — so they kill it, and killing a generator mid-swap is
    the failure the lock exists to prevent.
    """
    root, _ = _fake_repo(tmp_path, generates=PACKAGES)
    lock_path = root / "packages" / "proto-gen" / ".gen-proto.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)

    env = dict(os.environ, PATH=f"{tmp_path / 'bin'}:{os.environ['PATH']}")
    with lock_path.open("w") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        proc = subprocess.Popen(  # noqa: S603 - the script under test
            ["bash", str(root / "scripts" / "gen-proto.sh")],  # noqa: S607
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env,
        )
        try:
            # A reader THREAD rather than non-blocking reads: a `TextIOWrapper` put into
            # non-blocking mode raises from inside the io stack instead of returning what
            # it has. The thread blocks on readline and the test blocks on the queue, so
            # the ceiling is on the ANSWER arriving, never on a fixed sleep.
            lines: queue.Queue[str] = queue.Queue()
            assert proc.stderr is not None
            reader = threading.Thread(
                target=lambda: [lines.put(line) for line in proc.stderr],  # type: ignore[union-attr]
                daemon=True,
            )
            reader.start()
            said = ""
            deadline = time.monotonic() + ANNOUNCE_BUDGET_S
            while time.monotonic() < deadline and "waiting" not in said:
                try:
                    said += lines.get(timeout=0.2)
                except queue.Empty:
                    if proc.poll() is not None:
                        break
            assert "waiting" in said, (
                "the second generator blocked without saying so; a silent block reads as "
                f"a hang and gets killed. stderr so far: {said!r}"
            )
            assert proc.poll() is None, (
                "the second generator did not wait for the lock at all — two of them can "
                "interleave in the same tree"
            )
        finally:
            proc.kill()
            proc.wait(timeout=10)


@pytest.mark.parametrize("generates", [(), PACKAGES], ids=["failed", "succeeded"])
def test_the_run_says_which_it_was(tmp_path: Path, generates: tuple[str, ...]) -> None:
    """A run must not be silent about which of the two happened.

    The 2026-08-20 failure printed the success sentence. Whatever else changes here,
    that sentence must never appear over a refusal.
    """
    root, _ = _fake_repo(tmp_path, generates=generates)

    result = _run(root, tmp_path)

    said_success = "Proto stubs generated" in result.stdout
    assert said_success == (result.returncode == 0), (
        "the script's words and its exit code disagree — "
        f"rc={result.returncode}, said_success={said_success}\n{result.stdout}"
    )

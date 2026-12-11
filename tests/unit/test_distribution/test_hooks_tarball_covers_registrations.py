"""The hooks archive must cover what the self-update claims to track (AF-81).

The program's ``self-update`` re-runs the bootstrap installer for download-mode installs
when the advertised digest of ``/agent/ai-council-hooks.tar.gz`` differs from the
one recorded at install time. That digest is therefore the ONLY trigger a remote
user has, and what it covers decides what can ever reach them.

The registrations — ``async``, timeouts, matchers, which hook runs on which
event — live in ``council-hooks/hook-registrations.json`` (until HK-4.1, ``HOOK_DEFS`` inside
``scripts/install-hooks.sh``), not in any hook script. While they sat outside the archive, a
change confined to them moved
nothing: adding ``async: True`` to a hook, raising a timeout, or registering an
existing script on a new event was invisible to every download-mode install,
forever. It had not bitten only because a new hook normally ships a new SCRIPT as
well, and scripts ARE in the archive — luck, not design.

Two checks below, and they guard different halves:

1. the two publish paths agree — derived from BOTH sides, never from a list here;
2. the digest actually moves for an installer-only change, with a control case
   that must NOT move it.
"""

from __future__ import annotations

import hashlib
import re
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
BUILD_SCRIPT = ROOT / "scripts" / "stage-agent-files.sh"
UI_DOCKERFILE = ROOT / "ui" / "Dockerfile"

# The archive both paths build. Anchored on the output name so a second, unrelated
# `tar czf` in either file cannot be picked up by mistake.
_TAR_RE = re.compile(
    r"tar czf [^\n]*ai-council-hooks\.tar\.gz(?P<args>(?:[^\n]*\\\n)*[^\n]*)",
)
# Each path names the repo root its own way; the archive LAYOUT is what must match.
_ROOT_PREFIXES = ("${REPO_ROOT}/", "/repo/")


def _relative(directory: str) -> str:
    for prefix in _ROOT_PREFIXES:
        if directory.startswith(prefix):
            return directory[len(prefix) :]
    return directory


def _covered(source: Path) -> set[tuple[str, str]]:
    """The (directory, member) pairs a publish path puts into the archive.

    Read out of the real command rather than restated, so a member added to one
    path and not the other shows up as a difference instead of as a comment
    nobody re-reads.

    Walked as TOKENS, not matched with one regex: member names carry hyphens
    (``install-hooks.sh``, ``ai-council-conventions``) and the shell path is quoted
    in one file and bare in the other, both of which a character-class pattern
    gets wrong — the first draft of this file silently parsed ``install`` as a
    member and blamed the tree for not containing it.
    """
    text = source.read_text(encoding="utf-8")
    match = _TAR_RE.search(text)
    assert match is not None, (
        f"no `tar czf … ai-council-hooks.tar.gz` found in {source.name} — the "
        "archive moved or was renamed, and this gate just went blind"
    )

    pairs: set[tuple[str, str]] = set()
    directory: str | None = None
    tokens = match.group("args").replace("\\\n", " ").split()
    index = 0
    while index < len(tokens):
        token = tokens[index].strip("\"'")
        if token == "&&":  # the Dockerfile chains sha256sum onto the same RUN
            break
        if token == "-C":
            directory = _relative(tokens[index + 1].strip("\"'"))
            index += 2
            continue
        if directory is not None and token:
            pairs.add((directory, token))
        index += 1
    return pairs


def test_both_publish_paths_ship_the_same_archive() -> None:
    """``ui/Dockerfile`` says it MUST mirror ``stage-agent-files.sh``.

    A comment cannot enforce that — and the two paths feed the SAME ``/agent/``
    surface, so a member added to one only is served or not served depending on
    which way a given host was built. Each side is read from its own command and
    compared with the other, so neither can be the source of truth for the test.
    """
    from_script = _covered(BUILD_SCRIPT)
    from_docker = _covered(UI_DOCKERFILE)

    assert from_script, f"parsed nothing out of {BUILD_SCRIPT.name}"
    assert from_script == from_docker, (
        f"the two publish paths disagree about the hooks archive — "
        f"only in {BUILD_SCRIPT.name}: {sorted(from_script - from_docker)}; "
        f"only in {UI_DOCKERFILE.name}: {sorted(from_docker - from_script)}"
    )


PLATFORM_BUILDER = ROOT / "council-hooks" / "build-platforms.sh"


def _built(directory: str) -> bool:
    """A member git ignores is not in the tree: the build recipe makes it (the hook program)."""
    probe = subprocess.run(  # noqa: S603, S607 — git on this checkout
        ["git", "check-ignore", "-q", f"{directory}/"], cwd=ROOT, check=False,
    )
    return probe.returncode == 0


def test_every_member_exists_in_the_tree() -> None:
    """A member that no longer exists makes `tar` fail the whole release build."""
    pairs = sorted(_covered(BUILD_SCRIPT))
    missing = [f"{d}/{m}" for d, m in pairs if not _built(d) and not (ROOT / d / m).exists()]
    assert not missing, f"archive members that are not in the tree: {missing}"
    assert any(not _built(d) for d, _ in pairs), "control: every member reads as built"


def test_every_built_member_is_made_where_both_paths_take_it_from() -> None:
    """A built member is in no tree, so `tar` finds it only if the recipe put it there.

    The image lays the recipe's output into the directory its tar names; the host path
    builds the same stage into the same directory. Read from the Dockerfile and from the
    builder script, not restated.
    """
    built = [(d, m) for d, m in sorted(_covered(BUILD_SCRIPT)) if _built(d)]
    assert built, "control: the hook program's builds are in the archive (HK-2)"
    dockerfile = UI_DOCKERFILE.read_text(encoding="utf-8")
    stages = set(re.findall(r"^FROM \S+ AS (\S+)$", dockerfile, re.M))
    builder = PLATFORM_BUILDER.read_text(encoding="utf-8")
    script = BUILD_SCRIPT.read_text(encoding="utf-8")
    for directory, member in built:
        copied = re.search(rf"^COPY --from=(\S+) / \./{re.escape(directory)}/$", dockerfile, re.M)
        assert copied, f"ui/Dockerfile copies nothing into ./{directory}/, which its tar packs"
        stage = copied.group(1)
        assert stage in stages, f"ui/Dockerfile copies from an unknown stage {stage}"
        assert f'dest="$out/{member}"' in builder, f"{PLATFORM_BUILDER.name} makes no {member}"
        assert f'BUILDS_DIR="${{REPO_ROOT}}/{directory}"' in script, f"{BUILD_SCRIPT.name} names no {directory}"
        assert f'--target {stage} \\\n    --output "type=local,dest=${{BUILDS_DIR}}"' in script, (
            f"{BUILD_SCRIPT.name} does not build stage {stage} into {directory}"
        )


def _exclusions(source: Path) -> set[str]:
    """The ``--exclude`` patterns a publish path declares, read from its command."""
    match = _TAR_RE.search(source.read_text(encoding="utf-8"))
    assert match is not None, f"no hooks-archive tar found in {source.name}"
    tokens = match.group("args").replace("\\\n", " ").split()
    return {
        token.split("=", 1)[1].strip("\"'")
        for token in tokens
        if token.startswith("--exclude=")
    }


def test_both_publish_paths_exclude_the_same_things() -> None:
    """Same members is not enough — the archives must also agree on what is LEFT OUT.

    The digest of this archive is the only update trigger a download-mode install
    ever receives, so it has to be a function of the commit and of nothing else.
    It was not: this path tars the working tree, where three ``.py`` helpers leave
    a ``__pycache__`` behind on any machine that has run a hook, while the
    Dockerfile path never sees one because the repo ``.dockerignore`` drops it.

    Measured 2026-09-02 by listing both archives from one commit: they differed by
    exactly ``__pycache__/`` and its three ``.pyc`` files. Same source, two
    digests, decided by whether the builder had ever run the hooks.

    The membership check above cannot see this — an excluded file is absent from
    both command lines by construction — which is why it is a separate assertion
    rather than a widening of that one.
    """
    from_script = _exclusions(BUILD_SCRIPT)
    from_docker = _exclusions(UI_DOCKERFILE)

    assert from_script, (
        f"{BUILD_SCRIPT.name} declares no --exclude: it tars the working tree, so "
        "build leftovers land in the archive and move the digest"
    )
    assert from_script == from_docker, (
        "the two publish paths exclude different things, so one commit yields two "
        f"digests — only in {BUILD_SCRIPT.name}: {sorted(from_script - from_docker)}; "
        f"only in {UI_DOCKERFILE.name}: {sorted(from_docker - from_script)}"
    )


def _stage(tmp: Path, extra: tuple[str, ...] = ()) -> Path:
    """A minimal copy of the repo holding everything the archive references. A built member
    (the hook program's builds) stands in as its platform table: the digest checks below are
    about what the TREE contributes, and need no recipe run."""
    stage = tmp / "repo"
    for directory, member in sorted(_covered(BUILD_SCRIPT)):
        src = ROOT / directory / member
        dst = stage / directory / member
        dst.parent.mkdir(parents=True, exist_ok=True)
        if _built(directory):
            dst.mkdir()
            shutil.copy2(ROOT / "council-hooks" / "platforms.txt", dst / "platforms.txt")
        elif src.is_dir():
            shutil.copytree(src, dst)
        else:
            shutil.copy2(src, dst)
    for rel in extra:
        dst = stage / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / rel, dst)
    return stage


def _digest(stage: Path, out: Path) -> str:
    """Build the archive exactly the way the publish paths do, and hash it."""
    command = ["tar", "czf", str(out)]
    by_dir: dict[str, list[str]] = {}
    for directory, member in sorted(_covered(BUILD_SCRIPT)):
        by_dir.setdefault(directory, []).append(member)
    for directory, members in sorted(by_dir.items()):
        command += ["-C", str(stage / directory), *members]
    subprocess.run(command, check=True, capture_output=True)
    return hashlib.sha256(out.read_bytes()).hexdigest()


def _archive_from_the_tree(tmp: Path) -> list[str]:
    """The members of the archive built the way the publish paths build it, from THIS working tree:
    the same members out of the real command, the same exclusions. A built member (the program's
    builds) stands in as its platform table, as in `_stage` — it is not what this check is about."""
    stage = tmp / "repo"
    for directory, member in sorted(_covered(BUILD_SCRIPT)):
        if _built(directory):
            (stage / directory / member).mkdir(parents=True)
            shutil.copy2(ROOT / "council-hooks" / "platforms.txt", stage / directory / member / "platforms.txt")
    out = tmp / "hooks.tgz"
    command = ["tar", "czf", str(out), *(f"--exclude={p}" for p in sorted(_exclusions(BUILD_SCRIPT)))]
    for directory, member in sorted(_covered(BUILD_SCRIPT)):
        command += ["-C", str(stage / directory if _built(directory) else ROOT / directory), member]
    subprocess.run(command, check=True, capture_output=True)  # noqa: S603 — tar over this checkout
    listed = subprocess.run(["tar", "-tzf", str(out)], check=True, capture_output=True, text=True)  # noqa: S607
    return listed.stdout.splitlines()


def test_the_archive_carries_no_python(tmp_path: Path) -> None:
    """On a person's machine there is only the agent and git (HK invariant 5), and every hook has one
    implementation — the program's (invariant 1). A `.py` in the archive is either a second
    implementation of a hook or a tool nothing on the machine runs; both ride to every machine.
    Read off the archive this tree builds, not off a list of files to keep out (defect a6b727ab)."""
    members = _archive_from_the_tree(tmp_path)
    assert any(m.endswith("hook-registrations.json") for m in members), f"control: the archive was read: {members}"
    python = [m for m in members if m.endswith((".py", ".pyc")) or "__pycache__" in m]
    assert not python, f"the hooks archive carries Python, which nothing on the machine runs: {python}"


def test_a_registration_only_change_moves_the_digest(tmp_path: Path) -> None:
    """The defect this file exists for: a change to a registration must reach remote users.

    ``async``/timeout/matcher changes never touch a hook script, so before AF-81
    this assertion could not have been made true by any amount of care in the table.
    """
    stage = _stage(tmp_path)
    before = _digest(stage, tmp_path / "before.tgz")

    table = stage / "council-hooks" / "hook-registrations.json"
    text = table.read_text(encoding="utf-8")
    row = '"hook": "completion-check", "timeout": 20}'
    assert row in text, "control: the row this case edits is in the table"
    table.write_text(text.replace(row, '"hook": "completion-check", "timeout": 20, "async": true}'),
                     encoding="utf-8")
    after = _digest(stage, tmp_path / "after.tgz")

    assert before != after, (
        "changing a registration in the table left the archive digest unchanged — "
        "the self-update cannot see it, so no download-mode install ever will"
    )


def test_a_change_outside_the_archive_leaves_the_digest_alone(tmp_path: Path) -> None:
    """The control case, without which the test above proves nothing.

    A digest that moved for every edit anywhere would satisfy the assertion above
    while telling remote users to re-install on changes that cannot affect them.
    """
    stage = _stage(tmp_path, extra=("scripts/typecheck.sh",))
    before = _digest(stage, tmp_path / "before.tgz")

    unrelated = stage / "scripts" / "typecheck.sh"
    unrelated.write_text(unrelated.read_text(encoding="utf-8") + "\n# touched\n", encoding="utf-8")
    after = _digest(stage, tmp_path / "after.tgz")

    assert before == after, (
        "a file outside the archive moved the digest — the trigger would fire on "
        "changes that cannot reach a hooks install"
    )

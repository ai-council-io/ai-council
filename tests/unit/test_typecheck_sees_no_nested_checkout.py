"""The whole-repo type check reads this repository, not the checkouts nested inside it.

`.claude/worktrees/<agent>/` holds a full copy of the repository at the commit an agent started
from. pyright walks the directory tree, so without an exclude it type-checks every such copy at
full strictness. Measured 2026-09-17: `bash scripts/typecheck.sh` reported 3 276 errors, every one
of them inside two agents' worktrees and none in the tree — the gate every block must pass was red
about code nobody was changing, and a real error would have been one line in three thousand.

The population is asked of git (`git worktree list`), not written down here: a worktree created
somewhere other than `.claude/worktrees` must fail this test by name rather than slip past a list
that only knows the usual place. The usual place is checked as well, so the gate still means
something on a machine that has no worktree at the moment it runs.

What this does NOT check: that pyright honours the pattern the way the matcher below reads it.
The matcher follows pyright's documented glob rules (`**` any depth, `*` within a segment, a plain
path covers everything under it); the run of `scripts/typecheck.sh` is what proves the effect.
"""

from __future__ import annotations

import re
import subprocess
import tomllib
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]

#: Where Claude Code puts the worktrees it creates for agents. Checked even when none exists.
_AGENT_WORKTREE_PROBE = ".claude/worktrees/agent-probe"


def _pyright_excludes() -> list[str]:
    config = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    excludes = config["tool"]["pyright"]["exclude"]
    assert excludes, "[tool.pyright].exclude is empty — this gate would read nothing"
    return [str(pattern) for pattern in excludes]


def _pattern_regex(pattern: str) -> re.Pattern[str]:
    """pyright's exclude glob as a regex over a repository-relative POSIX path."""
    out = ""
    index = 0
    while index < len(pattern):
        if pattern.startswith("**/", index):
            out += "(?:.*/)?"
            index += 3
        elif pattern.startswith("**", index):
            out += ".*"
            index += 2
        elif pattern[index] == "*":
            out += "[^/]*"
            index += 1
        elif pattern[index] == "?":
            out += "[^/]"
            index += 1
        else:
            out += re.escape(pattern[index])
            index += 1
    return re.compile(out)


def _is_excluded(relative: str, patterns: list[str]) -> bool:
    """Whether some pattern names this path or a directory above it."""
    parts = relative.split("/")
    prefixes = ["/".join(parts[: n + 1]) for n in range(len(parts))]
    return any(
        _pattern_regex(pattern).fullmatch(prefix)
        for pattern in patterns
        for prefix in prefixes
    )


def _nested_worktrees(root: Path) -> list[str]:
    """Every worktree git knows about that lives INSIDE ``root``, repository-relative."""
    listing = subprocess.run(  # noqa: S603 — fixed argv, no shell
        ["git", "worktree", "list", "--porcelain"],  # noqa: S607
        cwd=root, capture_output=True, text=True, check=True,
    ).stdout
    resolved_root = root.resolve()
    nested: list[str] = []
    for line in listing.splitlines():
        if not line.startswith("worktree "):
            continue
        path = Path(line.removeprefix("worktree ")).resolve()
        if path != resolved_root and path.is_relative_to(resolved_root):
            nested.append(path.relative_to(resolved_root).as_posix())
    return nested


def test_no_worktree_inside_the_repository_is_type_checked() -> None:
    patterns = _pyright_excludes()
    population = [*_nested_worktrees(REPO_ROOT), _AGENT_WORKTREE_PROBE]
    print("checked:", population)

    seen = [path for path in population if not _is_excluded(path, patterns)]
    assert not seen, (
        f"pyright would type-check these nested checkouts as if they were this repository: "
        f"{seen}. Add their directory to [tool.pyright].exclude in pyproject.toml."
    )


def test_the_matcher_can_say_no() -> None:
    """Control: a gate whose matcher excludes everything passes on any configuration."""
    patterns = _pyright_excludes()
    assert not _is_excluded("services/api-gateway/src/api_gateway/main.py", patterns)
    assert not _is_excluded("tests/unit/test_repo_files.py", patterns)
    assert _is_excluded("dist/release-x/.winrm-venv/lib/requests/api.py", patterns)
    assert _is_excluded("services/x/.venv/lib/site.py", patterns)


def test_the_worktree_listing_finds_a_nested_checkout(tmp_path: Path) -> None:
    """Control for the population: a worktree created inside a repository is reported."""
    def git(*args: str) -> None:
        subprocess.run(  # noqa: S603 — fixed argv
            ["git", "-c", "user.email=t@t", "-c", "user.name=t", *args],  # noqa: S607
            cwd=tmp_path, check=True, capture_output=True,
        )

    git("init", "-q", "-b", "main")
    (tmp_path / "f.txt").write_text("x", encoding="utf-8")
    git("add", ".")
    git("commit", "-qm", "seed")
    git("worktree", "add", "-q", "somewhere/else/agent", "-b", "agent")

    assert _nested_worktrees(tmp_path) == ["somewhere/else/agent"]
    assert not _is_excluded("somewhere/else/agent", _pyright_excludes())

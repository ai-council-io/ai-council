"""The repo-root build context has a size budget, and this test enforces it.

Every image except `vector-base` and `caddy-preview` builds with the repo root
as its context, and Docker tars and uploads that whole directory to the daemon
*before* it reads the first line of the Dockerfile. The cost is therefore paid
once per image, per release — and a release builds the repo root ~44 times
(22 services in the `docker compose up -d --build` release gate, 22 images in
the push loop).

Measured 2026-08-20, when `.dockerignore` excluded only the embedding model:
**29.38 GB of context, 3 m 28 s per build** — about two and a half hours of a
release spent tarring files no Dockerfile COPYs. `dist/` alone held 26 GB of
previous release bundles; nothing had ever excluded it, and nothing would have
noticed, because a bloated context does not fail — it is just slow, uniformly,
in a place nobody reads the timing of.

That is the failure mode this test exists for. It is not measuring a
performance nicety; it is measuring whether the release is still buildable in
a sane amount of time, and the only way that regresses is silently.
"""
from __future__ import annotations

import fnmatch
import os
import re
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[3]
_DOCKERIGNORE = _REPO_ROOT / ".dockerignore"

# Generous against source growth (measured 26 MB on 2026-08-20), tight enough
# that any build artefact, dependency tree or dataset landing in the repo root
# trips it long before it costs hours. Raising this number is a decision, not
# a fix: check first that whatever grew is actually COPYed by a Dockerfile.
_BUDGET_BYTES = 100 * 1024 * 1024


def _rules() -> tuple[set[str], set[str], set[str]]:
    """Parse `.dockerignore` into the three shapes this repo actually uses.

    Returns ``(exact_paths, any_dir_names, basename_globs)``. A pattern outside
    these shapes is rejected by ``test_every_pattern_is_a_shape_we_understand``
    rather than silently skipped — a matcher that quietly drops a rule
    over-counts, which fails loudly, but one that quietly *adds* a rule would
    under-count and let the context regrow behind a green test.
    """
    exact: set[str] = set()
    any_dir: set[str] = set()
    globs: set[str] = set()
    for raw in _DOCKERIGNORE.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("**/"):
            rest = line[3:]
            (any_dir if rest.endswith("/") else globs).add(rest.rstrip("/"))
        else:
            exact.add(line.rstrip("/"))
    return exact, any_dir, globs


def _context_bytes() -> tuple[int, dict[str, int]]:
    """Total bytes Docker would send, plus a per-top-level-entry breakdown."""
    exact, any_dir, globs = _rules()
    total = 0
    by_top: dict[str, int] = {}

    for dirpath, dirnames, filenames in os.walk(_REPO_ROOT):
        rel_dir = Path(dirpath).relative_to(_REPO_ROOT)
        dirnames[:] = [
            d
            for d in dirnames
            if d not in any_dir and (rel_dir / d).as_posix() not in exact
        ]
        for name in filenames:
            rel = (rel_dir / name).as_posix()
            if rel in exact or any(fnmatch.fnmatch(name, g) for g in globs):
                continue
            try:
                size = (Path(dirpath) / name).stat().st_size
            except OSError:
                continue  # a file that vanished mid-walk is not context
            total += size
            top = rel.split("/", 1)[0]
            by_top[top] = by_top.get(top, 0) + size

    return total, by_top


def test_every_pattern_is_a_shape_we_understand() -> None:
    """Guards the guard: an unparsed pattern makes the measurement a fiction."""
    for raw in _DOCKERIGNORE.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        assert not line.startswith("!"), (
            f"{line!r}: negation is not supported by the budget matcher. Either "
            "express the rule without it or teach _rules() the shape."
        )
        body = line.removeprefix("**/")
        assert "*" not in body.rstrip("/") or "/" not in body.rstrip("/"), (
            f"{line!r}: a glob spanning path segments is not supported by the "
            "budget matcher. Teach _rules() the shape before adding it."
        )


def test_the_walk_finds_the_sources() -> None:
    """Guards the guard the other way: a matcher that excludes everything
    would report 0 bytes and pass forever."""
    _, by_top = _context_bytes()
    for required in ("packages", "services", "ui", "proto", "scripts"):
        assert by_top.get(required, 0) > 0, (
            f"{required}/ contributes nothing to the build context — the "
            "matcher is over-excluding and the budget below is meaningless"
        )


def test_the_context_stays_within_budget() -> None:
    total, by_top = _context_bytes()
    worst = sorted(by_top.items(), key=lambda kv: -kv[1])[:10]
    breakdown = "\n".join(f"  {n:<28} {b / 1024 / 1024:>10.1f} MB" for n, b in worst)
    assert total <= _BUDGET_BYTES, (
        f"the repo-root Docker build context is {total / 1024 / 1024:.0f} MB, "
        f"over the {_BUDGET_BYTES / 1024 / 1024:.0f} MB budget. A release sends "
        f"this ~44 times.\nLargest contributors:\n{breakdown}\n"
        "Add what grew to .dockerignore unless a Dockerfile COPYs it."
    )


def test_the_dev_stand_agent_archive_stays_excluded() -> None:
    """The dev stand keeps the 600 MB host-runtime archive in two directories under the
    repo root, both named by `scripts/stage-agent-files.sh`: the one it is read from
    (the ui build's separate `agent-runtime` context) and the one it is staged into
    (bind-mounted into the dev ui). No Dockerfile COPYs either from the root context,
    yet before they were excluded the release gate measured that context at 1 218 MB
    (2026-10-31). The paths are read from the stager, so a moved directory is followed."""
    stager = (_REPO_ROOT / "scripts" / "stage-agent-files.sh").read_text(encoding="utf-8")
    dirs = re.findall(r'^(?:ARTIFACT|RUNTIME)_DIR="[^\n]*?\$\{REPO_ROOT\}/([^"}]+)', stager, re.M)
    assert len(dirs) == 2, f"stage-agent-files.sh names {dirs}, expected its two directories"
    exact, _, _ = _rules()
    missing = [d for d in dirs if d.rstrip("/") not in exact]
    assert not missing, (
        f"{missing} not in .dockerignore — every repo-root build uploads the agent archive"
    )


def test_the_known_offenders_stay_excluded() -> None:
    """`dist/` is named because it is the one that actually happened: 26 GB of
    previous release bundles, uploaded to the daemon 44 times per release."""
    _, by_top = _context_bytes()
    for name in ("dist", ".git", ".venv", "node_modules"):
        assert by_top.get(name, 0) == 0, (
            f"{name}/ is back in the build context — no Dockerfile COPYs it"
        )

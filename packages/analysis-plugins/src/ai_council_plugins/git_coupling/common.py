"""Git coupling — files that change together, mined from ``git log``.

Two files that are edited in the same commits over and over are coupled even
when no import connects them (a cross-cutting concern, a leaky abstraction, a
shotgun-surgery hotspot). This layer surfaces that hidden coupling as
``COUPLED_WITH`` edges between :File nodes, which L8 then reads for the
``scattered_functionality`` smell, and which are pushed to the agent as a
"these files usually change together — check them too" hint.

Design notes:
  * Language-agnostic — runs on the merged graph after L1 (needs :File FQNs).
  * The checkout (with ``.git``) is on disk at ``context.project_path``; under
    the ADR-046 multi-repo layout each repository is a subdir with its own
    ``.git``, so ``git log`` runs per repo and paths are prefixed with the repo
    name to match the root-relative File FQNs.
  * History is bounded by the clone depth (``--depth=50`` by default). Co-change
    is computed over whatever history is available; the edge is INFERRED
    (statistical), never claimed as ground truth.
  * The only external boundary is the ``git`` subprocess; the co-change maths is
    a pure function (:func:`compute_cochange_edges`) for deterministic testing.
"""

from __future__ import annotations

import logging
import os
import subprocess
from collections import Counter
from dataclasses import dataclass
from itertools import combinations
from pathlib import Path
from typing import TYPE_CHECKING

from ai_council_shared.git_branches.runner import SAFE_DIRECTORY_FLAGS

from ai_council_plugins.context import AnalysisResult, EdgeData
from ai_council_plugins.hookspecs import hookimpl

if TYPE_CHECKING:
    from ai_council_plugins.context import AnalysisContext

logger = logging.getLogger(__name__)

# git separates commits in the log stream with this record-separator byte so we
# can split file-name blocks unambiguously (file paths never contain it).
_RECORD_SEP = "\x1e"


@dataclass(frozen=True)
class GitCouplingConfig:
    """Thresholds for co-change edge extraction (overridable via context.config)."""

    max_commits: int = 1000        # cap history scanned per repo
    max_files_per_commit: int = 30  # skip mass commits (reformats, merges) — noise
    min_cochanges: int = 3         # a pair must co-change at least this many times
    min_strength: float = 0.5      # min association strength to keep an edge
    max_edges: int = 2000          # cap total edges (top by strength)
    timeout_s: float = 30.0        # git log wall-clock budget per repo


def _build_config(config: dict) -> GitCouplingConfig:
    """Build config from context.config using the ``git_coupling_`` prefix."""
    defaults = GitCouplingConfig()
    return GitCouplingConfig(
        max_commits=int(config.get("git_coupling_max_commits", defaults.max_commits)),
        max_files_per_commit=int(
            config.get("git_coupling_max_files_per_commit", defaults.max_files_per_commit)
        ),
        min_cochanges=int(config.get("git_coupling_min_cochanges", defaults.min_cochanges)),
        min_strength=float(config.get("git_coupling_min_strength", defaults.min_strength)),
        max_edges=int(config.get("git_coupling_max_edges", defaults.max_edges)),
        timeout_s=float(config.get("git_coupling_timeout_s", defaults.timeout_s)),
    )


def compute_cochange_edges(
    commits: list[list[str]],
    path_to_fqn: dict[str, str],
    cfg: GitCouplingConfig,
) -> list[EdgeData]:
    """Build COUPLED_WITH edges from per-commit changed-file lists (pure).

    Args:
        commits: one list of root-relative file paths per commit.
        path_to_fqn: root-relative path → :File FQN (only tracked files couple).
        cfg: thresholds.

    Strength is the association ratio ``co_changes / min(changes_a, changes_b)``
    — 1.0 means "whenever the rarer file changed, the other changed too".
    """
    file_changes: Counter[str] = Counter()
    pair_cochanges: Counter[tuple[str, str]] = Counter()

    for files in commits:
        tracked = sorted({p for p in files if p in path_to_fqn})
        if not tracked or len(tracked) > cfg.max_files_per_commit:
            continue
        for path in tracked:
            file_changes[path] += 1
        for a, b in combinations(tracked, 2):
            pair_cochanges[(a, b)] += 1

    scored: list[tuple[float, int, str, str]] = []
    for (a, b), co in pair_cochanges.items():
        if co < cfg.min_cochanges:
            continue
        strength = co / min(file_changes[a], file_changes[b])
        if strength < cfg.min_strength:
            continue
        scored.append((strength, co, a, b))

    scored.sort(key=lambda t: (t[0], t[1]), reverse=True)

    return [
        EdgeData(
            source_fqn=path_to_fqn[a],
            target_fqn=path_to_fqn[b],
            edge_type="COUPLED_WITH",
            properties={
                "strength": round(strength, 3),
                "co_changes": co,
                # Statistical, not read from source — pin it explicitly.
                "provenance": "INFERRED",
            },
        )
        for strength, co, a, b in scored[: cfg.max_edges]
    ]


def _build_path_to_fqn(l1: AnalysisResult) -> dict[str, str]:
    """Map root-relative path → :File FQN from L1 filesystem nodes."""
    mapping: dict[str, str] = {}
    for node in l1.nodes:
        if node.label != "File":
            continue
        path = node.properties.get("path")
        if isinstance(path, str) and path:
            mapping[path] = node.fqn
    return mapping


def _discover_repos(project_path: Path) -> list[tuple[Path, str]]:
    """Return ``(repo_path, path_prefix)`` pairs for the project layout.

    Single-repo root (``project_path/.git`` exists) → one repo, no prefix.
    Multi-repo root (ADR-046) → each subdir with ``.git``, prefixed by its name.
    """
    if (project_path / ".git").exists():
        return [(project_path, "")]
    repos: list[tuple[Path, str]] = []
    try:
        entries = sorted(os.scandir(project_path), key=lambda e: e.name)
    except OSError:
        return repos
    for entry in entries:
        try:
            if entry.is_dir(follow_symlinks=True) and (Path(entry.path) / ".git").exists():
                repos.append((Path(entry.path), entry.name))
        except OSError:
            continue
    return repos


def _run_git_log(
    repo_path: Path, cfg: GitCouplingConfig,
) -> tuple[list[list[str]], str]:
    """Per-commit changed-file lists (repo-relative), plus why git could not answer.

    An EMPTY reason means git answered — so an empty commit list beside an empty
    reason is the real statement "this repository has no history yet", and the two
    stop being the same bytes.

    They were, and it cost the whole layer. ``FileNotFoundError`` is an ``OSError``,
    so an image with no git took the same branch as a repository with no commits: a
    warning inside the worker, an empty list out, and ``COUPLED_WITH`` reported as
    zero on every project. Measured 2026-08-27 — the relationship type had never
    been created in Neo4j at all, while ``hub_dependency`` from the SAME shipment
    had 5 rows, so the analyses had certainly run.
    """
    try:
        result = subprocess.run(
            [
                "git", *SAFE_DIRECTORY_FLAGS, "-C", str(repo_path), "log",
                f"--max-count={cfg.max_commits}",
                "--no-merges", "--name-only",
                f"--pretty=format:{_RECORD_SEP}",
            ],
            capture_output=True, text=True, timeout=cfg.timeout_s, check=False,
        )
    except FileNotFoundError:
        # Split out from the OSError below on purpose: this one is not about the
        # repository at all, it is about the IMAGE. Folding it in is what let the
        # layer ship into a container with no git and report zero for months.
        logger.warning("git is not runnable in this service image (%s)", repo_path)
        return [], "git is not runnable in this service image"
    except (OSError, subprocess.SubprocessError) as exc:
        logger.warning("git log failed in %s: %s", repo_path, exc, exc_info=True)
        return [], f"git log could not run: {exc}"
    if result.returncode != 0:
        if not _has_any_commit(repo_path, cfg):
            # `git log` exits 128 on a repository with no commits yet — the same
            # code as a broken one. That is an ANSWER ("no history"), and calling
            # it unavailable would raise an alarm on every freshly-created
            # repository: the false-red twin of the silent zero this split exists
            # to end. Decided structurally rather than by matching git's sentence,
            # which is wording and can change.
            return [], ""
        detail = result.stderr.strip().splitlines()
        logger.warning(
            "git log returned %d in %s: %s",
            result.returncode, repo_path, result.stderr.strip(),
        )
        return [], (
            f"git log exited {result.returncode}: {detail[0] if detail else 'no output'}"
        )
    return _parse_git_log(result.stdout), ""


def _has_any_commit(repo_path: Path, cfg: GitCouplingConfig) -> bool:
    """Whether the repository resolves HEAD — measured 2026-08-27 with a control.

    ``rev-parse --quiet --verify HEAD`` exits 1 on a repository with no commits and
    0 on one with a commit, so it separates "no history" from "could not read" where
    the exit code of ``git log`` cannot. Only ever reached AFTER ``git log`` ran, so
    git is known runnable here and a failure of this probe means the repository is
    genuinely unreadable.
    """
    try:
        probe = subprocess.run(
            ["git", *SAFE_DIRECTORY_FLAGS, "-C", str(repo_path),
             "rev-parse", "--quiet", "--verify", "HEAD"],
            capture_output=True, text=True, timeout=cfg.timeout_s, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return True
    return probe.returncode == 0


def _parse_git_log(stdout: str) -> list[list[str]]:
    """Parse ``git log --name-only`` output into per-commit file lists."""
    commits: list[list[str]] = []
    for block in stdout.split(_RECORD_SEP):
        files = [line.strip() for line in block.splitlines() if line.strip()]
        if files:
            commits.append(files)
    return commits


def _collect_commits(
    project_path: Path, cfg: GitCouplingConfig,
) -> tuple[list[list[str]], list[str]]:
    """Commits across all repos (path-prefixed), plus one reason per repo that refused.

    Reasons are per-repository rather than one for the project: on a multi-repo
    layout (ADR-046) one unreadable clone beside three readable ones produces a
    PARTIAL co-change graph, and a reader told only "it worked" would take that
    partial answer for the whole.

    A repository with no ``.git`` anywhere is deliberately NOT a reason. Nothing was
    asked of git there, so nothing failed — reporting it would raise an alarm on
    every project that legitimately has no history, which is the false-red half of
    the same defect.
    """
    commits: list[list[str]] = []
    unavailable: list[str] = []
    for repo_path, prefix in _discover_repos(project_path):
        repo_commits, reason = _run_git_log(repo_path, cfg)
        if reason:
            unavailable.append(f"{prefix or repo_path.name}: {reason}")
        for files in repo_commits:
            commits.append([f"{prefix}/{f}" if prefix else f for f in files])
    return commits, unavailable


class GitCouplingPlugin:
    """Emit COUPLED_WITH edges between files that change together in git history."""

    @hookimpl
    def analyze_git_coupling(self, context: AnalysisContext) -> AnalysisResult:
        l1 = context.previous_results.get("L1_structure")
        if not l1:
            return AnalysisResult(layer="git_coupling", language=context.language)

        path_to_fqn = _build_path_to_fqn(l1)
        if not path_to_fqn:
            return AnalysisResult(layer="git_coupling", language=context.language)

        cfg = _build_config(context.config)
        commits, unavailable = _collect_commits(context.project_path, cfg)
        edges = compute_cochange_edges(commits, path_to_fqn, cfg)

        if unavailable:
            # The count and the reason travel together, because on their own each
            # one misleads: "0 edges" reads as "nothing co-changes", and a reason
            # with no count hides that the answer is partial on a multi-repo project.
            logger.warning(
                "git_coupling could not read %d repositor(y/ies): %s — "
                "%d COUPLED_WITH edges are what the REST of the project produced",
                len(unavailable), "; ".join(unavailable), len(edges),
            )
        else:
            logger.info(
                "git_coupling: %d COUPLED_WITH edges from %d commits",
                len(edges), len(commits),
            )
        return AnalysisResult(
            layer="git_coupling",
            language=context.language,
            edges=edges,
            metadata={
                "cochange_edges": len(edges),
                "commits_scanned": len(commits),
                # The denominator beside the numerator: without it "0 edges from 0
                # commits" cannot be told from "0 edges from 4000 commits", and only
                # the second means the project genuinely has no co-change.
                "repos_unreadable": len(unavailable),
            },
            errors=unavailable,
        )

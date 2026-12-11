"""Synchronous text-search walker for the parser-service CodeSearch RPC.

Lives in parser-service (not api-gateway) because:
- the gateway is a thin REST proxy and must not contain domain logic
  (no-god-service / smart-endpoints-dumb-pipes conventions);
- parser-service already mounts ``/projects:ro`` and is the natural
  owner of source-file I/O alongside ``ReadSourceSnippet``.

The hard caps below bound how much wall time and memory a single
``CodeSearch`` invocation can consume — without them a wide glob (``*``)
on a large project freezes the calling process. Callers (gateway,
mcp-server, anyone else) get ``truncation_reason`` so they can show a
meaningful "results truncated because …" instead of pretending the
result is complete.

Implementation notes (incident hardening, 2026-04-30):

- ``os.walk`` with in-place ``dirs[:] = [...]`` pruning is used
  instead of ``Path.rglob`` so that excluded directories
  (``.git``, ``node_modules``, …) are never *descended into*. With
  ``rglob`` the filter only drops paths that have already been
  yielded — on a real repository the walker would burn its
  ``_MAX_FILES_VISITED`` budget on ``.git/objects/**`` before
  reaching any source file.
- Each matched path is re-validated against ``project_root`` via
  ``resolve()`` + ``is_relative_to`` so a symlink under the project
  cannot be used to read files outside the project root.
- Files whose first 4 KiB contain a NUL byte are treated as binary
  and skipped — covers ``.pdf``/``.parquet``/``.npy``/etc. that
  ``_SKIP_EXTENSIONS`` does not enumerate.
- ``line_content`` is capped to ``_MAX_LINE_CHARS`` characters so a
  single multi-megabyte line cannot blow up the gRPC response.
"""

from __future__ import annotations

import os
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import regex
from ai_council_shared.pattern_matching import glob_path_regex, glob_reaches_directory

# Compile/parse failures raised by ``compile_pattern`` (the third-party
# ``regex`` engine has its own error type, NOT a subclass of ``re.error``).
PatternError = regex.error

_MAX_FILES_VISITED = 20_000
_MAX_FILE_BYTES = 2 * 1024 * 1024
_MAX_TOTAL_BYTES_READ = 256 * 1024 * 1024
_MAX_WALL_SECONDS = 15.0
_MAX_LINE_CHARS = 1024
_BINARY_SNIFF_BYTES = 4096
# Matching window per line: bounds the cost of scanning pathological
# single-line files (minified bundles etc.). Matches beyond this offset
# are not found. This does NOT bound regex backtracking — that is what
# ``_SEARCH_TIMEOUT_SECONDS`` is for.
_MAX_SCAN_CHARS = 8192
# ReDoS guard: hard per-call budget for one ``Pattern.search``. The
# stdlib ``re`` engine holds the GIL for the whole match and cannot be
# interrupted, so a catastrophic pattern like ``(a|aa)+$`` would freeze
# the entire process — hence the third-party ``regex`` engine, whose
# ``timeout=`` raises ``TimeoutError`` mid-match. Normal searches finish
# in microseconds; 100 ms is ~1000x headroom.
_SEARCH_TIMEOUT_SECONDS = 0.1
# How often the line loop re-checks the wall-time budget. One check per
# line would be wasted syscalls; one per file lets a single huge file
# blow through the budget between checks.
_WALLTIME_CHECK_EVERY_LINES = 64

_SKIP_EXTENSIONS = frozenset({
    ".pyc", ".pyo", ".so", ".dylib", ".dll", ".exe",
    ".png", ".jpg", ".jpeg", ".gif", ".ico", ".svg",
    ".woff", ".woff2", ".ttf", ".eot",
    ".zip", ".tar", ".gz", ".bz2",
    ".db", ".sqlite", ".sqlite3",
    ".min.js", ".min.css",
})

_SKIP_DIRS = frozenset({
    "__pycache__", ".git", ".svn", "node_modules", ".venv", "venv",
    ".tox", ".mypy_cache", ".pytest_cache", ".ruff_cache",
    "dist", "build", ".eggs",
})


@dataclass(frozen=True)
class Match:
    file_path: str
    line_number: int
    line_content: str
    context: list[str]


@dataclass(frozen=True)
class FileCap:
    """A file whose matches were suppressed by ``max_matches_per_file``."""

    file_path: str
    total_matches: int
    shown_matches: int


@dataclass(frozen=True)
class SearchResult:
    matches: list[Match]
    truncated: bool
    # "" (completed), "limit", "max_files", "max_bytes", "max_walltime".
    reason: str
    capped_files: list[FileCap]


def compile_pattern(pattern: str, *, is_regex: bool, case_mode: str) -> regex.Pattern[str]:
    """Compile a search pattern; raises :data:`PatternError` on invalid regex.

    Compiles with the third-party ``regex`` engine (not stdlib ``re``) so
    the walker can enforce a per-call ``timeout`` — the ReDoS guard.

    ``case_mode`` is one of ``"smart"`` (default for empty/unknown values),
    ``"sensitive"``, ``"insensitive"``. Smart-case follows the ripgrep rule:
    an all-lowercase pattern matches case-insensitively, any uppercase
    character makes the match case-sensitive. In regex mode, escape
    sequences (``\\S``, ``\\W``, …) are ignored by the uppercase probe so
    they do not flip an otherwise-lowercase pattern to sensitive.
    """
    mode = case_mode if case_mode in ("sensitive", "insensitive") else "smart"
    if mode == "smart":
        probe = regex.sub(r"\\.", "", pattern) if is_regex else pattern
        mode = "sensitive" if any(c.isupper() for c in probe) else "insensitive"
    source = pattern if is_regex else regex.escape(pattern)
    flags = regex.IGNORECASE if mode == "insensitive" else 0
    return regex.compile(source, flags)


def _is_skipped_dir_name(name: str) -> bool:
    return name in _SKIP_DIRS or name.endswith(".egg-info")


def _has_skipped_extension(path: Path) -> bool:
    return any(path.name.endswith(ext) for ext in _SKIP_EXTENSIONS)


def glob_matcher(glob: str) -> Callable[[str], bool]:
    """How ``glob`` decides a file, asked of the path this search REPORTS (relative to the project root).

    The glob is read in the project's one path dialect (``glob_path_regex``): ``**`` is any
    number of directories, ``*`` stays inside one name. It is matched from the RIGHT, so
    ``*.py`` and ``dags/*.py`` name files at any depth, as they always have — unless it starts
    with ``/``, which anchors it at the project root. Empty and ``*`` take every file.

    Until 2026-09-29 this was ``Path.match`` on the absolute path, where ``**`` is ONE
    directory: ``server-spi-private/**/X.java`` answered nothing on a tree that has the file,
    and a leading ``/`` was read against the filesystem root, where no project path starts.
    """
    if glob in ("", "*"):
        return lambda _path: True
    if glob.startswith("/"):
        from_root = re.compile(glob_path_regex(glob.lstrip("/")) + r"\Z")
        return lambda path: from_root.match(path) is not None
    from_right = re.compile(r"(?:^|/)(?:" + glob_path_regex(glob) + r")\Z")
    return lambda path: from_right.search(path) is not None


def _cap_line(line: str, match_start: int) -> str:
    """Cap ``line`` to ``_MAX_LINE_CHARS``, windowed around the match.

    Without the window, a match found between ``_MAX_LINE_CHARS`` and
    ``_MAX_SCAN_CHARS`` would be reported with a ``line_content`` that
    does not contain the matched text at all.
    """
    if len(line) <= _MAX_LINE_CHARS:
        return line
    start = 0 if match_start < _MAX_LINE_CHARS - 64 else match_start - 64
    snippet = line[start:start + _MAX_LINE_CHARS]
    prefix = "…" if start > 0 else ""
    suffix = "…" if start + _MAX_LINE_CHARS < len(line) else ""
    return f"{prefix}{snippet}{suffix}"


def _looks_binary(file_path: Path) -> bool:
    """Cheap binary sniff — read first 4 KiB and look for a NUL byte.

    Standard ``grep`` heuristic. Avoids reading megabytes of e.g.
    ``.parquet`` or ``.npy`` that ``_SKIP_EXTENSIONS`` doesn't enumerate.
    """
    try:
        with file_path.open("rb") as fh:
            head = fh.read(_BINARY_SNIFF_BYTES)
    except OSError:
        return True
    return b"\0" in head


def collect_matches(
    project_root: Path,
    pattern: regex.Pattern[str],
    glob: str,
    limit: int,
    context_lines: int,
    max_matches_per_file: int = 0,
) -> SearchResult:
    """Walk ``project_root`` and return matches for compiled ``pattern``.

    ``project_root`` must be an already-validated absolute path inside
    the project tree. Each individual file under it is *also*
    validated (resolve + boundary check) to defeat symlink escape.

    ``max_matches_per_file`` (0 = no cap) bounds how many matches a single
    file may emit; further matches in that file are counted but suppressed
    and reported via ``SearchResult.capped_files``. Suppressed matches do
    NOT consume the global ``limit``.

    ``glob`` is read by :func:`glob_matcher`. One that starts with ``/`` also
    keeps the walk inside the directories it can match, so on a project
    larger than ``_MAX_FILES_VISITED`` it is the only glob that changes what
    the walk reaches; any other glob filters files the walk still visits.

    Raises :class:`TimeoutError` when a single pattern evaluation exceeds
    ``_SEARCH_TIMEOUT_SECONDS`` (catastrophic-backtracking guard) — the
    caller must surface this as an invalid-pattern error, not retry.
    """
    matches: list[Match] = []
    capped_files: list[FileCap] = []
    truncated = False
    reason = ""
    visited = 0
    total_bytes = 0
    started = time.monotonic()
    matches_glob = glob_matcher(glob)
    # Only a glob anchored at the project root knows which directories can never hold a
    # match; one matched from the right (``*.py``) can be satisfied anywhere, so its walk
    # visits everything and ``_MAX_FILES_VISITED`` counts every file, glob or not.
    enters = glob_reaches_directory(glob.lstrip("/")) if glob.startswith("/") else None

    # Resolve once so per-file boundary checks compare against a real
    # canonical path (handles ``project_root`` itself being a symlink).
    try:
        project_real = project_root.resolve()
    except OSError:
        return SearchResult(matches=[], truncated=False, reason="", capped_files=[])

    # ADR-046: local repositories materialise as TOP-LEVEL symlinks under the
    # project root (→ ``/projects/...``). Those are the sanctioned escape
    # targets — files inside them resolve outside ``project_real`` and must
    # still pass the boundary check. Anything else that resolves outside
    # every allowed root stays rejected (symlink-escape guard intact).
    allowed_roots: list[Path] = [project_real]
    try:
        for entry in os.scandir(project_real):
            if entry.is_dir(follow_symlinks=True) and entry.is_symlink():
                try:
                    allowed_roots.append(Path(entry.path).resolve())
                except OSError:
                    continue
    except OSError:
        pass

    # ``followlinks=True`` walks the ADR-046 repo symlinks; the realpath
    # visited-set prunes symlink cycles and double-walks of a shared target.
    seen_real: set[str] = {str(project_real)}
    for dirpath, dirnames, filenames in os.walk(
        project_real, followlinks=True,
    ):
        # In-place mutation prunes the descent — ``os.walk`` will not
        # recurse into directories we drop here.
        pruned: list[str] = []
        here = os.path.relpath(dirpath, project_real).replace(os.sep, "/") if enters else "."
        for d in dirnames:
            if _is_skipped_dir_name(d):
                continue
            if enters is not None and not enters(d if here == "." else f"{here}/{d}"):
                continue
            real = os.path.realpath(os.path.join(dirpath, d))
            if real in seen_real:
                continue
            seen_real.add(real)
            pruned.append(d)
        dirnames[:] = pruned

        if time.monotonic() - started > _MAX_WALL_SECONDS:
            truncated = True
            reason = "max_walltime"
            break

        for fname in filenames:
            visited += 1
            if visited > _MAX_FILES_VISITED:
                truncated = True
                reason = "max_files"
                break
            if time.monotonic() - started > _MAX_WALL_SECONDS:
                truncated = True
                reason = "max_walltime"
                break

            file_path = Path(dirpath) / fname
            try:
                rel_path = file_path.relative_to(project_real).as_posix()
            except ValueError:
                # ``file_path`` is built under ``project_real`` so this
                # should not happen, but be defensive.
                continue
            if not matches_glob(rel_path):
                continue
            if _has_skipped_extension(file_path):
                continue

            # Symlink-escape guard: resolve the candidate file and
            # ensure it stays inside the project root or one of the
            # sanctioned ADR-046 local-repo targets.
            try:
                resolved = file_path.resolve()
            except OSError:
                continue
            if not any(
                resolved.is_relative_to(root) for root in allowed_roots
            ):
                continue
            if not resolved.is_file():
                continue

            try:
                size = resolved.stat().st_size
            except OSError:
                continue
            if size > _MAX_FILE_BYTES:
                continue
            if total_bytes + size > _MAX_TOTAL_BYTES_READ:
                truncated = True
                reason = "max_bytes"
                break

            if _looks_binary(resolved):
                continue

            try:
                text = resolved.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            total_bytes += size

            lines = text.splitlines()
            file_total = 0
            file_shown = 0
            for i, line in enumerate(lines):
                if (
                    i % _WALLTIME_CHECK_EVERY_LINES == 0
                    and time.monotonic() - started > _MAX_WALL_SECONDS
                ):
                    truncated = True
                    reason = "max_walltime"
                    break
                found = pattern.search(
                    line[:_MAX_SCAN_CHARS], timeout=_SEARCH_TIMEOUT_SECONDS,
                )
                if found is None:
                    continue
                file_total += 1
                if max_matches_per_file and file_shown >= max_matches_per_file:
                    # Keep counting so capped_files can report the real
                    # total, but do not consume the global limit.
                    continue
                if len(matches) >= limit:
                    truncated = True
                    reason = "limit"
                    break

                line_capped = _cap_line(line, found.start())
                context: list[str] = []
                if context_lines > 0:
                    cstart = max(0, i - context_lines)
                    cend = min(len(lines), i + context_lines + 1)
                    context = [
                        f"{j + 1}: "
                        + (
                            lines[j] if len(lines[j]) <= _MAX_LINE_CHARS
                            else lines[j][:_MAX_LINE_CHARS] + "…"
                        )
                        for j in range(cstart, cend)
                        if j != i
                    ]

                matches.append(Match(
                    file_path=rel_path,
                    line_number=i + 1,
                    line_content=line_capped,
                    context=context,
                ))
                file_shown += 1
            else:
                # File fully scanned — only then is file_total accurate
                # enough to report a per-file cap.
                if file_shown < file_total:
                    capped_files.append(FileCap(
                        file_path=rel_path,
                        total_matches=file_total,
                        shown_matches=file_shown,
                    ))

            if truncated:
                break

        if truncated:
            break

    matches.sort(key=lambda m: (m.file_path, m.line_number))
    capped_files.sort(key=lambda c: c.file_path)
    return SearchResult(
        matches=matches, truncated=truncated, reason=reason,
        capped_files=capped_files,
    )

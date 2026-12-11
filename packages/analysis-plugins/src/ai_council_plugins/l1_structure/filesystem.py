"""Filesystem scanner — creates File and Directory nodes for ALL project files.

Runs once before language-specific L1 plugins.  Creates the base graph
structure so that knowledge entries, conventions, and context hooks can
reach every file in the repository — not just code files parsed by
tree-sitter.

Language-specific plugins (python.py, typescript.py, php.py) then add
richer semantic nodes (Module, Package, Class, etc.) on top of this
foundation.  They also create File nodes for their files; graph-service
MERGE ensures no duplicates.
"""

from __future__ import annotations

import contextlib
import logging
from pathlib import Path

from ai_council_shared.file_discovery import detect_repo_dirs, is_parsed_extension, walk_all_files
from ai_council_shared.requirements import MARKED_EXTENSIONS, MARKS_UNREADABLE, markers_in

from ai_council_plugins.ast_fingerprint_stamp import span_fingerprint
from ai_council_plugins.context import AnalysisResult, EdgeData, Language, NodeData

logger = logging.getLogger(__name__)

# Common binary extensions to skip content-related properties.
_BINARY_EXTENSIONS: frozenset[str] = frozenset({
    ".png", ".jpg", ".jpeg", ".gif", ".bmp", ".ico", ".svg", ".webp",
    ".woff", ".woff2", ".ttf", ".eot", ".otf",
    ".zip", ".gz", ".tar", ".bz2", ".xz", ".7z", ".rar",
    ".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx",
    ".exe", ".dll", ".so", ".dylib", ".o", ".a",
    ".pyc", ".pyo", ".class", ".jar", ".war",
    ".db", ".sqlite", ".sqlite3",
    ".mp3", ".mp4", ".avi", ".mov", ".wav", ".flac",
})


def scan_filesystem(
    project_id: str,
    project_path: Path,
) -> AnalysisResult:
    """Create File and Directory nodes with CONTAINS edges for every project file."""
    all_files = walk_all_files(project_path)
    logger.info("[%s] Filesystem scan: %d files found", project_id, len(all_files))
    return _build_inventory(
        project_id, project_path, all_files, materialize_empty_repos=True,
    )


def scan_file(
    project_id: str,
    project_path: Path,
    relative_path: str,
) -> AnalysisResult:
    """Inventory nodes for ONE file — the per-file form of :func:`scan_filesystem`.

    Incremental analysis is triggered per edited file and cannot re-walk the
    tree, but the file it carries must land in the graph exactly where a full
    scan would have put it: same FQN, same properties, same ancestor
    ``Directory`` chain. Sharing the builder with the full scan is what makes
    that identity hold — a second, parallel implementation is how the two
    graphs would drift apart.

    Caller is responsible for excluding ignored paths (see
    :func:`ai_council_shared.file_discovery.is_ignored`); the full scan gets
    that for free from the walk.
    """
    return _build_inventory(
        project_id,
        project_path,
        [project_path / relative_path],
        materialize_empty_repos=False,
    )


def _build_inventory(
    project_id: str,
    project_path: Path,
    files: list[Path],
    *,
    materialize_empty_repos: bool,
) -> AnalysisResult:
    """Build File + Directory nodes and CONTAINS edges for *files*."""
    # Shared with the orphan purge, which deletes every ``Directory`` node
    # this scan would not create — keep both sides on the same helper.
    repo_dirs = detect_repo_dirs(project_path)

    nodes: list[NodeData] = []
    edges: list[EdgeData] = []
    # Every project gets a synthetic root Directory so the tree always
    # has a single anchor — without it, top-level files have nowhere
    # to attach (Path(".") is skipped as a "real" parent) and the
    # graph-service tree query returns no roots for repos whose files
    # all sit at the project root (e.g. a docs-only repo with two
    # `.txt` files at the top level). The FQN uses ``.`` as a sentinel
    # since it's the relative path of the project root itself.
    seen_dirs: set[str] = {"."}
    # Display name "/" reads naturally as "the project root" — a literal
    # "." (the relative-path placeholder) looks like junk in the tree,
    # and we can't use ``project_path.name`` either because for forge
    # clones it's the project's UUID rather than a human label.
    nodes.append(NodeData(
        fqn=f"{project_id}::directory/.",
        label="Directory",
        properties={"path": ".", "name": "/"},
    ))

    for file_path in files:
        _process_file(file_path, project_id, project_path, nodes, edges, seen_dirs)

    # ADR-046: a just-cloned empty repository has no walkable files, so its
    # directory never enters ``seen_dirs`` — materialise it explicitly so the
    # tree still shows the repo under the project root. Only a full scan may
    # do this: a per-file inventory must not speak for repositories it never
    # looked at.
    if materialize_empty_repos:
        for repo_name in sorted(repo_dirs - seen_dirs):
            seen_dirs.add(repo_name)
            nodes.append(NodeData(
                fqn=f"{project_id}::directory/{repo_name}",
                label="Directory",
                properties={"path": repo_name, "name": repo_name},
            ))

    _add_directory_edges(seen_dirs, project_id, edges)

    # ADR-046: mark top-level repository directories. The property (not a
    # separate label — node identity is single-label) drives the Repository
    # node type surfaced by graph-service ``node_type_expr`` consumers
    # (tree, breadcrumb, search).
    if repo_dirs:
        for node in nodes:
            if (
                node.label == "Directory"
                and node.properties.get("path") in repo_dirs
            ):
                node.properties["is_repository"] = True

    logger.info(
        "[%s] Filesystem scan complete: %d file nodes, %d directory nodes, %d edges",
        project_id, len(files), len(seen_dirs), len(edges),
    )
    return AnalysisResult(
        layer="L0_filesystem",
        language=Language.PYTHON,  # placeholder; language-agnostic
        nodes=nodes,
        edges=edges,
        metadata={"total_files": len(files), "total_dirs": len(seen_dirs)},
    )


def _process_file(
    file_path: Path,
    project_id: str,
    project_path: Path,
    nodes: list[NodeData],
    edges: list[EdgeData],
    seen_dirs: set[str],
) -> None:
    """Create File node, collect parent directories, and add CONTAINS edge."""
    rel_path = file_path.relative_to(project_path)
    rel_str = str(rel_path)
    file_fqn = f"{project_id}::file/{rel_str}"

    props = _build_file_properties(file_path, rel_str)
    nodes.append(NodeData(fqn=file_fqn, label="File", properties=props))

    _collect_parent_dirs(rel_path, project_id, nodes, seen_dirs)

    # Attach the file to its parent directory. Top-level files belong
    # to the synthetic project-root Directory (FQN ::directory/.) so
    # the tree always has a single root anchor — without this, a repo
    # whose files all sit at the top would surface as a forest of
    # orphan File nodes (no incoming CONTAINS) and the tree query
    # would return zero roots.
    parent_rel = rel_path.parent
    parent_key = "." if parent_rel == Path(".") else str(parent_rel)
    edges.append(EdgeData(
        source_fqn=f"{project_id}::directory/{parent_key}",
        target_fqn=file_fqn,
        edge_type="CONTAINS",
    ))


def _build_file_properties(
    file_path: Path, rel_str: str,
) -> dict[str, object]:
    """Build property dict for a File node: LOC for text files, the requirements its tests name, and
    the fingerprint of the content of a file no parser reads.

    ``requirement_refs`` (KC-2.13) has three answers, because the coverage read must tell "holds no
    marks" from "nobody looked" — a file stored before marks were read carries no value at all:

    * a file of a kind a mark can live in (``MARKED_EXTENSIONS``) carries its marks, ``[]`` when it
      holds none. Marks are ASCII, so they are read through a lossy decode: a test file in cp1251
      still names its requirement, though its LOC stays unknown as before;
    * such a file that could not be read carries ``MARKS_UNREADABLE``;
    * any other file is not asked: ``None``, named rather than omitted, so the store REMOVES a value a
      previous scan wrote (an omitted key keeps it in a ``SET n += props`` merge).

    ``content_fingerprint`` (R-KR-56) is what a knowledge entry about a script, a compose file, a
    config or a document is measured against: such a file has no symbols, so no `ast_fingerprint`
    can move when it changes. It is the symbol's rule over the whole file (`span_fingerprint`), and
    only for a kind no parser reads — a parsed file's code is measured per symbol, and a file-wide
    fingerprint there would ask about one function's entry on every edit of its neighbours. A
    binary, an unreadable or an empty file, and every parsed one, carry ``None``: not measured, and
    named so the store removes a value an earlier scan wrote.

    ``file_fingerprint`` (R-KR-55) is the same rule over the text of EVERY file, parsed or not: it is
    how the line's graph says a file changed — an entry written over uncommitted work loses its mark
    when the line's copy of the file it was about moved since. It is not a review measure, so a parsed
    file carries it without asking about its neighbours' entries. Binary, unreadable and empty files
    carry ``None``.

    Read here because this builder is the one both the full scan and the per-file scan take, and the
    bytes are already read for LOC.
    """
    ext = file_path.suffix.lower()
    markable = ext in MARKED_EXTENSIONS
    props: dict[str, object] = {
        "path": rel_str,
        "name": file_path.name,
        "extension": ext,
        "requirement_refs": MARKS_UNREADABLE if markable else None,
        "content_fingerprint": None,
        "file_fingerprint": None,
    }
    if ext in _BINARY_EXTENSIONS:
        return props
    try:
        raw = file_path.read_bytes()
    except OSError:
        return props
    lines = raw.splitlines()
    props["file_fingerprint"] = span_fingerprint(lines, 1, len(lines))
    if not is_parsed_extension(ext):
        props["content_fingerprint"] = props["file_fingerprint"]
    with contextlib.suppress(UnicodeDecodeError):
        props["loc"] = len(raw.decode("utf-8").splitlines())
    if markable:
        marks = markers_in(rel_str, raw.decode("utf-8", errors="replace"))
        props["requirement_refs"] = [{"id": m.id, "test": m.test, "line": m.line} for m in marks]
    return props


def _collect_parent_dirs(
    rel_path: Path,
    project_id: str,
    nodes: list[NodeData],
    seen_dirs: set[str],
) -> None:
    """Register all parent directories of a file path as Directory nodes."""
    for parent in rel_path.parents:
        if parent == Path("."):
            continue
        dir_key = str(parent)
        if dir_key not in seen_dirs:
            seen_dirs.add(dir_key)
            dir_fqn = f"{project_id}::directory/{dir_key}"
            nodes.append(NodeData(
                fqn=dir_fqn,
                label="Directory",
                properties={"path": dir_key, "name": Path(dir_key).name},
            ))


def _add_directory_edges(
    seen_dirs: set[str],
    project_id: str,
    edges: list[EdgeData],
) -> None:
    """Add Directory -> Directory CONTAINS edges (parent -> child).

    Every non-root directory gets connected to its parent. The synthetic
    project-root directory (path = ``.``) is always present in
    ``seen_dirs`` thanks to ``scan_filesystem``'s init, so top-level
    subdirectories anchor onto it just like top-level files do — the
    whole tree resolves to a single root.
    """
    for dir_key in sorted(seen_dirs):
        if dir_key == ".":
            continue  # the root has no parent
        parent_key = str(Path(dir_key).parent)
        if parent_key in seen_dirs:
            edges.append(EdgeData(
                source_fqn=f"{project_id}::directory/{parent_key}",
                target_fqn=f"{project_id}::directory/{dir_key}",
                edge_type="CONTAINS",
            ))

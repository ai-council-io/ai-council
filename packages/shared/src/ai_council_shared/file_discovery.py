"""Source file discovery with .gitignore support.

Shared utility used by parser-service and analysis-plugins
to collect source files while respecting .gitignore rules.
"""

from __future__ import annotations

import os
import re
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

import pathspec

from ai_council_shared.scan_exclusions import build_exclusion_spec, is_excluded

if TYPE_CHECKING:
    from collections.abc import Iterable

# Directories always skipped regardless of .gitignore
ALWAYS_SKIP: frozenset[str] = frozenset({
    ".git", ".svn", ".hg", ".claude",
})

# Mapping: language name -> file extensions that unambiguously belong to it.
# Used by detect_languages() and collect_files() in the analysis runner.
# Ambiguous extensions (shared between languages) live in AMBIGUOUS_EXTENSIONS
# and are resolved per-project, never listed here.
LANGUAGE_EXTENSIONS: dict[str, list[str]] = {
    "python": [".py"],
    "typescript": [".ts", ".tsx"],
    "javascript": [".js", ".jsx"],
    "php": [".php"],
    "csharp": [".cs"],
    "cpp": [".cpp", ".cc", ".cxx", ".c++", ".hpp", ".hh", ".hxx"],
    "c": [".c"],
    "java": [".java"],
    # ``.kt`` is Kotlin source; ``.kts`` (Gradle build scripts) is deliberately
    # excluded so ``build.gradle.kts`` is not parsed as a source module.
    "kotlin": [".kt"],
    "rust": [".rs"],
}

# Extensions that can belong to more than one language and must be resolved
# per-project by resolve_ambiguous_language().  The tuple is a preference
# order: the first candidate whose unambiguous sources are present wins; when
# none are present (e.g. a header-only repo) the FIRST candidate is the default.
#   ".h" -> C++ when any C++ source exists, C when only C sources exist, and
#   C++ by default when neither is present (header-only repo).
# The C++ tree-sitter grammar is a SUPERSET of C, so routing a C header to the
# C++ plugin parses safely, while routing a C++ header to the C plugin would
# fail on classes/templates — hence C++ is the safe default.
AMBIGUOUS_EXTENSIONS: dict[str, tuple[str, ...]] = {
    ".h": ("cpp", "c"),
}

# Reverse mapping: extension -> language name (built from LANGUAGE_EXTENSIONS).
_EXT_TO_LANGUAGE: dict[str, str] = {
    ext: lang
    for lang, exts in LANGUAGE_EXTENSIONS.items()
    for ext in exts
}

def is_parsed_extension(ext: str) -> bool:
    """Whether the analysis parses a file with this extension into code nodes (modules, classes,
    functions) — one answer for every reader of that question.

    A parsed file's code is measured per symbol (`ast_fingerprint`, ADR-195); a file of any other
    kind — a script, a compose file, a config, a document, a language with no parser — is measured
    as a whole (`content_fingerprint`, R-KR-56). An ambiguous extension (``.h``) is parsed whichever
    language it resolves to.
    """
    suffix = ext.lower()
    return suffix in _EXT_TO_LANGUAGE or suffix in AMBIGUOUS_EXTENSIONS


# A suffix whose tree-sitter grammar is not its language's name. `.tsx` is TypeScript WITH JSX: the
# plain `typescript` grammar reads `<Button …>` as a type assertion and recovers into fragments — on
# Keycloak 624 of 627 `.tsx` files did not parse (2026-09-23). The JavaScript grammar has JSX.
_GRAMMAR_BY_SUFFIX: dict[str, str] = {".tsx": "tsx"}


def tree_sitter_grammar(suffix: str, language: str) -> str:
    """The tree-sitter grammar that parses a `language` file with this suffix: the language's own
    name, except where one language needs two grammars. Every parser in the repository asks here."""
    return _GRAMMAR_BY_SUFFIX.get(suffix.lower(), language)


def resolve_ambiguous_language(ext: str, present: set[str]) -> str | None:
    """Resolve which language owns an ambiguous extension for a project.

    Args:
        ext: The ambiguous extension (e.g. ".h").
        present: Languages detected via their unambiguous extensions.

    Returns:
        The owning language name, or None if ``ext`` is not ambiguous.
    """
    candidates = AMBIGUOUS_EXTENSIONS.get(ext)
    if not candidates:
        return None
    for cand in candidates:
        if cand in present:
            return cand
    # Neither language's unambiguous sources present (e.g. header-only repo):
    # fall back to the first/most-capable candidate (C++ is a superset of C).
    return candidates[0]


def resolve_language_extensions(root: Path) -> dict[str, list[str]]:
    """Per-language extension map for *this* project, with ambiguous
    extensions assigned to exactly one language.

    Mirrors ``detect_languages`` resolution so ``collect_files`` parses each
    ambiguous file (e.g. a ``.h`` header) with a single language plugin and
    never produces duplicate nodes under conflicting FQN layers.
    """
    present = set(detect_languages(root))
    ext_map = {lang: list(exts) for lang, exts in LANGUAGE_EXTENSIONS.items()}
    for ext in AMBIGUOUS_EXTENSIONS:
        owner = resolve_ambiguous_language(ext, present)
        if owner:
            ext_map.setdefault(owner, []).append(ext)
    return ext_map


SMELLIGNORE_FILE = ".smellignore"


def load_gitignore(directory: Path) -> pathspec.PathSpec | None:
    """Load .gitignore from a directory, return None if absent."""
    gi = directory / ".gitignore"
    try:
        if gi.is_file():
            return pathspec.PathSpec.from_lines(
                "gitignore", gi.read_text().splitlines(),
            )
    except Exception:  # noqa: BLE001 — unreadable dir/file degrades to "no spec"
        return None
    return None


def load_smellignore(directory: Path) -> pathspec.PathSpec | None:
    """Load .smellignore from a directory, return None if absent.

    .smellignore uses .gitignore syntax to suppress analysis findings
    (smells, quality issues) for matching paths.  Unlike .gitignore,
    files are still parsed and analysed — only findings are suppressed.
    """
    si = directory / SMELLIGNORE_FILE
    try:
        if si.is_file():
            return pathspec.PathSpec.from_lines(
                "gitignore", si.read_text().splitlines(),
            )
    except Exception:  # noqa: BLE001 — unreadable dir/file degrades to "no spec"
        return None
    return None


# One .gitignore/.smellignore in effect at some directory: ``base`` is the
# root-relative posix path of the directory holding the file ("" = the walk
# root). Matching is done against the path RELATIVE TO ``base`` — that is the
# actual gitignore semantic (anchored patterns like ``/dist`` anchor to the
# file's own directory, not the walk root). Under ADR-046 the walk root is a
# container of repository subdirectories, so each repo's ignore files apply
# repo-relatively by construction.
_SpecEntry = tuple[str, pathspec.PathSpec]


def _rel_to_base(rel: str, base: str) -> str | None:
    """Path relative to a spec's base dir, or ``None`` when outside it."""
    if not base:
        return rel
    prefix = base + "/"
    if rel.startswith(prefix):
        return rel[len(prefix):]
    return None


def _matches_any(rel: str, specs: list[_SpecEntry], *, is_dir: bool) -> bool:
    probe = rel + "/" if is_dir else rel
    for base, spec in specs:
        scoped = _rel_to_base(probe, base)
        if scoped is not None and spec.match_file(scoped):
            return True
    return False


def _walk_files(root: Path, suffix: str | None) -> list[Path]:
    """Shared walk core: respects per-directory .gitignore (base-relative
    matching) and follows directory SYMLINKS with cycle protection.

    Symlinked directories are followed because ADR-046 materialises local
    repositories as symlinks under the project root; a ``realpath`` visited
    set guards against symlink cycles and double-indexing two links to the
    same tree. ``suffix=None`` collects every file.
    """
    results: list[Path] = []
    root_spec = load_gitignore(root)
    visited: set[str] = {os.path.realpath(root)}
    stack: list[tuple[Path, list[_SpecEntry]]] = [
        (root, [("", root_spec)] if root_spec else [])
    ]

    while stack:
        current, specs = stack.pop()

        try:
            entries = sorted(os.scandir(current), key=lambda e: e.name)
        except (PermissionError, OSError):
            continue

        dirs: list[os.DirEntry[str]] = []
        for entry in entries:
            rel = os.path.relpath(entry.path, root)

            try:
                is_dir = entry.is_dir(follow_symlinks=True)
                is_file = entry.is_file(follow_symlinks=False)
            except OSError:
                continue  # dangling symlink or race — skip
            if is_dir:
                if entry.name in ALWAYS_SKIP:
                    continue
                if _matches_any(rel, specs, is_dir=True):
                    continue
                if entry.is_symlink():
                    real = os.path.realpath(entry.path)
                    if real in visited:
                        continue
                    visited.add(real)
                dirs.append(entry)
            elif is_file:
                if suffix is not None and not entry.name.endswith(suffix):
                    continue
                if not _matches_any(rel, specs, is_dir=False):
                    results.append(Path(entry.path))

        for d in dirs:
            child_path = Path(d.path)
            child_spec = load_gitignore(child_path)
            child_rel = os.path.relpath(d.path, root)
            child_specs = (
                specs + [(child_rel, child_spec)] if child_spec else specs
            )
            stack.append((child_path, child_specs))

    results.sort()
    return results


def walk_source_files(root: Path, suffix: str) -> list[Path]:
    """Walk directory tree respecting .gitignore at every level.

    Each directory's .gitignore is loaded and applied to its own subtree
    (base-relative — anchored patterns anchor to the .gitignore's directory,
    matching real gitignore semantics). Directory symlinks (ADR-046 local
    repos) are followed with cycle protection.

    Args:
        root: Project root directory.
        suffix: File extension to collect (e.g. ".py").

    Returns:
        Sorted list of matching file paths.
    """
    return _walk_files(root, suffix)


def walk_all_files(root: Path) -> list[Path]:
    """Walk directory tree collecting ALL files, respecting .gitignore.

    Unlike ``walk_source_files``, this collects every file regardless of
    extension.  Used by the filesystem scanner to populate the base File
    and Directory graph structure.

    Args:
        root: Project root directory.

    Returns:
        Sorted list of all file paths.
    """
    return _walk_files(root, None)


def is_ignored(root: Path, rel_path: str) -> bool:
    """Would the walk exclude *rel_path*? The single-path form of the walk.

    Incremental analysis is triggered per edited file and never re-walks the
    tree, so it has no other way to ask whether that file belongs to the
    project at all. Answering with the same rules the walk uses — ALWAYS_SKIP
    directories plus per-directory ``.gitignore``, matched base-relatively —
    is what keeps the incrementally-built graph identical to the one a full
    analysis would produce.

    The path need not exist: a deleted file must still be classifiable, since
    deletions arrive through the same trigger.

    Args:
        root: Project root directory (the walk root).
        rel_path: Path relative to *root*.

    Returns:
        True when the walk would skip this path.
    """
    parts = PurePosixPath(rel_path.replace(os.sep, "/")).parts
    if not parts:
        return False

    # The walk collects entries with ``is_file(follow_symlinks=False)``, so a
    # symlink pointing at a file is not inventoried (only symlinked DIRECTORIES
    # are followed — ADR-046 materialises local repos that way). Saying "not
    # ignored" here would let the incremental path create a :File node that the
    # next orphan purge deletes, so the two sides must agree.
    target = root / PurePosixPath(*parts)
    if target.is_symlink() and not target.is_dir():
        return True

    specs: list[_SpecEntry] = []
    root_spec = load_gitignore(root)
    if root_spec:
        specs.append(("", root_spec))

    current = root
    ancestors: list[str] = []
    for part in parts[:-1]:
        if part in ALWAYS_SKIP:
            return True
        ancestors.append(part)
        rel = "/".join(ancestors)
        if _matches_any(rel, specs, is_dir=True):
            return True
        current = current / part
        spec = load_gitignore(current)
        if spec:
            specs.append((rel, spec))

    return _matches_any("/".join([*ancestors, parts[-1]]), specs, is_dir=False)


# Relative path of the project root itself — the sentinel the L1 filesystem
# scan uses for the synthetic root ``Directory`` node.
PROJECT_ROOT_PATH = "."


def detect_repo_dirs(root: Path) -> set[str]:
    """Top-level directories that are git repositories (ADR-046).

    Under the multi-repo layout the project root is a container and each
    repository is a direct subdirectory (clone or symlink to a live local
    tree) with a ``.git`` inside. Only TOP-LEVEL entries qualify — a
    vendored nested repo deeper in a tree is not a project repository.
    Detection is filesystem-derived (``.git`` presence, resolved through
    symlinks) so callers need no state-service metadata.

    Shared by the L1 filesystem scan (which marks these directories with
    ``is_repository``) and the orphan purge (which must not delete a
    freshly-cloned, still-empty repository directory).
    """
    repos: set[str] = set()
    try:
        entries = list(root.iterdir())
    except OSError:
        return repos
    for entry in entries:
        try:
            if entry.is_dir() and (entry / ".git").exists():
                repos.add(entry.name)
        except OSError:
            continue
    return repos


def derive_directory_paths(
    relative_file_paths: Iterable[str],
    repo_dirs: Iterable[str] = (),
) -> set[str]:
    """The exact set of ``Directory`` paths the L1 filesystem scan creates.

    This is the authoritative directory truth, and the two producers of it
    MUST agree — the L1 scan writes ``Directory`` nodes for this set, and
    the orphan purge deletes every ``Directory`` node outside it. Keeping
    the derivation in one function is what makes that invariant hold.

    The set is the union of:

    * the synthetic project root (``.``), which always exists;
    * every ancestor directory of every walked file;
    * every top-level repository directory, even one with no walkable
      files at all (a just-cloned empty repo still shows in the tree).

    Args:
        relative_file_paths: Project-root-relative paths of every walked file.
        repo_dirs: Top-level repository directory names (see
            :func:`detect_repo_dirs`).

    Returns:
        Project-root-relative directory paths, including ``.``.
    """
    dirs: set[str] = {PROJECT_ROOT_PATH}
    for rel in relative_file_paths:
        # ``Path.parents`` (not PurePosixPath) mirrors the L1 scan exactly —
        # both sides must produce byte-identical keys or the purge would
        # delete directories the scan just created.
        for parent in Path(rel).parents:
            key = str(parent)
            if key == PROJECT_ROOT_PATH:
                continue
            dirs.add(key)
    dirs.update(repo_dirs)
    return dirs


class SmellIgnoreSet:
    """The project's effective smell suppression — files plus settings (ADR-046).

    Combines the root-level .smellignore (base "") with each top-level
    repository directory's .smellignore (base = repo name), and with the
    per-project ``smell_exclusions`` setting applied at every one of those
    bases. ``match_file`` takes a ROOT-relative path (as stored in the graph)
    and applies each spec against the path relative to that spec's base — so a
    repo's patterns are written repo-relative, exactly like its .gitignore.
    """

    def __init__(self, specs: list[_SpecEntry]) -> None:
        self._specs = specs

    @classmethod
    def from_patterns(
        cls,
        patterns: Iterable[str],
        bases: Iterable[str] = (),
    ) -> SmellIgnoreSet | None:
        """Build a matcher from canonical patterns alone; ``None`` when empty.

        The patterns always apply at the project root (base ""); ``bases`` adds
        the scan units they must ALSO resolve against. Under ADR-046 the graph
        stores ``<repo>/<rel>`` paths while the operator types the pattern
        repo-relative ("tests/reference"), so without the per-repo bases an
        anchored pattern would resolve against the container root and match
        nothing at all.

        Use this where there is no tree to read (e.g. the external-findings
        pull, which knows only its scan unit's name); with a real project root
        prefer :func:`load_smellignore_set`, which also picks up the files.
        """
        spec = build_exclusion_spec(patterns)
        if spec is None:
            return None
        seen: set[str] = set()
        specs: list[_SpecEntry] = []
        for base in ("", *bases):
            if base in seen:
                continue
            seen.add(base)
            specs.append((base, spec))
        return cls(specs)

    def merged_with(self, other: SmellIgnoreSet | None) -> SmellIgnoreSet:
        """This set plus *other*'s specs — a path either side suppresses."""
        if other is None:
            return self
        return SmellIgnoreSet([*self._specs, *other._specs])

    def match_file(self, rel_path: str) -> bool:
        return _matches_any(rel_path, self._specs, is_dir=False)


def load_smellignore_set(
    root: Path,
    settings_patterns: Iterable[str] = (),
) -> SmellIgnoreSet | None:
    """The project's effective smell suppression; ``None`` when nothing is set.

    Two sources, unioned — neither disables the other:

    * ``.smellignore`` files, root-level plus one per top-level repository
      directory. Directory symlinks (ADR-046 local repos) are included — their
      target's file is read through the link.
    * ``settings_patterns`` — the canonical patterns of the per-project
      ``smell_exclusions`` setting (see
      :func:`ai_council_shared.smell_exclusions.parse_smell_exclusions`),
      resolved at the root AND at every top-level repository directory.
    """
    specs: list[_SpecEntry] = []
    root_spec = load_smellignore(root)
    if root_spec is not None:
        specs.append(("", root_spec))
    try:
        entries = sorted(os.scandir(root), key=lambda e: e.name)
    except (PermissionError, OSError, FileNotFoundError):
        entries = []
    for entry in entries:
        try:
            if not entry.is_dir(follow_symlinks=True):
                continue
        except OSError:
            continue
        if entry.name in ALWAYS_SKIP:
            continue
        sub_spec = load_smellignore(Path(entry.path))
        if sub_spec is not None:
            specs.append((entry.name, sub_spec))
    from_files = SmellIgnoreSet(specs) if specs else None
    from_settings = SmellIgnoreSet.from_patterns(
        settings_patterns, bases=sorted(detect_repo_dirs(root)),
    )
    if from_settings is None:
        return from_files
    return from_settings.merged_with(from_files)


def detect_languages(root: Path) -> list[str]:
    """Detect supported programming languages present in a project directory.

    Walks the directory tree (respecting .gitignore) and identifies languages
    based on file extensions. Only returns languages that AI Council can
    actually analyze (those listed in LANGUAGE_EXTENSIONS, plus ambiguous
    extensions resolved against the languages already found).

    Uses the ``_EXT_TO_LANGUAGE`` dispatch table for O(1) extension lookups.
    Ambiguous extensions (e.g. ``.h``) are resolved after the full walk via
    ``resolve_ambiguous_language`` so the decision sees every unambiguous
    source first.

    Args:
        root: Project root directory.

    Returns:
        Sorted list of detected language names (e.g. ["python", "typescript"]).
    """
    found: set[str] = set()
    ambiguous_seen: set[str] = set()

    for file_path in walk_all_files(root):
        _, ext = os.path.splitext(file_path.name)
        lang = _EXT_TO_LANGUAGE.get(ext)
        if lang:
            found.add(lang)
        elif ext in AMBIGUOUS_EXTENSIONS:
            ambiguous_seen.add(ext)

    for ext in ambiguous_seen:
        owner = resolve_ambiguous_language(ext, found)
        if owner:
            found.add(owner)

    return sorted(found)


#: A classic, non-SDK-style .NET Framework project (``<TargetFrameworkVersion>``
#: instead of ``<TargetFramework>``) — only builds with full MSBuild on Windows.
_CLASSIC_FRAMEWORK_RE = re.compile(r"<TargetFrameworkVersion>", re.IGNORECASE)
#: WPF / WinForms — drag in Windows-only assemblies; need a Windows build host.
_WINDOWS_DESKTOP_PROP_RE = re.compile(
    r"<(?:UseWPF|UseWindowsForms)>\s*true\s*</", re.IGNORECASE)
#: SDK-style ``<TargetFramework(s)>`` value(s) — read so individual TFMs can be
#: classified (``net48`` / ``net8.0-windows`` need Windows; ``net8.0`` does not).
_TFM_RE = re.compile(
    r"<TargetFrameworks?>([^<]+)</TargetFrameworks?>", re.IGNORECASE)
#: .NET project file extensions (C# + VB.NET — both Roslyn, both build-required).
_DOTNET_PROJECT_SUFFIXES = frozenset({".csproj", ".vbproj"})


def _tfm_needs_windows(tfm: str) -> bool:
    """True for a target framework moniker that only builds on Windows.

    ``net4x`` (classic .NET Framework: net40…net481) and any ``net*-windows``
    (WPF/WinForms desktop) need a Windows toolchain; ``net8.0`` / ``netstandard``
    build on the cross-platform SDK.
    """
    t = tfm.strip().lower()
    return t.startswith("net4") or "-windows" in t


def _csproj_needs_windows(text: str) -> bool:
    """Whether a project file requires a Windows build host (see profile docs)."""
    if _CLASSIC_FRAMEWORK_RE.search(text) or _WINDOWS_DESKTOP_PROP_RE.search(text):
        return True
    return any(
        _tfm_needs_windows(tfm)
        for match in _TFM_RE.finditer(text)
        for tfm in match.group(1).split(";")
    )


def detect_csharp_build_profile(
    root: Path, exclusions: Iterable[str] | None = None,
) -> str:
    """Classify a C# tree's build needs: ``"framework"`` | ``"core"`` | ``""``.

    SonarQube C# analysis is Roslyn-based — it needs a successful BUILD. Where
    that build can run depends on the project's targets:

    * ``"framework"`` — at least one project needs a **Windows** build host:
      classic non-SDK .NET Framework (``<TargetFrameworkVersion>``), a ``net4x``
      TFM, a ``net*-windows`` TFM, or WPF/WinForms (``<UseWPF>``/
      ``<UseWindowsForms>``). The cross-platform .NET SDK on Linux cannot build
      these — route to the Windows ``dotnet-fw`` scan flavor.
    * ``"core"`` — C# projects found, all cross-platform SDK-style (``net8.0``,
      ``netstandard`` …) → the Linux ``dotnet`` flavor builds them.
    * ``""`` — no ``.csproj``/``.vbproj`` to classify, so there is nothing for a
      Roslyn build to compile and the caller routes to the source-text flavor.

    ``exclusions`` (the per-project scan globs, ADR-040 §6.7) hide project files
    from BOTH the analyzer and the build: a repo whose only C# sits under an
    excluded path (reference fixtures, a vendored tree) yields ``""`` — we never
    build what we do not analyze.

    Conservative: ANY Windows-needing project promotes the whole repo to
    ``"framework"`` (a mixed solution's build needs Windows, and the Windows
    MSBuild builds the cross-platform projects too).

    Only the project files' first few KB are read (TFM/desktop props live in the
    leading ``<PropertyGroup>``), so this stays cheap on large trees.
    """
    spec = build_exclusion_spec(exclusions or [])
    found = False
    for file_path in walk_all_files(root):
        if file_path.suffix.lower() not in _DOTNET_PROJECT_SUFFIXES:
            continue
        rel = file_path.relative_to(root).as_posix()
        if is_excluded(rel, spec):
            continue
        found = True
        try:
            text = file_path.read_text(encoding="utf-8", errors="ignore")[:8192]
        except OSError:
            continue
        if _csproj_needs_windows(text):
            return "framework"
    return "core" if found else ""

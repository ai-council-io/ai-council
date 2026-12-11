"""Technology stack detector — scans project config files and markers."""

from __future__ import annotations

import fnmatch
import json
import logging
from pathlib import Path

from ai_council_shared.file_discovery import walk_all_files
from ai_council_shared.testness import is_test_path

from ai_council_plugins.context import AnalysisResult, EdgeData, Language, NodeData

from .config_parsers import (
    parse_gemfile,
    parse_requirements_txt,
    read_json,
    read_toml,
    read_yaml,
    resolve_json_path,
)
from .registry import DETECTORS, ConfigFileRule, TechDetector

logger = logging.getLogger(__name__)

# Confidence levels for different evidence types.
CONFIDENCE_CONFIG = 0.9
CONFIDENCE_FILE_PATTERN = 0.7


def detect_technology_stack(
    project_path: Path,
    project_id: str,
) -> AnalysisResult:
    """Detect project technology stack from config files and file patterns.

    Scans manifest files (package.json, pyproject.toml, composer.json, etc.)
    and checks for marker files to identify frameworks, databases, ORMs,
    build tools, platforms, and other technologies. Manifests are searched
    across the WHOLE repository tree (gitignore-respected), so monorepo
    workspace members (packages/*/, services/*/, ui/, infrastructure/)
    contribute to the stack — not just the project root.

    Returns:
        AnalysisResult with Technology NodeData items and USES_TECHNOLOGY edges.
    """
    project_path = Path(project_path)
    index = _ManifestIndex(project_path)
    config_cache = _ConfigCache(project_path)
    nodes, edges, detected_names = _run_all_detectors(
        index, project_id, config_cache,
    )
    logger.info(
        "[%s] L0 stack detection: %d technologies detected: %s",
        project_id, len(nodes),
        ", ".join(sorted(detected_names)) or "(none)",
    )
    return AnalysisResult(
        layer="L0_stack",
        language=Language.PYTHON,  # placeholder — stack detection is language-agnostic
        nodes=nodes,
        edges=edges,
        metadata={"detected_technologies": sorted(detected_names)},
    )


def _run_all_detectors(
    index: _ManifestIndex,
    project_id: str,
    config_cache: _ConfigCache,
) -> tuple[list[NodeData], list[EdgeData], set[str]]:
    """Run every registered detector and collect results."""
    nodes: list[NodeData] = []
    edges: list[EdgeData] = []
    detected_names: set[str] = set()
    for detector in DETECTORS:
        result = _check_detector(detector, index, config_cache)
        if result is None:
            continue
        confidence, version, evidence = result
        detected_names.add(detector.name)
        node, edge = _build_technology_node_edge(
            detector, project_id, confidence, version, evidence,
        )
        nodes.append(node)
        edges.append(edge)
    return nodes, edges, detected_names


def _build_technology_node_edge(
    detector: TechDetector,
    project_id: str,
    confidence: float,
    version: str,
    evidence: dict[str, str],
) -> tuple[NodeData, EdgeData]:
    """Create a Technology node and its USES_TECHNOLOGY edge."""
    fqn = f"{project_id}::technology/{detector.category}/{detector.name}"
    node = NodeData(
        fqn=fqn,
        label="Technology",
        properties={
            "name": detector.name,
            "display_name": detector.display_name,
            "category": detector.category,
            "version": version,
            "confidence": confidence,
            "evidence": json.dumps(evidence),
            "project_id": project_id,
        },
    )
    edge = EdgeData(
        source_fqn=f"{project_id}::project/{project_id}",
        target_fqn=fqn,
        edge_type="USES_TECHNOLOGY",
    )
    return node, edge


def _check_detector(
    detector: TechDetector,
    index: _ManifestIndex,
    config_cache: _ConfigCache,
) -> tuple[float, str, dict[str, str]] | None:
    """Check a single detector against the project.

    Returns:
        (confidence, version, evidence_dict) if detected, else None.
    """
    result = _check_config_rules(detector, index, config_cache)
    if result is not None:
        return result
    return _check_file_patterns(detector, index)


def _check_config_rules(
    detector: TechDetector,
    index: _ManifestIndex,
    config_cache: _ConfigCache,
) -> tuple[float, str, dict[str, str]] | None:
    """Phase 1: try config file rules (higher confidence).

    Every manifest in the tree matching ``rule.file`` (exact name or
    glob) is a candidate, shallowest-first — the first hit wins.
    """
    for rule in detector.config_rules:
        for rel in index.candidates(rule.file):
            result = _check_config_rule(rule, index.abspath(rel), config_cache)
            if result is not None:
                return (
                    CONFIDENCE_CONFIG,
                    result[0],
                    {"source": rule.file, "key": rule.key, "path": rel.as_posix()},
                )
    return None


def _check_file_patterns(
    detector: TechDetector,
    index: _ManifestIndex,
) -> tuple[float, str, dict[str, str]] | None:
    """Phase 2: try file pattern markers (lower confidence)."""
    for pattern in detector.file_patterns:
        rel = index.first_match(pattern)
        if rel is not None:
            return (
                CONFIDENCE_FILE_PATTERN,
                "",
                {"source": "file_pattern", "pattern": pattern, "path": rel},
            )
    return None


def _check_config_rule(
    rule: ConfigFileRule,
    file_path: Path,
    config_cache: _ConfigCache,
) -> tuple[str, str] | None:
    """Check a single config rule against one concrete manifest file.

    Returns:
        (version_string, source_description) if matched, else None.
    """
    flat_result = _check_flat_config_rule(rule, file_path, config_cache)
    if flat_result is not None:
        return flat_result

    # No section (flat/opaque formats, incl. glob manifests like *.csproj):
    # plain text search for the key.
    if rule.section is None:
        return _text_search(file_path, rule.key, config_cache)

    return _check_structured_config_rule(rule, file_path, config_cache)


def _check_flat_config_rule(
    rule: ConfigFileRule,
    file_path: Path,
    config_cache: _ConfigCache,
) -> tuple[str, str] | None:
    """Check flat file formats (requirements.txt, setup.cfg, Gemfile)."""
    if rule.file in ("requirements.txt", "setup.cfg"):
        return _check_flat_deps(config_cache.get_requirements(file_path), rule)
    if rule.file == "Gemfile":
        return _check_flat_deps(config_cache.get_gemfile(file_path), rule)
    return None


def _check_structured_config_rule(
    rule: ConfigFileRule,
    file_path: Path,
    config_cache: _ConfigCache,
) -> tuple[str, str] | None:
    """Check structured config files (JSON, TOML, YAML) with section path."""
    # Caller (_check_config_rule) routes to this branch only when
    # rule.section is non-None; restate the invariant for type narrowing.
    assert rule.section is not None
    data = config_cache.get_structured(file_path)
    if not data:
        return None
    section_data = resolve_json_path(data, rule.section)
    if section_data is None:
        return None
    return _match_section_data(section_data, rule)


def _check_flat_deps(
    deps: dict[str, str], rule: ConfigFileRule,
) -> tuple[str, str] | None:
    """Check if a key exists in a flat dependency mapping."""
    if rule.key in deps:
        return (deps[rule.key], rule.file)
    return None


def _match_section_data(
    section_data: object, rule: ConfigFileRule,
) -> tuple[str, str] | None:
    """Match a rule key against structured section data (dict or list)."""
    if isinstance(section_data, dict):
        return _match_dict_section(section_data, rule)
    if isinstance(section_data, list):
        return _match_list_section(section_data, rule)
    return None


def _match_dict_section(
    section: dict[str, object], rule: ConfigFileRule,
) -> tuple[str, str] | None:
    """Match a key in a dict section (case-insensitive, then contains match)."""
    rule_key_norm = rule.key.lower().replace("-", "_")
    # Case-insensitive exact key matching.
    for key, value in section.items():
        if key.lower().replace("-", "_") == rule_key_norm:
            return (_extract_version(value), rule.file)
    # Prefix/contains match (e.g. "laravel/framework" in composer).
    for key, value in section.items():
        if rule.key.lower() in key.lower():
            return (_extract_version(value), rule.file)
    return None


def _match_list_section(
    section: list[object], rule: ConfigFileRule,
) -> tuple[str, str] | None:
    """Match a key in a list section (PEP 508 dependency strings)."""
    rule_key_norm = rule.key.lower().replace("-", "_")
    for item in section:
        if isinstance(item, str):
            normalized = item.lower().replace("-", "_").split(";")[0].strip()
            if normalized.startswith(rule_key_norm):
                return (_extract_version_from_pep508(item), rule.file)
    return None


def _text_search(
    file_path: Path,
    key: str,
    config_cache: _ConfigCache,
) -> tuple[str, str] | None:
    """Search for a key as a substring in a file's text content."""
    text = config_cache.get_text(file_path)
    if text and key.lower() in text.lower():
        return ("", str(file_path.name))
    return None


def _extract_version(value: object) -> str:
    """Extract version string from a dependency value.

    Handles: "^18.2.0", ">=4.0,<5.0", {"version": "~2.0"}, etc.
    """
    if isinstance(value, str):
        return value.lstrip("^~>=<! ")
    if isinstance(value, dict):
        ver = value.get("version", "")
        if isinstance(ver, str):
            return ver.lstrip("^~>=<! ")
    return ""


def _extract_version_from_pep508(spec: str) -> str:
    """Extract version from a PEP 508 dependency string like 'django>=4.0,<5.0'."""
    import re

    match = re.search(r"[><=!~]+\s*([\d.]+)", spec)
    return match.group(1) if match else ""


class _ManifestIndex:
    """Repository-wide file inventory for manifest and marker lookups.

    Built once per detection run from ``walk_all_files`` (which respects
    .gitignore at every level), so nested workspace members
    (packages/*/, services/*/, ui/, infrastructure/) are visible to the
    detectors — not just the project root. Candidate lists are ordered
    shallowest-first so evidence points at the most root-like manifest.
    """

    def __init__(self, project_path: Path) -> None:
        self._project_path = project_path
        rels = sorted(
            (
                rel
                for f in walk_all_files(project_path)
                if not is_test_path((rel := f.relative_to(project_path)).as_posix())
            ),
            key=lambda r: (len(r.parts), r.as_posix()),
        )
        self._rel_files: list[Path] = rels
        self._by_name: dict[str, list[Path]] = {}
        self._dirs: set[str] = set()
        for rel in rels:
            self._by_name.setdefault(rel.name, []).append(rel)
            parent = rel.parent
            while parent != Path("."):
                self._dirs.add(parent.as_posix())
                parent = parent.parent
        self._glob_cache: dict[str, list[Path]] = {}

    def candidates(self, file_rule: str) -> list[Path]:
        """Relative paths of files matching an exact name or glob, shallowest-first."""
        if "*" in file_rule or "?" in file_rule:
            return self._glob(file_rule)
        return self._by_name.get(file_rule, [])

    def first_match(self, pattern: str) -> str | None:
        """First relative path matching a marker pattern, or None.

        Supports directory markers (pattern ending with /), globs, and
        plain file names — matched anywhere in the tree, shallowest first.
        """
        if pattern.endswith("/"):
            name = pattern.rstrip("/")
            hits = sorted(
                (d for d in self._dirs if d == name or d.endswith("/" + name)),
                key=lambda d: (d.count("/"), d),
            )
            return hits[0] + "/" if hits else None
        matches = self.candidates(pattern)
        return matches[0].as_posix() if matches else None

    def abspath(self, rel: Path) -> Path:
        """Absolute path for a relative inventory entry."""
        return self._project_path / rel

    def _glob(self, pattern: str) -> list[Path]:
        if pattern not in self._glob_cache:
            self._glob_cache[pattern] = [
                rel for rel in self._rel_files
                if fnmatch.fnmatch(rel.name, pattern)
                or fnmatch.fnmatch(rel.as_posix(), pattern)
            ]
        return self._glob_cache[pattern]


class _ConfigCache:
    """Cache for parsed config files to avoid re-reading across detectors."""

    def __init__(self, project_path: Path) -> None:
        self._project_path = project_path
        self._structured: dict[Path, dict] = {}
        self._requirements: dict[Path, dict[str, str]] = {}
        self._gemfiles: dict[Path, dict[str, str]] = {}
        self._text: dict[Path, str | None] = {}

    def get_structured(self, path: Path) -> dict:
        """Get parsed structured config (JSON/TOML/YAML), cached."""
        if path not in self._structured:
            self._structured[path] = self._parse_structured(path)
        return self._structured[path]

    def get_requirements(self, path: Path) -> dict[str, str]:
        """Get parsed requirements.txt, cached."""
        if path not in self._requirements:
            if path.exists():
                self._requirements[path] = parse_requirements_txt(path)
            else:
                self._requirements[path] = {}
        return self._requirements[path]

    def get_gemfile(self, path: Path) -> dict[str, str]:
        """Get parsed Gemfile, cached."""
        if path not in self._gemfiles:
            if path.exists():
                self._gemfiles[path] = parse_gemfile(path)
            else:
                self._gemfiles[path] = {}
        return self._gemfiles[path]

    def get_text(self, path: Path) -> str | None:
        """Get raw text content, cached."""
        if path not in self._text:
            try:
                self._text[path] = path.read_text(encoding="utf-8") if path.exists() else None
            except OSError:
                self._text[path] = None
        return self._text[path]

    @staticmethod
    def _parse_structured(path: Path) -> dict:
        """Parse a structured config file based on extension."""
        if not path.exists():
            return {}
        suffix = path.suffix.lower()
        if suffix == ".json":
            return read_json(path)
        if suffix == ".toml":
            return read_toml(path)
        if suffix in (".yml", ".yaml"):
            return read_yaml(path)
        return {}

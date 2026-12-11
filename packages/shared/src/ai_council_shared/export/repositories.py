"""Which repository of the target a bundle's repository is — and the bundle's references to code
rewritten into the target's repository names.

FQNs and paths begin with the directory name of the repository the code lives in
(`file/keycloak/services/…`, `keycloak.js.apps…`, `keycloak/services/…`, ADR-046). That name
belongs to the SOURCE project. Until 2026-10-23 an import rewrote only the `<project_id>::`
prefix, so a keycloak bundle imported into a project whose repository is `keycloak-bench` kept
4 775 document references, 254 `affected_patterns` and 225 `provenance_files` naming a repository
the target does not have: none of them bound anything, and nothing in the import's answer said so.

What this does NOT do — read before trusting it:

* **It does not guess a pairing.** Repositories pair by name, then by canonical URL, then — only
  when exactly one is left on each side — with each other. Anything else stays unmapped, its
  references are left as they are, and the report counts them so the import can say so.
* **It does not translate a bundle that names no repositories** (format < 1.3): such a mapping is
  `named=False`, and nothing in the bundle is touched.
* **It does not decide by position alone.** A repository's name also occurs NESTED inside it —
  keycloak's Java sources live under `org/keycloak/…`, and the repository `v2rayN` holds a
  directory `v2rayN/` (both measured on the stand 2026-10-23). So a pattern is judged by what it
  matched in the source: the record's own documents / bindings, translated, are the evidence, and
  the pattern keeps whichever reading — its own words, the renamed one, or both — matches in the
  target what it matched in the source.
* **What the bundle cannot settle, the target's own code does** (`TargetReach`). A cited path, a
  path glob, a pattern that matched nothing in the source carry no evidence of their own; the
  import asks the target how many of its code entities each reading reaches
  (`readings_to_judge` → graph-service `CountPatternReach`), and keeps the readings that reach
  something — or the value's own words when none does. Without that answer every one of them
  travelled in both readings: on the keycloak bundle (2026-10-23) 18 patterns and 555 cited paths
  kept a reading that names nothing, 330 of them with `org/keycloak-bench/` inside a Java path.
* **The target cannot always answer, and then BOTH readings travel, as before.** A target with no
  analysed code (an import before the first analysis) reaches nothing with ANY reading — that is
  not evidence against the rename; a reading the graph did not count (its count failed or ran out
  of time) settles nothing either. The import reaches no further than the graph it asks: a reading
  of code that exists only on a branch overlay, or will exist after the next analysis, reaches
  nothing today and is dropped when its sibling reaches something.
* **An FQN of the evidence is read by its first segment after the layer.** A layer that does not
  carry the repository (`java_class/org.keycloak…`) whose first segment happens to equal a source
  repository's name would be renamed too. Only evidence is read this way; the values that are
  rewritten are judged by it, never renamed on its say-so alone.
* **The regex engine differs from the graph's.** A pattern is judged here with Python's `re` over
  the same normalisation the graph uses (`normalize_pattern_for_match`); Neo4j applies Java's.
  For the patterns that normaliser produces they agree; an exotic construct may not.

Which fields name code is declared in the export field registry (`fields.CodeRef`), and the walk
over a record is driven by it — not by a list here.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from functools import lru_cache
from itertools import combinations
from typing import Any, Protocol, TypeVar

from ai_council_shared.export.fields import (
    CONVENTION_FIELDS,
    KNOWLEDGE_FIELDS,
    REVISION_FIELDS,
    CodeRef,
    NodeField,
    code_fields,
    evidence_field,
)
from ai_council_shared.export.parser import (
    ImportedConvention,
    ImportedKnowledgeEntry,
    ImportedRevision,
    ParsedBundle,
)
from ai_council_shared.pattern_matching import normalize_pattern_for_match

#: A value with more occurrences of repository names than this is not split into every
#: combination of readings: it is read with all of them renamed, or with none.
_MAX_SPLIT_OCCURRENCES = 4

#: The most readings one `CountPatternReach` request carries (graph-service refuses more). One
#: definition for both sides: the import slices by it, the server judges a request by it. A count
#: with the index pinned is milliseconds (ADR-137), so a slice is seconds of counting.
TARGET_REACH_SLICE = 1000

#: Condition kinds whose pattern names an FQN. `name_match` reads a bare name, which carries no
#: repository; the others carry no pattern at all.
_FQN_CONDITIONS = frozenset({"fqn_match", "dependency_match"})

#: A condition kind whose evidence the rule's bindings are. A `dependency_match` matched the
#: entity at the OTHER end of an edge, which the bindings do not record.
_EVIDENCED_CONDITIONS = frozenset({"fqn_match"})


class RepositoryRef(Protocol):
    """Anything naming a repository: a bundle's `ImportedRepository`, state-service's `Repository`."""

    @property
    def name(self) -> str: ...

    @property
    def canonical_url(self) -> str: ...


@dataclass(frozen=True)
class RepositoryMapping:
    """Which target repository each source repository is.

    ``renames`` holds only the pairs whose names differ — a repository of the same name needs no
    rewrite. ``unmapped`` names the source repositories nothing in the target corresponds to.
    ``named`` is False for a bundle that did not say which repositories it came from.
    """

    renames: Mapping[str, str]
    unmapped: tuple[str, ...] = ()
    named: bool = True


@dataclass
class TranslationReport:
    """What a translation did to the values that name code — for the import's answer."""

    #: Values replaced by their renamed reading.
    rewritten: int = 0
    #: Values that now travel in both readings, because nothing showed which one was meant or
    #: the source matched both.
    kept_both: int = 0
    #: Values naming a repository the target has no counterpart for, left as they were.
    left_on_unmapped: int = 0


@dataclass(frozen=True)
class TargetReach:
    """What the TARGET project's code says about the readings a bundle cannot settle itself.

    ``counts`` maps a reading to how many of the target's code entities it matches; a reading
    absent from it was not counted, and settles nothing. ``holds_code`` is False for a target
    with no analysed code: every reading reaches nothing there, which is no evidence against any.
    """

    counts: Mapping[str, int]
    holds_code: bool


@dataclass(frozen=True)
class TranslatedBundle:
    """The bundle with its references in the target's repository names, and what that took."""

    bundle: ParsedBundle
    report: TranslationReport = field(default_factory=TranslationReport)


def map_repositories(
    source: Sequence[RepositoryRef] | None,
    target: Sequence[RepositoryRef],
) -> RepositoryMapping:
    """Pair the source project's repositories with the target's, without guessing.

    In this order, each step taking only what the steps before it left: the same name; the same
    canonical URL; and a single repository left on each side, which is a pair because nothing else
    could be.
    """
    if source is None:
        return RepositoryMapping(renames={}, unmapped=(), named=False)
    target_names = {t.name for t in target}
    mapped = {s.name: s.name for s in source if s.name in target_names}
    _pair_by_url(source, target, mapped)
    left_source = [s.name for s in source if s.name not in mapped]
    left_target = [t.name for t in target if t.name not in set(mapped.values())]
    if len(left_source) == 1 and len(left_target) == 1:
        mapped[left_source[0]] = left_target[0]
    return RepositoryMapping(
        renames={s: t for s, t in mapped.items() if s != t},
        unmapped=tuple(sorted(s.name for s in source if s.name not in mapped)),
    )


def _pair_by_url(
    source: Sequence[RepositoryRef], target: Sequence[RepositoryRef], mapped: dict[str, str],
) -> None:
    """Pair what the same canonical URL names on both sides — a restore across installations."""
    by_url = {t.canonical_url: t.name for t in target if t.canonical_url}
    claimed = set(mapped.values())
    for repo in source:
        other = by_url.get(repo.canonical_url) if repo.canonical_url else None
        if repo.name not in mapped and other and other not in claimed:
            mapped[repo.name] = other
            claimed.add(other)


def translate_bundle(
    bundle: ParsedBundle, mapping: RepositoryMapping, reach: TargetReach | None = None,
) -> TranslatedBundle:
    """Every value naming code, in the target's repository names. Records keep their identity.

    ``reach`` is the target's answer about :func:`readings_to_judge`; without it, a value the
    bundle cannot settle travels in both readings.
    """
    report = TranslationReport()
    if not mapping.renames and not mapping.unmapped:
        return TranslatedBundle(bundle, report)
    conventions, knowledge = _translate_records(bundle, _Names(mapping, reach), report)
    if conventions == bundle.conventions and knowledge == bundle.knowledge_entries:
        return TranslatedBundle(bundle, report)
    return TranslatedBundle(
        replace(bundle, conventions=conventions, knowledge_entries=knowledge), report,
    )


def readings_to_judge(bundle: ParsedBundle, mapping: RepositoryMapping) -> list[str]:
    """The readings to ask the target about: every reading of every value the bundle cannot settle.

    The same walk as :func:`translate_bundle`, so what is asked is exactly what that translation
    would hand to the target's answer — a second list could drift from it.
    """
    if not mapping.renames:
        return []
    names = _Names(mapping, asking=True)
    _translate_records(bundle, names, TranslationReport())
    return sorted(names.asked or ())


def _translate_records(
    bundle: ParsedBundle, names: _Names, report: TranslationReport,
) -> tuple[list[ImportedConvention], list[ImportedKnowledgeEntry]]:
    conventions = [
        _translate_record(c, CONVENTION_FIELDS, names, report) for c in bundle.conventions
    ]
    knowledge = [_translate_entry(k, names, report) for k in bundle.knowledge_entries]
    return conventions, knowledge


def _translate_entry(
    entry: ImportedKnowledgeEntry, names: _Names, report: TranslationReport,
) -> ImportedKnowledgeEntry:
    """One entry and each of its revisions (format 1.4): a revision's citation names files as the entry's does."""
    translated = _translate_record(entry, KNOWLEDGE_FIELDS, names, report)
    revisions = [_translate_record(r, REVISION_FIELDS, names, report) for r in entry.revisions]
    if revisions == list(entry.revisions):
        return translated
    return replace(translated, revisions=revisions)


# ---------------------------------------------------------------------------
# Where a repository's name occurs, and the readings a value has
# ---------------------------------------------------------------------------


class _Names:
    """The repository names one translation reads, compiled once — and the target's answer.

    ``reach`` is what the target said its code reaches (None: not asked). ``asked`` collects the
    readings the bundle cannot settle when the walk only gathers what to ask
    (:func:`readings_to_judge`), and is None otherwise.
    """

    def __init__(
        self, mapping: RepositoryMapping, reach: TargetReach | None = None, *, asking: bool = False,
    ) -> None:
        self.reach = reach
        self.asked: set[str] | None = set() if asking else None
        self.renames = dict(mapping.renames)
        self.unmapped = frozenset(mapping.unmapped)
        # Longest first, so `keycloak-js` is never read as `keycloak` followed by text.
        ordered = sorted({*self.renames, *self.unmapped}, key=len, reverse=True)
        # A name is an occurrence only as a whole segment: not glued to a word before it, and
        # followed by a path or package separator (escaped ones included — a pattern may be regex).
        self.occurrence = re.compile(
            r"(?<![A-Za-z0-9_.\-])(" + "|".join(map(re.escape, ordered)) + r")(?=/|\.|\\[./])",
        )

    def renamed_spans(self, value: str) -> list[re.Match[str]]:
        return [m for m in self.occurrence.finditer(value) if m.group(1) in self.renames]

    def names_unmapped(self, value: str) -> bool:
        return any(m.group(1) in self.unmapped for m in self.occurrence.finditer(value))


def _readings(value: str, names: _Names) -> list[str]:
    """Every reading of ``value``: its own words first, then fewest renames, leftmost first."""
    spans = names.renamed_spans(value)
    if not spans:
        return [value]
    count = len(spans)
    subsets = (
        [tuple(range(count))]
        if count > _MAX_SPLIT_OCCURRENCES
        else [c for size in range(1, count + 1) for c in combinations(range(count), size)]
    )
    out = [value]
    for subset in subsets:
        reading = _renamed(value, [spans[i] for i in subset], names.renames)
        if reading not in out:
            out.append(reading)
    return out


def _renamed(value: str, spans: list[re.Match[str]], renames: Mapping[str, str]) -> str:
    for span in sorted(spans, key=lambda m: m.start(), reverse=True):
        value = value[: span.start()] + renames[span.group(1)] + value[span.end():]
    return value


def _translate_fqn(fqn: str, renames: Mapping[str, str]) -> str:
    """An evidence FQN in the target's names: the first segment after its layer, if it is one."""
    head, sep, body = fqn.rpartition("::")
    layer, slash, rest = body.partition("/")
    for old in sorted(renames, key=len, reverse=True):
        if rest.startswith(old) and rest[len(old): len(old) + 1] in {"/", "."}:
            rest = renames[old] + rest[len(old):]
            break
    return f"{head}{sep}{layer}{slash}{rest}"


@lru_cache(maxsize=65536)
def _compiled(pattern: str) -> re.Pattern[str] | None:
    regex = normalize_pattern_for_match(pattern)
    if regex is None:
        return None
    try:
        return re.compile(regex, re.DOTALL)
    except re.error:
        return None


def _matches(pattern: str, fqn: str) -> bool:
    compiled = _compiled(pattern)
    return compiled is not None and compiled.fullmatch(fqn) is not None


# ---------------------------------------------------------------------------
# Choosing among the readings
# ---------------------------------------------------------------------------

#: (the FQN as the source stored it, the same FQN in the target's names)
_Evidence = list[tuple[str, str]]


def _chosen(value: str, evidence: _Evidence, names: _Names) -> list[str]:
    """The readings of ``value`` that reproduce in the target what it matched in the source."""
    readings = _readings(value, names)
    if len(readings) == 1:
        return readings
    matched = [translated for source, translated in evidence if _matches(value, source)]
    if not matched:
        return _settled_by_target(value, readings, names)
    for reading in readings:
        if all(_matches(reading, t) for t in matched):
            return [reading]
    return _covering(readings, matched)


def _settled_by_target(value: str, readings: list[str], names: _Names) -> list[str]:
    """The readings of a value the bundle cannot settle that reach the target's code.

    None reaches it — the value's own words, which is what the source said. The target cannot
    tell (not asked, no code yet, a reading not counted) — its own words and the leftmost rename
    both travel, as when nothing was asked.
    """
    if names.asked is not None:
        names.asked.update(readings)
    reach = names.reach
    if reach is None or not reach.holds_code or any(r not in reach.counts for r in readings):
        return readings[:2]
    return [r for r in readings if reach.counts[r] > 0] or [value]


def _covering(readings: list[str], matched: list[str]) -> list[str]:
    """Fewest readings that between them match everything the value matched in the source."""
    chosen: list[str] = []
    covered: set[str] = set()
    for reading in readings:
        hits = {t for t in matched if _matches(reading, t)}
        if hits - covered:
            chosen.append(reading)
            covered |= hits
        if len(covered) == len(set(matched)):
            break
    return chosen or readings[:1]


def _counted(value: str, result: list[str], names: _Names, report: TranslationReport) -> list[str]:
    if names.names_unmapped(value):
        report.left_on_unmapped += 1
    if len(result) > 1:
        report.kept_both += 1
    elif result != [value]:
        report.rewritten += 1
    return result


# ---------------------------------------------------------------------------
# One translator per kind of field (`fields.CodeRef`)
# ---------------------------------------------------------------------------


def _patterns(
    value: list[str], evidence: _Evidence, names: _Names, report: TranslationReport,
) -> list[str]:
    out: list[str] = []
    for pattern in value:
        for reading in _counted(pattern, _chosen(pattern, evidence, names), names, report):
            if reading not in out:
                out.append(reading)
    return out


def _locations(
    value: list[str], evidence: _Evidence, names: _Names, report: TranslationReport,
) -> list[str]:
    del evidence  # a path or a glob records nothing it matched: the target settles it
    return _patterns(value, [], names, report)


def _conditions(
    value: dict[str, Any] | None, evidence: _Evidence, names: _Names, report: TranslationReport,
) -> dict[str, Any] | None:
    if not value or not isinstance(value.get("conditions"), list):
        return value
    union = str(value.get("operator", "AND")).upper() == "OR"
    out: list[Any] = []
    for condition in value["conditions"]:
        out.extend(_condition(condition, evidence, names, report, union=union))
    return {**value, "conditions": out}


def _condition(
    condition: Any,  # noqa: ANN401 — one element of a JSON object a person wrote
    evidence: _Evidence,
    names: _Names,
    report: TranslationReport,
    *,
    union: bool,
) -> list[Any]:
    pattern = condition.get("pattern") if isinstance(condition, dict) else None
    if not isinstance(pattern, str) or condition.get("type") not in _FQN_CONDITIONS:
        return [condition]
    judged_by = evidence if condition.get("type") in _EVIDENCED_CONDITIONS else []
    readings = _chosen(pattern, judged_by, names)
    if len(readings) > 1 and not union:
        # AND cannot hold two readings at once: the one the format names — the rename.
        readings = readings[-1:]
    return [{**condition, "pattern": r} for r in _counted(pattern, readings, names, report)]


_Translator = Callable[[Any, _Evidence, _Names, TranslationReport], Any]

_TRANSLATORS: dict[CodeRef, _Translator] = {
    CodeRef.PATTERNS: _patterns,
    CodeRef.PATHS: _locations,
    CodeRef.GLOBS: _locations,
    CodeRef.CONDITIONS: _conditions,
}


_Record = TypeVar("_Record", ImportedConvention, ImportedKnowledgeEntry, ImportedRevision)


def _translate_record(
    record: _Record, fields: tuple[NodeField, ...], names: _Names, report: TranslationReport,
) -> _Record:
    """One record with every field the registry says names code translated."""
    held = evidence_field(fields)
    recorded: list[str] = list(getattr(record, held.attr, None) or []) if held else []
    evidence: _Evidence = [(fqn, _translate_fqn(fqn, names.renames)) for fqn in recorded]
    changes: dict[str, Any] = {}
    for f in code_fields(fields):
        translator = _TRANSLATORS.get(f.names_code) if f.names_code else None
        if translator is None:
            continue
        before = getattr(record, f.attr)
        after = translator(before, evidence, names, report)
        if after != before:
            changes[f.attr] = after
    return replace(record, **changes) if changes else record


__all__ = [
    "TARGET_REACH_SLICE",
    "RepositoryMapping",
    "RepositoryRef",
    "TargetReach",
    "TranslatedBundle",
    "TranslationReport",
    "map_repositories",
    "readings_to_judge",
    "translate_bundle",
]

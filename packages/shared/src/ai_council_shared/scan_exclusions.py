"""Per-project scan exclusions — parse, match, merge (ADR-040 §6.7).

An operator excludes paths a scan must ignore: reference fixtures that are
deliberately smelly, vendored trees, generated code. The patterns are entered as
ONE free-form string (comma- or newline-separated globs) in the per-project
analysis-source settings and travel to two consumers that speak DIFFERENT glob
dialects — which is the whole difficulty, and why this lives in ``shared``:

* the **scan backends** paste them into ``sonar.exclusions`` — Ant-style: anchored
  at the project base, only ``*`` / ``**`` / ``?``, no re-include form;
* **flavor routing + build-target discovery** match tree paths with ``pathspec`` —
  gitignore-style: a slash-free pattern matches at ANY depth, a leading ``/``
  anchors, and excluding a directory excludes everything under it.

The same string therefore means different things to each. Left alone, the obvious
input ``tests/reference`` excludes the subtree from the BUILD and matches NOTHING
in the analyzer, so the UI's promise ("neither analyzed nor built") is half false —
silently. So this module parses ONE canonical interpretation of what the operator
typed and hands each consumer the *dialect-specific* patterns that express it:
:func:`build_exclusion_spec` emits gitignore forms, :func:`merge_exclusion_globs`
emits Ant forms. Neither consumer sees the raw string.

The canonical reading follows gitignore (the dialect operators know from
``.gitignore``): a pattern with no slash matches at any depth, a leading ``/``
anchors to the repo root, a pattern with a slash is anchored, and a directory
carries its subtree. Negation (``!``) is NOT supported — Ant cannot express it, and
honouring it only in the matcher would make the build and the analyzer disagree
about the same path — so such patterns are dropped, loudly.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable

import pathspec

logger = logging.getLogger(__name__)


def _explode(pattern: str) -> tuple[str, bool] | None:
    """``"/vendor"`` → ``("vendor", anchored=True)``; ``None`` when unusable.

    Anchored means "relative to the repo root" — gitignore anchors a pattern that
    starts with ``/`` OR contains a ``/`` anywhere inside it; a slash-free pattern
    floats to any depth.
    """
    cleaned = pattern.strip()
    if not cleaned:
        return None
    if cleaned.startswith("!"):
        logger.warning(
            "Scan exclusion %r ignored: negation is not supported (the external "
            "analyzer's exclusion syntax has no re-include form, and honouring it only for the "
            "build would make the build and the analyzer disagree)", cleaned)
        return None
    body = cleaned.strip("/")
    if not body:
        return None
    anchored = cleaned.startswith("/") or "/" in body
    return body, anchored


def _with_subtree(head: str) -> list[str]:
    """The pattern itself plus its subtree — a directory must carry its contents.

    Ant matches only what the pattern spells out, so ``vendor`` alone leaves
    ``vendor/lib.cs`` reported. Appending ``/**`` is what makes a directory
    exclusion mean the directory. Skipped when the pattern already ends in ``**``.
    """
    return [head] if head.endswith("**") else [head, f"{head}/**"]


def _gitignore_forms(body: str, anchored: bool) -> list[str]:
    # A slash-free body floats to any depth in gitignore, which is what a
    # non-anchored pattern means — so leave it bare. An anchored body that has no
    # slash of its own (``/vendor``) needs the leading slash back, or gitignore
    # would float it too.
    head = f"/{body}" if anchored and "/" not in body else body
    return _with_subtree(head)


def _ant_forms(body: str, anchored: bool) -> list[str]:
    # Ant is ALWAYS anchored at the project base and has no "any depth" default, so
    # a non-anchored pattern must say so explicitly with ``**/``.
    head = body if anchored else f"**/{body}"
    return _with_subtree(head)


def parse_exclusions(raw: str) -> list[str]:
    """Split a user-entered exclusion string into canonical patterns.

    Accepts commas and/or newlines as separators (people paste both), drops empties
    and unsupported negations, and de-duplicates while preserving the operator's
    order. The result is dialect-NEUTRAL: it is what the operator meant, and each
    consumer translates it (see the module docstring). Do not paste it into a
    scanner command line — use :func:`merge_exclusion_globs`.
    """
    if not raw or not raw.strip():
        return []
    patterns: list[str] = []
    for chunk in raw.replace("\n", ",").split(","):
        exploded = _explode(chunk)
        if exploded is None:
            continue
        body, anchored = exploded
        canonical = f"/{body}" if anchored and "/" not in body else body
        if canonical not in patterns:
            patterns.append(canonical)
    return patterns


def build_exclusion_spec(patterns: Iterable[str]) -> pathspec.PathSpec | None:
    """Compile canonical patterns into a matcher; ``None`` when nothing is excluded.

    Used by the build-target discovery and the C#-flavor routing, so a path the
    analyzer will ignore is never compiled either.
    """
    compiled: list[str] = []
    for pattern in patterns:
        exploded = _explode(pattern)
        if exploded is None:
            continue
        compiled.extend(_gitignore_forms(*exploded))
    if not compiled:
        return None
    return pathspec.PathSpec.from_lines("gitignore", compiled)


def is_excluded(rel_path: str, spec: pathspec.PathSpec | None) -> bool:
    """Is this repo-relative POSIX path covered by the exclusion spec?"""
    if spec is None:
        return False
    return spec.match_file(rel_path)


def merge_exclusion_globs(base: str, extra: Iterable[str]) -> str:
    """The flavor's language baseline plus the project's patterns, in Ant syntax.

    ``base`` is the backend's own exclusion list (the build-required languages it
    cannot analyze) and is already Ant-shaped; ``extra`` are canonical patterns,
    translated here. Returns the comma-joined value for ``sonar.exclusions``,
    de-duplicated so a pattern the baseline already carries is not repeated.
    """
    merged = [p for p in base.split(",") if p]
    for pattern in extra:
        exploded = _explode(pattern)
        if exploded is None:
            continue
        for form in _ant_forms(*exploded):
            if form not in merged:
                merged.append(form)
    return ",".join(merged)

"""Per-project smell exclusions — paths whose findings are analysed but not stored.

An operator names directories whose findings are noise: deliberately smelly
reference fixtures, vendored trees, generated code. Everything under them is
still parsed, still in the graph, still counted in dependencies and metrics —
only the FINDINGS (native L8 smells and external analyzers' findings alike) are
dropped before they reach storage. That is the whole point, and it is what makes
this different from a scan exclusion (which hides the tree from the analyzer) or
a ``.gitignore`` (which hides it from the walk).

The patterns live in the ADR-035 ``project.settings`` blob under
``smell_exclusions.paths`` as ONE free-form string — the same shape the
per-source ``scan_exclusions`` field already uses, so the operator writes one
dialect everywhere. Parsing therefore delegates to
:func:`ai_council_shared.scan_exclusions.parse_exclusions`, whose canonical
reading is gitignore's: a slash-free pattern matches at any depth, a leading
``/`` anchors, a directory carries its subtree, and ``!`` negation is dropped.

Matching is NOT here — it needs the project's repository layout (ADR-046), so it
lives with the walk in :mod:`ai_council_shared.file_discovery`
(``SmellIgnoreSet``), where the same object also carries the ``.smellignore``
files. Settings and files are a UNION: neither disables the other.

Everything is tolerant of malformed input. Project settings are hand-editable
and travel as a JSON string over gRPC, so a typo must mean "nothing excluded",
never a failed analysis.
"""

from __future__ import annotations

import json
import logging

from ai_council_shared.scan_exclusions import parse_exclusions

logger = logging.getLogger(__name__)

#: Top-level key of the smell-exclusion section inside ``Project.settings``
#: (ADR-035 feature-namespaced settings). Written via ``UpdateProjectSettings``.
SMELL_EXCLUSIONS_SETTINGS_KEY = "smell_exclusions"

#: The single field inside that section: the operator's raw pattern string.
SMELL_EXCLUSIONS_PATHS_FIELD = "paths"


def parse_smell_exclusions(settings_json: str) -> tuple[str, ...]:
    """Canonical exclusion patterns from a project's settings JSON.

    Shape::

        {"smell_exclusions": {"paths": "tests/reference\\nvendor"}}

    Returns an empty tuple for every "nothing to exclude" case — absent section,
    blank string, malformed JSON, or a section/field of the wrong type.
    """
    if not settings_json:
        return ()
    try:
        data = json.loads(settings_json)
    except (json.JSONDecodeError, TypeError):
        logger.warning("project settings are not valid JSON — no smell exclusions")
        return ()
    if not isinstance(data, dict):
        return ()
    section = data.get(SMELL_EXCLUSIONS_SETTINGS_KEY)
    if not isinstance(section, dict):
        return ()
    raw = section.get(SMELL_EXCLUSIONS_PATHS_FIELD)
    if not isinstance(raw, str):
        return ()
    return tuple(parse_exclusions(raw))

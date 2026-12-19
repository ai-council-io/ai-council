"""FQN display and resolution utilities.

Handles FQN cleanup and resolution against Neo4j for cases where
MCP formatters strip filesystem noise from FQNs.
"""

from __future__ import annotations

import logging
import re
from typing import TYPE_CHECKING

from ai_council_shared.pattern_matching import PROJECT_FQN_SEPARATOR

if TYPE_CHECKING:
    from graph_service.repository import GraphQuery

logger = logging.getLogger(__name__)


def qualify_fqn(project_id: str, fqn: str) -> str:
    """Accept the SHORT form of an fqn — the one every surface actually prints.

    A node's fqn is ``<project_id>::<kind>/<slug>``, and no surface shows it that way:
    ``_short_fqn`` / ``_display_fqn`` strip the project prefix in the Read hook, in the MCP
    renderers and in the UI, because a uuid in front of every line is noise. So the string an
    agent has in front of it is never the string the lookup wanted.

    Measured 2026-08-23 on knowledge, on the pointer the hook had just started printing —
    ``read it with get_knowledge("knowledge/changelog/8a19…")`` — copied verbatim into the
    tool: ``<knowledge_error>Knowledge entry not found</knowledge_error>``. The same call with
    the uuid prepended returns the entry.

    Measured again 2026-10-13 on CONVENTIONS, one module over, from a user's report: the hook
    that delivers a rule prints ``(convention/a-budgeted-rpc-sets-its-own-transport-deadline)``,
    and every road that addresses a rule by that line refused it. On a synthetic project,
    through the real servicer, with the full form as the control:

        get     short -> Convention not found        get    full -> found
        update  short -> NOT_FOUND                   delete full -> deleted
        approve short -> Convention not found
        delete  short -> {'deleted': False}          <- the user's case, and no error either

    Fixed here rather than in the renderers that expose it. The renderers are right — the short
    form is the readable one, and there are four of them. What was wrong is a lookup that
    accepts only a form nobody displays.

    A qualified fqn passes through untouched, so this can only widen what resolves, and it is
    idempotent: a road may qualify a value a caller has already qualified.
    """
    if not fqn or PROJECT_FQN_SEPARATOR in fqn:
        return fqn
    return f"{project_id}{PROJECT_FQN_SEPARATOR}{fqn}"


_UUID_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$",
    re.IGNORECASE,
)


def parse_fqn_type_and_path(fqn: str) -> tuple[str, str]:
    """Extract (type_prefix, path) from an FQN.

    Examples:
        "proj::directory/src/app"  → ("directory", "src/app")
        "proj::python_package/src.app"  → ("python_package", "src.app")
        "proj::file/src/app.py"  → ("file", "src/app.py")
        "no_prefix"  → ("", "no_prefix")
    """
    after_uuid = fqn.split("::", 1)[1] if "::" in fqn else fqn
    if "/" in after_uuid:
        type_prefix, path = after_uuid.split("/", 1)
        return type_prefix, path
    return "", after_uuid


def extract_display_name(fqn: str, node_type: str = "") -> str:
    """Extract a human-readable name from an FQN."""
    after_uuid = fqn.split("::", 1)[1] if "::" in fqn else fqn
    type_prefix = after_uuid.split("/", 1)[0] if "/" in after_uuid else ""
    path = after_uuid.split("/", 1)[1] if "/" in after_uuid else after_uuid
    # Synthetic project-root Directory (FQN suffix ``directory/.``) — the
    # filesystem scanner emits one per project so the tree always has a
    # single anchor. Render the literal "." as "/" so the tree reads as
    # "everything under the project root" instead of a stray dot.
    if type_prefix == "directory" and path == ".":
        return "/"
    if _UUID_RE.match(path):
        label = type_prefix or node_type or path
        return label.replace("_", " ").title()
    return path or fqn.rsplit(".", 1)[-1]


def ensure_display_name(name: str | None, fqn: str, node_type: str = "") -> str:
    """Return name if non-empty, otherwise extract from FQN."""
    if name:
        return name
    return extract_display_name(fqn, node_type)


#: How many leading segments may be dropped while looking for a unique suffix. The
#: resolver runs on every tool call, so the search is bounded rather than one query per
#: segment of an arbitrarily long path. Six covers the observed layouts, whose noise sits
#: within the first few segments.
_MAX_SUFFIX_ATTEMPTS = 6


async def _unique_by_suffix(
    repo: GraphQuery,
    project_id: str,
    type_hint: str,
    suffix: str,
    *,
    prefer_production_packages: bool,
) -> str | None:
    """The one entity whose FQN ends with ``suffix`` at a segment boundary, or ``None``.

    Two rules, both learned the hard way:

    **The suffix must land on a boundary.** A bare `ENDS WITH 'Settings'` also matches
    `BaseServiceSettings` — a different class that merely shares an ending. So the match
    requires `.suffix` or `/suffix`, which is the same boundary problem AM-4.2 had to fix
    in lexical search.

    **Ambiguity is refused, never guessed.** Several candidates return ``None`` rather than
    the first row. Answering about whichever entity sorted first is worse than answering
    "not found", because it looks like an answer: the caller sees its own input echoed
    back and cannot tell that a different entity was consulted.
    """
    # Keep the type check out of index selection so Neo4j seeks by the suffix.
    cypher = (
        "MATCH (n:Entity) USING TEXT INDEX n:Entity(fqn) "
        "WHERE n.fqn ENDS WITH $suffix AND n.project_id = $pid "
        "AND (n.fqn ENDS WITH $dotted OR n.fqn ENDS WITH $slashed) "
        "AND coalesce(n.fqn, '') CONTAINS $type_hint "
    )
    if prefer_production_packages:
        cypher += (
            "RETURN n.fqn AS fqn, (n:CodePackage AND coalesce(n.is_test, 'false') <> 'true') AS preferred "
            "ORDER BY preferred DESC LIMIT 2"
        )
    else:
        cypher += "RETURN n.fqn AS fqn LIMIT 2"
    rows = await repo.query(
        cypher, pid=project_id, suffix=suffix, dotted=f".{suffix}",
        slashed=f"/{suffix}", type_hint=type_hint,
    )
    if len(rows) == 1 or (
        len(rows) == 2 and rows[0].get("preferred") and not rows[1].get("preferred")
    ):
        return str(rows[0].get("fqn") or "") or None
    return None


async def resolve_fqn(
    fqn: str, project_id: str, repo: GraphQuery, *, prefer_production_packages: bool = False,
) -> str:
    """Resolve a potentially cleaned FQN to the full FQN stored in Neo4j.

    1. Auto-prepends ``{project_id}::`` if missing
    2. Tries exact match
    3. Falls back to the longest UNIQUE segment-boundary suffix, dropping leading
       segments one at a time

    A production-only package view prefers a unique production package when names collide.

    Returns the input (project-prefixed) when nothing resolves uniquely. That is how this
    function says "no": the caller's own query then matches nothing, and reports not-found
    honestly.

    ## Why leading segments are dropped

    The MCP formatters print a shortened FQN — `clean_fqn` deletes
    `(services|packages).<name>.src.` from the MIDDLE of the path:

        stored:  python_class/ai-council.services.api-gateway.src.api_gateway.config.Settings
        printed: python_class/ai-council.api_gateway.config.Settings

    Exact match misses, and so does a plain suffix match: because segments were removed
    from the middle, the printed form is not a suffix of the stored one either. Dropping
    leading segments recovers it — `.api_gateway.config.Settings` is a suffix, and a unique
    one.

    This mattered in practice: `find_path` given an FQN copied out of `find_usages` output
    reported "no path" while the `INHERITS` edge between the two nodes was in the graph.
    The product was printing identifiers it would not accept back.
    """
    # The same "accept the printed form" rule the knowledge and convention roads apply, and
    # the same spelling of it: two implementations of one idea drift apart silently.
    full_fqn = qualify_fqn(project_id, fqn)

    # --- Step 1: exact match ---
    rows = await repo.query(
        "MATCH (n:Entity {fqn: $fqn, project_id: $pid}) "
        "RETURN n.fqn AS fqn LIMIT 1",
        fqn=full_fqn,
        pid=project_id,
    )
    if rows:
        return rows[0].get("fqn", full_fqn)

    after_uuid = full_fqn.split("::", 1)[-1]
    type_name, separator, path = after_uuid.partition("/")
    type_hint, path_suffix = (type_name + separator, path) if separator else ("", after_uuid)

    # --- Step 2: longest unique boundary suffix, shortening from the left ---
    # Longest first, so the most specific interpretation of the caller's input wins and a
    # shorter, more ambiguous reading is only considered once the specific one has failed.
    segments = path_suffix.split(".")
    for start in range(min(len(segments), _MAX_SUFFIX_ATTEMPTS)):
        candidate = ".".join(segments[start:])
        # An empty suffix matches every indexed FQN.
        if not candidate:
            continue
        resolved = await _unique_by_suffix(
            repo, project_id, type_hint, candidate,
            prefer_production_packages=prefer_production_packages,
        )
        if resolved:
            logger.debug("FQN resolved via suffix %r: %s -> %s", candidate, fqn, resolved)
            return resolved

    return full_fqn

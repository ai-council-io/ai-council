from __future__ import annotations

import logging
import re
from typing import Any

import httpx
from ai_council_shared.degradation import degraded_marker

from mcp_server.client import get_client, resolve_project
from mcp_server.server import mcp
from mcp_server.tools.branch_anchors import read_line
from mcp_server.tools.diversify import (
    OVERFETCH_FACTOR,
    diversify,
    group_key_for_entity,
)
from mcp_server.tools.formatters import format_answer, format_code_search, format_search
from mcp_server.writer_line import ReaderLine
from mcp_server.xml_text import xml_text

logger = logging.getLogger(__name__)


@mcp.tool()
async def search_code(
    query: str = "",
    project: str | None = None,
    semantic: bool = False,
    collection: str = "all",
    limit: int = 20,
    label: str = "",
    endpoint_type: str = "",
    direction: str = "",
    protocol: str = "",
) -> str:
    """Call to find entities by name or by MEANING — INSTEAD of grep when you don't know the exact text. Returns
    matching
    entities with FQNs and scores.

    Supports filtering by node label and properties — e.g. find all Endpoint
    nodes with endpoint_type=mq_consumer. When using label/filters, query can
    be empty to list all matching nodes.

    A row marked test="true" is test code — a fixture, a test provider's entity or table; it is
    shown, never hidden, so a production-only answer means reading past those rows.

    Args:
        query: Search query (entity name, FQN fragment, or natural language for semantic)
        project: Project UUID or name (e.g. directory name). Omit to see available projects.
        semantic: Use vector/semantic search (Qdrant) instead of text matching
        collection: For semantic search — "code_elements" (classes, functions, packages),
            "architecture" (arch groups, endpoints, detected patterns), "quality" (smells and
            findings), "architecture_insights" (what this project's people and agents WROTE
            about it — decisions, notes, diagrams), or "all". The last one was unreachable
            from here until AF-144: three collections were listed and the one holding the
            knowledge base was not among them.
        limit: Maximum results (1-50)
        label: Filter by node label (e.g. "Endpoint", "Class", "Function", "Table"). Works on
            BOTH paths. Any label the graph holds; on the lexical path a label it does not hold
            is REFUSED with the nearest names — never dropped — and KnowledgeEntry/Convention
            are refused (read them with list_knowledge / list_conventions). On the semantic
            path an unknown label simply matches nothing.
        endpoint_type: Filter: endpoint_type (e.g. "mq_consumer", "mq_producer", "rest",
            "grpc_rpc"). LEXICAL ONLY — ignored when semantic=true, see below.
        direction: Filter: direction (e.g. "inbound", "outbound"). LEXICAL ONLY.
        protocol: Filter: protocol (e.g. "amqp", "http", "grpc", "nats"). LEXICAL ONLY.

    The three property filters serve `semantic=false` only, and asking for them with
    `semantic=true` filters nothing rather than erroring. The reason is the data, not the
    plumbing: only 184 of 1443 Endpoint nodes carry `endpoint_type`/`direction`/`protocol` in
    the vector payload (13%, measured 2026-08-27), so applying them there would silently drop
    seven of every eight endpoints they claim to select. Combine them with `semantic=false`,
    or narrow with `label` and read the rows.
    """
    project_id = await resolve_project(project)
    client = get_client()
    line = await read_line(client, project_id)
    if semantic:
        # Over-fetch and diversify, exactly as the lexical branch does — and this is
        # where the cap earns its keep. Measured on this project, a semantic top-10 for
        # "how conventions are delivered to the agent" gave `conventions.py` 4 of the 10
        # rows and covered only 6 files, because chunks from one file score alike. The
        # lexical branch orders by rank then NAME, which already scatters same-file
        # entities, so there the cap is close to a no-op (measured: 9 of 10 realistic
        # queries unchanged). Both branches are capped anyway: the difference is a
        # property of today's ordering, not a guarantee, and a future scored lexical
        # ranking would concentrate the same way.
        effective_limit = min(limit, 50)
        result = await client.semantic_search(
            project_id, query, collection=collection,
            limit=min(effective_limit * OVERFETCH_FACTOR, 50),
            # Empty stays empty rather than travelling as a filter value: the payload is
            # matched on equality, so `label=""` would match nothing and turn every
            # unfiltered semantic search into an empty page.
            label=label, line=line,
        )
        result = _diversified(result, effective_limit)
    else:
        asked = (("endpoint_type", endpoint_type), ("direction", direction), ("protocol", protocol))
        filters = {key: value for key, value in asked if value}
        effective_limit = min(limit, 100)
        result = await client.search_entities(
            project_id, query, limit=min(effective_limit * OVERFETCH_FACTOR, 100),
            label=label, filters=filters or None,
        )
        result = _diversified(result, effective_limit)
        if query and not result.get("results"):
            fallback, unread = await _token_backoff(client, project_id, query, effective_limit, line=line)
            if fallback is not None:
                return format_search(fallback, source=TOKEN_SOURCE)
            if unread:
                result = {**result, "degraded": [*(result.get("degraded") or []), unread]}
        elif query:
            result = await _with_written_knowledge(client, project_id, query, result, line=line)
    result.setdefault("query", query)
    # The source label changes when written knowledge rode along, because otherwise the extra
    # rows arrive with no account of themselves — a reader cannot tell an entry the graph named
    # from one the token index found in a body.
    written = WITH_WRITTEN_SOURCE if result.get("written_knowledge") else None
    return format_search(result, semantic=semantic, source=written)


#: Parameters of `search_code` that select or shape the SEARCH rather than filter its rows.
#: Everything else in the signature is a filter, and every filter owes an answer to "which of
#: the two paths serves it" — see `LEXICAL_ONLY_FILTERS`.
NON_FILTER_PARAMS = frozenset({"query", "project", "semantic", "collection", "limit"})

#: Filters the LEXICAL path serves and the semantic path cannot, with the reason measured
#: rather than assumed (AF-381, 2026-08-27).
#:
#: Both paths could carry these mechanically — the vector `SearchRequest` already takes a
#: payload filter map, which is how `label` and `project_id` travel. What stops them is the
#: DATA: of 1443 `Endpoint` nodes in the `architecture` collection, 184 carry `endpoint_type`,
#: `direction` and `protocol` in their payload — 13%. Filtering on a key seven of eight rows
#: do not have returns almost nothing, so wiring them would convert a silent IGNORE into a
#: silent EMPTY. The second is worse: too many rows look wrong and get investigated, zero rows
#: read as a finished answer ("the project has no such endpoint") and get believed.
#:
#: This is therefore a decision, not a gap. Reopen it by re-measuring the coverage, not by
#: reading the plumbing — `tests/unit/test_mcp_server/test_a_declared_filter_reaches_the_path_it_promises.py`
#: fails if a name here stops being a real parameter.
LEXICAL_ONLY_FILTERS = frozenset({"endpoint_type", "direction", "protocol"})

#: How many written-knowledge rows ride along beside a code answer. Small on purpose: this is a
#: second answer to a second question, not a competitor to the code ranking, and a caller who
#: wants the whole knowledge side has `list_knowledge` and `semantic=true`.
WRITTEN_ROWS = 5

#: The collection holding what people and agents WROTE about the project.
KNOWLEDGE_COLLECTION = "architecture_insights"

#: The label when a code answer carries written knowledge alongside it.
WITH_WRITTEN_SOURCE = "neo4j+written-knowledge"


async def _with_written_knowledge(
    client: object,
    project_id: str,
    query: str,
    result: dict[str, Any],
    *,
    line: ReaderLine,
) -> dict[str, Any]:
    """Append what the project WROTE about this word, beside what it is NAMED in the code — as ``line`` sees it.

    ## Why this is not the backoff, and not fusion either

    `_token_backoff` fires only when the graph found nothing. That gate asks "did the lexical
    path answer?" — but the graph's entity search can only ever answer about CODE. **Knowledge
    entries are not in the entity index at all**: they carry a `title`, not a `name`. Observed
    directly — `search_code("supersession")` returned `TestSupersession` from the graph and NOT
    the entry whose own title is about supersession.

    So a code hit was being read as an answer to a question nobody asked. Two sessions measured
    what that costs, on two different populations:

        184 real single-word queries from transcripts   gate shut for  91.3 %
        120 words sampled from live `##` headings       gate shut for  74-87 %

    and the second is worse than rarity, because of WHICH words lose. Locked out: `project`
    (1451 entities carry it in a name), `servicer` (1802), `delete` (440), `dispatch` (337).
    Let through: `fabricated`, `slips`, `thumb`, `video`. **The gate opens exactly where it is
    least needed** — the commoner the word, the likelier some entity is named with it, and this
    repository names its tests as whole English sentences, which multiplies the effect.

    Not fusion: the code rows keep their order and their scores, byte for byte. The measurement
    that chose backoff over fusion (`ts_clean_arch_identifier_retrieval`, ten identifier-shaped
    questions over camelCase TypeScript) was about RE-RANKING code, and dropped `q-abbrev-repo`
    from 1.000 to 0.143 by doing it. Nothing here re-ranks anything; knowledge rows are appended
    after the code rows, so that harm cannot be inherited — and its opposite, assuming fusion is
    safe on knowledge because it was measured on code, is the same border crossed backwards.

    Never fails the call — this is an addition, not a dependency — and never fails it QUIETLY:
    a lookup that did not answer leaves the code rows whole and declares itself (ADR-204), so
    "no written knowledge matched" and "the knowledge index was not read" read differently.
    """
    try:
        data = await client.token_search(  # type: ignore[attr-defined]
            project_id, query, limit=WRITTEN_ROWS, collection=KNOWLEDGE_COLLECTION, line=line,
        )
    except Exception as exc:  # noqa: BLE001 - an addition must never fail the call
        logger.warning("written-knowledge lookup unavailable for %r: %s", query, exc)
        return _with_unread(result, degraded_marker("written_knowledge", "", exc))

    # A malformed answer is a failure of the same kind as an exception, and this function
    # promised to be an addition rather than a dependency — so it is treated the same way
    # instead of trusted into a `len()`. Found by the full suite: a fake client elsewhere
    # returns an awaitable for every attribute, and `data.get("results")` was a coroutine.
    rows = data.get("results") if isinstance(data, dict) else None
    if not isinstance(data, dict) or (rows is not None and not isinstance(rows, list)):
        logger.warning("written-knowledge lookup for %r answered a malformed reply", query)
        return _with_unread(result, degraded_marker(
            "written_knowledge", "", ValueError("the token index answered in a shape this tool cannot read"),
        ))
    if not rows:
        return result
    logger.info("written knowledge alongside %r: %d row(s)", query, len(rows))
    return {**result, "results": [*result.get("results", []), *rows],
            "written_knowledge": len(rows)}


def _with_unread(result: dict[str, Any], marker: dict[str, str]) -> dict[str, Any]:
    """``result`` with one more part declared unread, for `format_search` to render first."""
    return {**result, "degraded": [*(result.get("degraded") or []), marker]}


#: The label the token path reports itself under. Named rather than "qdrant": the vector
#: collection is the same, but the match model is not.
TOKEN_SOURCE = "neo4j+token-index"


async def _token_backoff(
    client: object,
    project_id: str,
    query: str,
    limit: int,
    *,
    line: ReaderLine,
) -> tuple[dict[str, Any] | None, dict[str, str] | None]:
    """The identifier-token index, consulted ONLY because the lexical path came back empty.

    ## Backoff rather than fusion, and the choice was measured

    Both were scored on `ts_clean_arch_identifier_retrieval` — 10 identifier-shaped questions
    over camelCase TypeScript:

    | metric    | lexical | token | RRF fused | backoff |
    |-----------|---------|-------|-----------|---------|
    | recall@1  | 0.617   | 0.700 | 0.700     | 0.717   |
    | recall@10 | 0.850   | 0.750 | 0.950     | 0.950   |
    | MRR       | 0.850   | 0.850 | 0.864     | 0.950   |

    Backoff wins on every metric and loses no question; fusion drops `q-abbrev-repo` from 1.000
    to 0.143, which the aggregate hides and the per-question print shows.

    What settled it: on the one question the lexical path cannot answer — `find_by_user_id`
    against code that says `findByUserId` — it returned ZERO rows, while on the other nine it
    returned 1 to 27. A mechanism that fires only on emptiness therefore catches exactly its
    case and cannot alter a question the lexical path already answered.

    Returns ``(answer, None)`` when the index answered, ``(None, None)`` when it had nothing to
    add, and ``(None, marker)`` when it did not answer: this is an improvement, not a
    dependency, so a broken token index never fails the call — and the empty page it leaves
    declares that the index was not read (ADR-204) rather than reading as "nothing matched".
    """
    try:
        data = await client.token_search(project_id, query, limit=limit, line=line)  # type: ignore[attr-defined]
    except Exception as exc:  # noqa: BLE001 - declared by the caller, never a raise
        logger.warning("token-index backoff unavailable for %r: %s", query, exc)
        return None, degraded_marker("token_index", "", exc)

    rows = data.get("results") or []
    if not rows:
        return None, None
    logger.info("token-index backoff answered %r with %d rows", query, len(rows))
    return {"query": query, "total": len(rows), "results": rows}, None


def _diversified(result: dict[str, Any], limit: int) -> dict[str, Any]:
    """Cap a search page per file and backfill it to ``limit`` (AM-4.3).

    Over-fetching is what makes the backfill possible: asking for exactly ``limit`` rows
    and then capping per file would leave the page short precisely when the top rows all
    come from one file — the case the cap exists for.

    A held-back row is reported as ``diversified_omitted`` rather than dropped quietly,
    because "one file had more" is something the caller can act on: narrow the query, or
    search that file directly.
    """
    rows = result.get("results") or []
    kept, suppressed = diversify(rows, group_of=group_key_for_entity, limit=limit)
    out = {**result, "results": kept}
    if suppressed:
        out["diversified_omitted"] = suppressed
    return out


#: Regex syntax whose meaning is lost when the pattern is read as literal text — what a caller
#: writing for ripgrep's default (a pattern IS a regex) puts in one: an unescaped alternation, a
#: class escape, a wildcard run, an inline group. Measured 2026-09-28 over the host-job
#: transcripts: every literal-mode call carrying one of these found nothing, 20 of 20.
#:
#: What it deliberately does NOT count: a bare `.`, `(`, `[` or `$`. Those are how LITERAL searches
#: for `config.get`, `foo(` or `args[0]` look, and reading such a pattern as a regex answers a
#: different question than the one asked.
_REGEX_SYNTAX = re.compile(r"(?<!\\)\||\\[bBdDwWsS]|\.[*+]|\(\?")


def _reads_as_a_regex(pattern: str) -> bool:
    """Whether a literal pattern was, by its own syntax, written to be a regex."""
    return bool(_REGEX_SYNTAX.search(pattern))


@mcp.tool()
async def grep_code(
    pattern: str,
    project: str | None = None,
    glob: str = "*.py",
    limit: int = 50,
    context_lines: int = 0,
    regex: bool = False,
    case: str = "smart",
    max_matches_per_file: int = 10,
) -> str:
    """Call for exact-text or regex hits in source files when you DO know the text — the server-side grep.

    Use this for finding specific strings, TODOs, imports, or any text
    that appears in source code. For finding entities by name/FQN, use
    search_code instead.

    Matching: literal text by default; set regex=true for Python regex
    syntax. A literal search that finds nothing for a pattern written as a
    regex (`A|B`, `\\w`, `.*`) is also run as a regex, and the answer says so
    with read_as="regex". Case follows the smart rule (like ripgrep): an all-lowercase
    pattern matches case-insensitively, any uppercase character makes it
    case-sensitive (so "ODOO_" will NOT match "odoo_id"); override with
    case="sensitive" or case="insensitive". Matches are found within the
    first 8 KiB of a line.

    Results are grouped per file; max_matches_per_file keeps one noisy
    file from eating the whole limit — suppressed files are reported as
    <file ... total="N"> so you can re-run with a narrower pattern or a
    higher cap. On truncation, truncation_reason says why: "limit" (raise
    limit or narrow the pattern), "max_files"/"max_bytes"/"max_walltime"
    (project too large — narrow glob or pattern).

    Args:
        pattern: Literal text (default) or Python regex (regex=true)
        project: Project UUID or name (e.g. directory name). Omit to see available projects.
        glob: File glob, matched from the RIGHT of the path ("*.py", "dags/*.py",
            "src/**/*.py" — "**" spans any number of directories, none included). A leading
            "/" anchors it at the project root, where a path starts with its repository as
            this tool prints it ("/keycloak/services/**/*.java"); only such a glob keeps the
            scan inside that part of a large project
        limit: Maximum matches overall (default 50, max 200)
        context_lines: Lines of context around each match (0-5, default 0)
        regex: Treat pattern as a Python regex instead of literal text
        case: "smart" (default), "sensitive", or "insensitive"
        max_matches_per_file: Cap matches per file (default 10, 0 = no cap)
    """
    project_id = await resolve_project(project)
    client = get_client()
    # Normalize instead of erroring: LLM callers routinely capitalize enum
    # values ("Smart") or overshoot ranges; a 422 round-trip helps nobody.
    case_normalized = case.strip().lower()
    if case_normalized not in ("smart", "sensitive", "insensitive"):
        case_normalized = "smart"
    search: dict[str, Any] = {
        "glob": glob,
        "limit": max(1, min(limit, 200)),
        "context_lines": max(0, min(context_lines, 5)),
        "case": case_normalized,
        "max_matches_per_file": max(0, min(max_matches_per_file, 200)),
    }
    try:
        data = await client.code_search(project_id, pattern, regex=regex, **search)
    except httpx.HTTPStatusError as exc:
        refusal = _refused_pattern(exc)
        if refusal is None:
            raise
        return f"<error>{xml_text(refusal)}</error>"

    # A literal zero for a pattern written as a regex is the answer to a question nobody meant
    # to ask (see `_REGEX_SYNTAX`). Asked only when that zero is complete: a scan that stopped
    # at its cap would stop again, and a pattern that found something was answered.
    regex_reading: dict[str, Any] | None = None
    if (
        not regex and _reads_as_a_regex(pattern)
        and not data.get("matches") and not data.get("truncated")
    ):
        try:
            regex_reading = await client.code_search(project_id, pattern, regex=True, **search)
        except httpx.HTTPStatusError as exc:
            if _refused_pattern(exc) is None:
                raise
            # Not a valid regex after all — `(a|b`. The literal answer is the whole answer.
            logger.info(
                "grep_code: a %d-character pattern is not a valid regex; "
                "keeping the literal answer", len(pattern),
            )
    return format_code_search(data, regex=regex, regex_reading=regex_reading)


def _refused_pattern(exc: httpx.HTTPStatusError) -> str | None:
    """The gateway's sentence for a pattern it refused (400/422), or None for any other failure."""
    if exc.response.status_code not in (400, 422):
        return None
    try:
        detail = exc.response.json().get("detail", "")
    except ValueError:
        detail = exc.response.text
    return detail.get("message", str(detail)) if isinstance(detail, dict) else str(detail)


@mcp.tool()
async def ask_question(question: str, project: str | None = None) -> str:
    """Call for a question that spans many entities ('which services write to X?') when you do not
    yet know which entity to open. Returns the EVIDENCE the knowledge base holds — graph rows and
    semantic matches fused into one ranking, with their FQNs — not a synthesized answer.

    Nothing here is written by a model: this project does not synthesize answers (ADR-072). You
    are the reader. Use it to find WHERE to look, then follow an FQN with `explore_entity`,
    `brief_me_on` or `get_knowledge` to read the whole thing.

    An empty result is a FACT about this project's index, and the answer says which path it was
    routed down so you can widen deliberately rather than guess.

    Args:
        question: Question about the project architecture
        project: Project UUID or name (e.g. directory name). Omit to see available projects.
    """
    project_id = await resolve_project(project)
    client = get_client()
    result = await client.query(project_id=project_id, question=question, line=await read_line(client, project_id))
    return format_answer(result)

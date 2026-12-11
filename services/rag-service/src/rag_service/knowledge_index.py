"""Knowledge-entry vector indexing — owned by rag-service, not api-gateway.

Encapsulates the chunk text format, the chunk-type mapping, and the
upsert/delete calls into vector-service. api-gateway thin-proxies to the
RPCs in :mod:`rag_service.servicer`; the business rules live here.
"""

from __future__ import annotations

import json
import logging
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol

from ai_council_proto.ai_council.common.v1 import Fqn
from ai_council_proto.ai_council.graph.v1 import (
    GraphServiceStub,
    KnowledgeRevisionBodiesRequest,
    ListKnowledgeRequest,
    ProjectEntityRequest,
)
from ai_council_proto.ai_council.vector.v1 import (
    DeletePointsRequest,
    ListPointHashesRequest,
    UpsertRequest,
    VectorPoint,
    VectorServiceStub,
)
from ai_council_shared.branch_vocabulary import BRANCH_ALL
from ai_council_shared.degradation import Fetched, degraded_marker
from ai_council_shared.embedding_text import (
    cap_embedding_text,
    embedding_text_hash,
    join_embedding_parts,
    max_chars_for,
)
from ai_council_shared.grpc_client import (
    close_channel_safely,
    create_channel,
    create_stub,
    stub_for_channel,
)
from ai_council_shared.identifier_tokens import (
    BODY_TERM_COUNTS_FIELD,
    BODY_TERMS_FIELD,
    SECTION_WORDS_FIELD,
)
from ai_council_shared.knowledge_ids import knowledge_point_id
from ai_council_shared.knowledge_visibility import REVISION_FIELD
from ai_council_shared.point_hashes import point_hashes
from ai_council_shared.subject_terms import (
    INDEX_LIMIT,
    section_heading_words,
    subject_terms_ranked,
)
from ai_council_shared.vector_collections import KNOWLEDGE_COLLECTION

from rag_service.config import settings

if TYPE_CHECKING:
    from grpclib.client import Channel

logger = logging.getLogger(__name__)

#: Hash-page size. Mirrors the analysis pipeline's: 10k {id, hash} pairs is about a
#: megabyte on the wire, and an unbounded unary response is the truncation class that
#: bit the vectorize read in July 2026.
_HASH_PAGE_SIZE = 10_000

#: Where knowledge entries live. Named by the shared registry, so the readers that search
#: it are derived from the same constant that the writer uses — four hand-written reader
#: lists had independently omitted this collection (AF-144).
_KNOWLEDGE_COLLECTION = KNOWLEDGE_COLLECTION

# Maps the entry type the operator picked to the Qdrant payload bucket.
# Decisions are tagged "adr" so RAG retrieval can score architectural
# rationale higher; everything else falls into the generic insight bucket.
_TYPE_TO_CHUNK: dict[str, str] = {
    "decision": "adr",
    "diagram": "insight",
    "note": "insight",
    "changelog": "insight",
}


def knowledge_embedding_text(*, title: str, entry_type: str, content: str) -> str:
    """The text of a knowledge entry that goes to the embedder.

    A named function rather than an f-string at the call site, so that it can be executed by
    the gate that holds every embedding-text producer to the contract in
    `ai_council_shared.embedding_text` — an inline literal can only be checked by reading it,
    and reading it is what failed here for as long as it existed.

    ## Why the FQN is gone and the body is not used

    It used to lead: `f"KnowledgeEntry: {fqn} | title: {title} | type: {t} | {content}"`. With a
    real FQN that prefix is **111 of the 160 characters** the embedder is given, so 49
    characters of title survived and the body never arrived at all. What the vector then
    encoded was mostly a UUID — identical in shape for every entry in the base.

    Measured on the live corpus (987 entries, 6585 code/structure/quality rows alongside):

    | format | R@5 across all collections | R@10 | MRR | cosine of two UNRELATED entries |
    |---|---|---|---|---|
    | the old one | 0.458 | 0.458 | 0.512 | **0.751** |
    | title + type + body | 0.500 | 0.583 | 0.383 | 0.606 |
    | title only | 0.417 | 0.500 | 0.294 | 0.603 |
    | **title + type (this)** | **0.500** | **0.583** | **0.452** | **0.617** |

    ## The body is back, because the cap it was dropped under is gone

    It was dropped when the cap was a global 160: the median title here is 83 characters, so a
    body bought ~60 characters of whatever the entry opens with — usually a heading — and
    measured, that diluted. The docstring said in capitals that this was a decision AT THAT CAP
    and asked for a re-measurement if the cap ever moved. AF-197 moved it (the cap is a
    property of the collection now, and this collection's is 512), and the re-measurement was
    run rather than assumed:

    | cap | text | query | R@10 | R@50 | MRR | median rank |
    |---:|---|---|---:|---:|---:|---:|
    | 160 | title + type | bare | 0.458 | 0.458 | 0.260 | 3 |
    | 160 | title + type + body | bare | 0.458 | 0.542 | 0.250 | 6 |
    | 512 | title + type + body | bare | 0.500 | 0.625 | 0.319 | 3 |
    | **512** | **title + type + body** | **prefixed** | **0.500** | **0.708** | 0.315 | **3** |

    So the body earns its place once there is room for it, and only then: at 160 it still costs
    MRR and pushes the median rank from 3 to 6, exactly as the old measurement said.

    Method and limits: `knowledge/note/8075a89a09e54fa6bd73ca871958e761`; the
    sweep that produced the table is `tests/integration/test_knowledge_retrieval_sweep.py`,
    which anyone with a stand can re-run — the previous version of this decision was made by a
    script that no longer exists.

    `type` earns its ~15 characters: it is the difference between "the decision about X" and
    "the changelog mentioning X", and questions are routinely asked in those words.

    ## What else the old prefix was doing

    Two unrelated entries sat at cosine 0.751 — above a typical good code match (0.71–0.75).
    The knowledge curator (removed with KC-2.21) clustered duplicates on exactly these vectors,
    and its single-link clustering "merged 582 of 594 entries into one component" and had to be
    replaced by leader clustering to survive it. That was the shared prefix, not a base full of
    duplicates: with this format the share of pairs above 0.85 falls from 1.29% to 0.04%, and
    the pairs that remain are real near-duplicates ("Conventions page UI: unified
    master-detail + inline edit" against "Knowledge + Conventions pages UI: unified
    master-detail + inline edit", 0.975).
    """
    return join_embedding_parts(
        title, f"type: {entry_type}" if entry_type else "", content,
    )


def knowledge_point_text(*, title: str, entry_type: str, content: str) -> str:
    """Exactly the text stored for a knowledge entry — produced, then capped.

    ONE function because there are two askers and they must never disagree: `index` hashes
    what it stores, and `stale_fqns` re-derives that hash to decide whether a stored vector is
    still current. While the cap lived downstream in `vector-service` both of them hashed the
    UNCAPPED text, so they agreed by accident; the moment the cap became part of the identity
    (AF-221) a second copy of these two steps would have made every entry permanently stale —
    the writer storing hash(capped) and the reader expecting hash(uncapped), forever.
    """
    return cap_embedding_text(
        knowledge_embedding_text(title=title, entry_type=entry_type, content=content),
        _KNOWLEDGE_COLLECTION,
    )


#: Deadline for one body fetch during a refresh. A refresh is a background maintenance pass, and
#: a graph-service that has stopped answering must cost it a late refresh, never a hung pass.
_BODY_RPC_DEADLINE = 30.0

#: Stale entries one refresh rebuilds at most (KC-2.21). Each costs a body read and an embedding,
#: so an embedding-format change — every entry stale at once — is spread over hourly passes
#: rather than spent in one: at ten times the largest base, 45 passes, each bounded.
REFRESH_LIMIT = 500


def text_address(row: Mapping[str, Any]) -> str:
    """The address of the text a listed row stands for, which its point is keyed on: a revision's own address
    (``<entry fqn>@<n>``), else the entry's fqn — its head."""
    return str(row.get("revision") or row.get("fqn") or "")


@dataclass(frozen=True)
class RefreshOutcome:
    """What one refresh of a project's knowledge vectors did, and the population it judged — its TEXTS: each listed
    entry's own (the head) and each of its revisions holding a text, every one with a point of its own.

    ``failure`` non-empty means staleness could not be judged at all — the counts then say
    nothing about the project, and nothing was rebuilt. "Could not check" is never "nothing
    stale".
    """

    entries: int = 0
    stale: int = 0
    rebuilt: int = 0
    #: Left stale: the body could not be read, or is empty. The next refresh retries.
    skipped: int = 0
    #: Left stale: writing the vector failed. The next refresh retries.
    failed: int = 0
    #: Stale entries past the limit, left for the next refresh.
    deferred: int = 0
    failure: str = ""


#: What a stored knowledge point CONTAINS, as an identity. Bumped whenever the point's shape
#: changes in a way a reader can see — not just when the embedded TEXT changes.
#:
#: The cap and the model already enter the key through `embedding_text_hash`, because both alter
#: the text. `body_terms` does not: it is payload beside the text, so adding it changed what
#: every point should hold while leaving every freshness key identical. Without this constant the
#: whole base would have kept its old points, correct by their own key, and only entries whose
#: bodies happened to be edited would ever have gained the new field — the silent half-migration
#: that AF-221 recorded for the cap and that this file's own history repeats.
#:
#: v2: identifiers from the body added to the searchable surface (`BODY_TERMS_FIELD`).
#: v3: their use-counts added beside them, so the text index can rank what it matched.
#: v4: the body's own SECTION HEADINGS as words (`SECTION_WORDS_FIELD`). 91.9 % of headings in
#:     this base contain no identifier, so an entry's table of contents had no route to the
#:     lexical index; feeding it lifts heading reachability 0.527 -> 0.941 and leaves 146 -> 22
#:     entries with nothing reachable at all.
_POINT_FORMAT = "v4-section-words"


def knowledge_source_hash(
    *,
    title: str,
    entry_type: str,
    entry_content_hash: str,
) -> str:
    """Identity of the SOURCE a stored knowledge vector should have been built from.

    ## Why this is not the hash of the stored text

    Freshness is decided over the rows of the narrow read (`ListKnowledgeTitles`), **which carry no
    bodies** — deliberately: a read of the whole base cannot afford them. The previous comparison hashed
    `knowledge_point_text(title, type, content)` with `content` taken from those rows, i.e.
    always `""`. So it compared the hash of the text
    actually stored against the hash of a body-less text, and the difference is not staleness.

    Two things followed, and both were measured on this install on 2026-08-23:

    * every entry whose vector DID carry its body was judged stale and rewritten without it —
      734 of 734 points at the time of measurement, a one-way ratchet;
    * every entry already reduced to `title | type` hashed equal and was judged fresh forever —
      1302 of 1326.

    The index the product searches was therefore converging on titles alone, which is precisely
    the failure the same day's retrieval work was chasing from the query side: on 120 blind
    intents built from entry bodies with the title words struck out, the lexical path found the
    source entry in the top 5 once. `title | type` is all it had to match against.

    The fix is to compare something DECIDABLE FROM A ROW. All four inputs ride every
    row: the title, the type, the entry's own ADR-053 body hash, and — folded in
    through `embedding_text_hash` and the explicit cap — the identity of the embedding format.
    A body edit changes `content_hash`; a model or cap change changes the format identity; both
    invalidate, and neither needs the body in hand to notice.

    Stored in the point's `content_hash` payload rather than beside it: that field is read by
    exactly one caller, `stale_fqns` through `ListPointHashes`, so it is the freshness key and
    nothing else. Existing points carry the old-style value, mismatch, and heal once.

    ## The one input that comes from outside, and what an empty one would do

    `entry_content_hash` is the only argument this function cannot derive: it is stamped by
    graph-service (ADR-053) and arrives on the row. If it were ever empty for every entry, every
    key would collapse to the same value per (title, type) and staleness would stop meaning
    anything — quietly, in the direction of "nothing is stale", which is the direction that lets
    a defect live. Measured on the live stand before this shipped: 0 of 975 rows lacked it. The
    invariant belongs to `test_content_hash_invariant.py`, which pins that every writer stamps
    it; this docstring names the dependency so a future reader knows where to look.
    """
    return embedding_text_hash(
        join_embedding_parts(
            title,
            f"type: {entry_type}" if entry_type else "",
            f"body: {entry_content_hash}",
            f"cap: {max_chars_for(_KNOWLEDGE_COLLECTION)}",
            f"format: {_POINT_FORMAT}",
        ),
        _KNOWLEDGE_COLLECTION,
    )


class _ChannelFactory(Protocol):
    # ``host`` is positional-only (PEP 570 ``/``) — the parameter
    # name is an implementation detail of ``create_channel`` and
    # MUST NOT bind callers / test stubs to it.  Without ``/``, pyright
    # enforces parameter-name match for Protocols (PEP 544 §"Callable
    # types"), which would force every test stub to spell the
    # parameter ``host`` instead of accepting an idiomatic ``_``.
    def __call__(self, host: str, /) -> Channel: ...


class KnowledgeIndexer:
    """Maintains the Qdrant index for knowledge entries.

    Every vector-service stub here is built with `stub_for_channel` — case 1 of «A budgeted RPC sets
    its own transport deadline»: a plain unary with no application-level budget anywhere in the path,
    so it takes the generic default. Without a deadline a half-open HTTP/2 connection hangs
    the awaiting coroutine forever — and a re-index pass walks a whole project, so it would
    hang the pass rather than one entry. The graph-service stubs come from `create_stub`, with the
    generic deadline for the read of the entries and `_BODY_RPC_DEADLINE` for each body.

    `stub_for_channel` rather than `create_stub` because this module opens its channel through
    an injectable `channel_factory` (the seam its tests drive) and owns its lifetime; the
    deadline still belongs on the STUB, which is the only place `None` can ever mean "no
    deadline" (post-mortem 836b87d2). Per-call `timeout=` was the previous spelling here, from
    when attaching a stub to an existing channel had no sanctioned form at all.
    """

    def __init__(self, channel_factory: _ChannelFactory | None = None) -> None:
        # Tests inject a fake factory; production uses the shared helper.
        self._make_channel = channel_factory or create_channel

    async def index(
        self,
        *,
        project_id: str,
        fqn: str,
        title: str,
        content: str,
        entry_type: str,
        entry_content_hash: str = "",
        revision: str = "",
    ) -> str:
        """Upsert a knowledge entry's vector. Returns the point id.

        `entry_content_hash` is the entry's own ADR-053 body hash, and it is what the stored
        freshness key is derived from — see :func:`knowledge_source_hash`. A caller that does
        not have it leaves the point WITHOUT a key, which the next `reindex` reads as stale and
        rebuilds once. Absent rather than guessed: a key computed from something other than the
        row would disagree with `reindex` forever, which is the failure mode this replaces.

        `revision` names the text when it is a revision of the entry written on another line (ADR-233, BR-D7):
        the point is the revision's own — its id from the revision's address, the address in `REVISION_FIELD` —
        and `fqn` stays the entry's, so every reader that names a row by its entry still does. A reader hands
        such a point on only to a reader that gets that revision (`knowledge_visibility.admitted`). The hourly
        refresh rebuilds it as it rebuilds an entry's (`_list_entries` names every revision holding a text), so a
        revision no write road indexed — the head's text an edit kept, a restore — gets its point there.
        """
        text = knowledge_point_text(title=title, entry_type=entry_type, content=content)
        chunk_type = _TYPE_TO_CHUNK.get(entry_type, "insight")
        point_id = knowledge_point_id(revision or fqn)
        # The body's identifiers, so the text index can answer a name that lives in the body.
        #
        # Measured before this existed: a query that is one identifier used three or more times
        # in an entry's body and absent from its title found that entry at R@10 0.283, against
        # 0.750 for prose questions on the same index. `search_tokens` reads name/title/FQN-tail
        # and never a body, so the lexical half could not see those names at all, while the
        # vector half is poor on a single token — nothing answered the commonest shape of
        # question an agent asks.
        #
        # Filled HERE and not derived in `stamp_search_tokens`, against that module's own rule,
        # for a reason it states: the stored text is capped at 512 characters and 11.6 % of
        # entries carry no identifier inside that window. Only this writer holds the whole body.
        body_terms = subject_terms_ranked(content, limit=INDEX_LIMIT)
        # An entry's own section headings, which `_IDENTIFIER` cannot see: 91.9 % of the 4 843
        # headings in this base yield no identifier-shaped term, so a body's table of contents
        # had no route to the lexical index at all. Filled here for the same reason `body_terms`
        # is — only this writer holds the whole body, and the stored text is capped at 512.
        section_words = section_heading_words(content)
        metadata = {
            "project_id": project_id,
            "chunk_type": chunk_type,
            "fqn": fqn,
            "title": title,
            "type": entry_type,
            **({REVISION_FIELD: revision} if revision else {}),
        }
        if section_words:
            metadata[SECTION_WORDS_FIELD] = " ".join(section_words)
        if body_terms:
            metadata[BODY_TERMS_FIELD] = " ".join(t.term for t in body_terms)
            # Counts travel beside the terms, for the reader that ranks rather than matches.
            metadata[BODY_TERM_COUNTS_FIELD] = " ".join(
                f"{t.term}:{t.count}" for t in body_terms
            )
        if entry_content_hash:
            # The freshness key. See `knowledge_source_hash` for why this is the identity of
            # the SOURCE row and not of the text stored beside it.
            metadata["content_hash"] = knowledge_source_hash(
                title=title, entry_type=entry_type, entry_content_hash=entry_content_hash,
            )

        channel = self._make_channel(settings.vector_service_host)
        try:
            stub = stub_for_channel(VectorServiceStub, channel)
            await stub.upsert(
                UpsertRequest(
                    collection_name=_KNOWLEDGE_COLLECTION,
                    points=[
                        VectorPoint(
                            id=point_id,
                            fqn=Fqn(value=fqn),
                            text=text,
                            metadata=metadata,
                        ),
                    ],
                ),
            )
        finally:
            await close_channel_safely(channel)

        logger.debug("indexed knowledge entry: project=%s fqn=%s", project_id, fqn)
        return point_id


    async def stale_fqns(
        self,
        *,
        project_id: str,
        entries: Sequence[Mapping[str, Any]],
    ) -> Fetched[list[str]]:
        """The texts whose stored vector was built from text the producer no longer emits, by `text_address`: an
        entry's fqn for its head, a revision's address for a revision — each judged at its own point.

        Answered by comparing hashes, never by re-embedding: embedding is the slowest step in
        this system and the whole point of storing the hash is not to pay it to find out.

        An entry with NO stored hash is stale. That is the migration case and it is the
        common one right now — every knowledge vector written before AF-143 predates the
        hash — and treating "unknown" as "current" would leave exactly those behind, which is
        the class of decision this programme keeps finding (`unknown is not zero`).

        A vector-service that cannot be read yields an EMPTY list with the failure attached,
        never a bare one. Re-embedding a whole base because a peer blinked is a far worse
        failure than a late refresh — so the list stays empty and `reindex` still does
        nothing — but the two answers must remain distinguishable: "no vector is stale" said
        about a check that never ran is the swallow this base keeps finding.
        """
        if not entries:
            return Fetched.ok([])

        stored: dict[str, str] = {}
        channel = self._make_channel(settings.vector_service_host)
        try:
            stub = stub_for_channel(VectorServiceStub, channel)
            page_offset = ""
            while True:
                resp = await stub.list_point_hashes(
                    ListPointHashesRequest(
                        collection_name=_KNOWLEDGE_COLLECTION,
                        project_id=project_id,
                        page_size=_HASH_PAGE_SIZE,
                        page_offset=page_offset,
                    ),
                )
                stored.update(point_hashes(resp))
                page_offset = resp.next_page_offset
                if not page_offset:
                    break
        except Exception as exc:
            logger.warning(
                "Could not read knowledge point hashes for project=%s — "
                "skipping the refresh rather than re-embedding the whole base",
                project_id, exc_info=True,
            )
            # Built directly rather than through `Fetched.failed`, whose payload type is
            # the list-of-rows shape most sections carry; this one carries FQNs.
            return Fetched(
                entries=[],
                degraded=degraded_marker("vector_freshness", project_id, exc),
            )
        finally:
            await close_channel_safely(channel)

        stale: list[str] = []
        for entry in entries:
            address = text_address(entry)
            if not address:
                continue
            wanted = knowledge_source_hash(
                title=str(entry.get("title") or ""),
                entry_type=str(entry.get("type") or ""),
                entry_content_hash=str(entry.get("content_hash") or ""),
            )
            if stored.get(knowledge_point_id(address)) != wanted:
                stale.append(address)
        return Fetched.ok(stale)

    async def refresh(self, *, project_id: str, limit: int = REFRESH_LIMIT) -> RefreshOutcome:
        """List the project's knowledge and rebuild the vectors that are stale, at most ``limit``.

        Asked by the hourly vector index reconcile (ADR-191, through `RefreshKnowledgeVectors`);
        the nightly curator sweep that asked before was removed with the curator (KC-2.21).

        **What it does not see.** The population is what the listing lists for `branch="*"`, with the revisions
        holding a text of those entries: drafts nobody approved and entries the delivery predicate refuses (another
        stand's pending work, a dead branch's knowledge under a reused name) are not listed, so neither their vectors
        nor their revisions' are refreshed here — they heal only when written again. It removes nothing: the points of
        an entry gone from the graph, its revisions' included (they name the entry's fqn), are the index reconcile's
        (ADR-191).
        """
        listed = await self._list_entries(project_id)
        if listed.degraded is not None:
            return RefreshOutcome(failure=(
                f"the project's knowledge could not be listed: {listed.degraded['detail']}"
            ))
        return await self.reindex(project_id=project_id, entries=listed.entries, limit=limit)

    async def _list_entries(self, project_id: str) -> Fetched[list[dict[str, Any]]]:
        """Every entry the listing lists for the project on every branch, as fqn, title, type and content hash, then
        every revision holding a text of those entries, as the same four and its address (``revision``, BR-4.5) — a
        reader on a line is handed a revision's text, and its point is judged like the head's. A failure of either
        read fails the whole: half a population judged is not "the rest is fresh".

        One call of the narrow read (`ListKnowledgeTitles`, KR-55): the listing's own selection for the same request,
        four properties of each entry, one statement — not the listing, whose pages each carried review positions
        and re-read the selection (3 415 394 store accesses a call for ai_council on 2026-11-18). Asked of the graph
        itself, never through the titles the panel holds for two minutes (`knowledge_access`): freshness is judged
        on today's content hash.

        Case 1 of «A budgeted RPC sets its own transport deadline»: `ListKnowledgeRequest` carries no budget and this
        runs in rag-service's server, not in an activity, so the stub keeps the generic deadline as a liveness guard.
        The activity that asks for the refresh bounds the whole RPC by what is left of its pass, a longer cap.
        """
        stub, channel = create_stub(GraphServiceStub, settings.graph_service_host)
        try:
            asked = ListKnowledgeRequest(project_id=project_id, branch=BRANCH_ALL)
            resp = await stub.list_knowledge_titles(asked)
            entries = json.loads(resp.json_payload or "{}").get("entries") or []
            revised = await stub.list_knowledge_revision_titles(asked)
            revisions = json.loads(revised.json_payload or "{}").get("revisions") or []
            return Fetched.ok([
                *(e for e in entries if isinstance(e, dict) and e.get("fqn")),
                *(r for r in revisions if isinstance(r, dict) and r.get("fqn") and r.get("revision")),
            ])
        except Exception as exc:
            logger.warning("Knowledge refresh: reading project=%s failed", project_id, exc_info=True)
            return Fetched.failed("knowledge_listing", project_id, exc)
        finally:
            await close_channel_safely(channel)

    async def reindex(
        self,
        *,
        project_id: str,
        entries: Sequence[Mapping[str, Any]],
        limit: int | None = None,
    ) -> RefreshOutcome:
        """Re-index the entries whose stored vector is stale, at most ``limit`` of them.

        A hash read that failed ends it with a ``failure`` and rebuilds nothing, rather than
        re-embedding a whole base because a peer blinked. Stale entries are taken in the order
        given; those past ``limit`` are counted as ``deferred``.

        Best-effort per text: one unindexable text must not stop the rest, and the point id is derived from its
        address (`text_address`), so a later run upserts the same point and closes the gap.
        """
        checked = await self.stale_fqns(project_id=project_id, entries=entries)
        if checked.degraded is not None:
            return RefreshOutcome(entries=len(entries), failure=(
                f"the stored vectors' hashes could not be read: {checked.degraded['detail']}"
            ))
        stale_list = checked.entries
        chosen = set(stale_list[:limit] if limit else stale_list)
        if not chosen:
            return RefreshOutcome(entries=len(entries), stale=len(stale_list))

        bodies = await self._bodies_of(project_id=project_id, entries=entries, chosen=chosen)
        done: Counter[str] = Counter()
        for entry in entries:
            if (address := text_address(entry)) in chosen:
                done[await self._rebuild(project_id=project_id, entry=entry, body=bodies.get(address))] += 1
        result = RefreshOutcome(
            entries=len(entries), stale=len(stale_list), rebuilt=done["rebuilt"], skipped=done["skipped"],
            failed=done["failed"], deferred=len(stale_list) - len(chosen),
        )
        logger.info(
            "Knowledge re-index: project=%s stale=%d rebuilt=%d skipped=%d failed=%d deferred=%d",
            project_id, result.stale, result.rebuilt, result.skipped, result.failed,
            result.deferred,
        )
        return result

    async def _bodies_of(
        self, *, project_id: str, entries: Sequence[Mapping[str, Any]], chosen: set[str],
    ) -> dict[str, str]:
        """The bodies of the ``chosen`` texts by address: the heads' through `GetKnowledge`, the revisions' in one read.

        Fetched HERE rather than taken from the rows: the rows carry none, and re-indexing from a row means writing
        `title | type` over a vector that had the body in it. That is what this pass was doing — 734 of 734
        body-carrying points were queued for exactly that rewrite on 2026-08-23.
        """
        revised = {text_address(e) for e in entries if e.get("revision")}
        return {
            **await self._fetch_bodies(project_id=project_id, fqns=sorted(chosen - revised)),
            **await self._fetch_revision_bodies(project_id=project_id, revisions=sorted(chosen & revised)),
        }

    async def _rebuild(self, *, project_id: str, entry: Mapping[str, Any], body: str | None) -> str:
        """Write one stale text's point from its row and ``body``: ``"rebuilt"``, ``"skipped"`` or ``"failed"``.

        A body that would not load (``None``) is NOT an empty body. Writing the point anyway would stamp it with the
        current freshness key and retire it from every future sweep — the text would look healthy and be searchable by
        its title alone, permanently. Skipping leaves it stale, so the next run retries.
        """
        address = text_address(entry)
        if body is None:
            logger.warning("Re-index skipped for %s — body unreadable", address)
            return "skipped"
        try:
            await self.index(
                project_id=project_id,
                fqn=str(entry.get("fqn") or ""),
                title=str(entry.get("title") or ""),
                content=body,
                entry_type=str(entry.get("type") or ""),
                entry_content_hash=str(entry.get("content_hash") or ""),
                revision=str(entry.get("revision") or ""),
            )
        except Exception:
            logger.warning("Re-index failed for %s", address, exc_info=True)
            return "failed"
        return "rebuilt"

    async def _fetch_bodies(
        self,
        *,
        project_id: str,
        fqns: Sequence[str],
    ) -> dict[str, str]:
        """Bodies for the entries about to be rebuilt, best-effort, keyed by FQN — each the HEAD's text, read for every
        branch (`BRANCH_ALL`): the point keyed on the entry's fqn holds the head. A read with no branch is the
        default branch's view, and where the default line edited an entry merged from a branch it hands over that
        revision's text — written into the head's point, a reader of the head's line would be handed it (BR-4.5).

        An entry missing from the result is one whose body could not be read, and the caller
        must treat that as "do not touch this point" rather than "the body is empty" — the two
        are indistinguishable downstream once a vector has been written.

        An entry whose body is genuinely empty is also absent here, and that is the same
        answer for a different reason: there is nothing to rebuild, and the stored point is
        already `title | type`. Leaving it stale costs one comparison a night.
        """
        if not fqns:
            return {}
        bodies: dict[str, str] = {}
        stub, channel = create_stub(
            GraphServiceStub, settings.graph_service_host, timeout=_BODY_RPC_DEADLINE,
        )
        try:
            for fqn in fqns:
                try:
                    resp = await stub.get_knowledge(
                        ProjectEntityRequest(project_id=project_id, fqn=fqn, branch=BRANCH_ALL),
                    )
                    content = str(json.loads(resp.json_payload).get("content") or "")
                except Exception:
                    logger.warning("Body unreadable for %s", fqn, exc_info=True)
                    continue
                if content:
                    bodies[fqn] = content
        finally:
            await close_channel_safely(channel)
        return bodies

    async def _fetch_revision_bodies(
        self,
        *,
        project_id: str,
        revisions: Sequence[str],
    ) -> dict[str, str]:
        """Bodies for the revisions about to be rebuilt, keyed by address, in one read (`GetKnowledgeRevisionBodies`).

        Absent from the answer, as in `_fetch_bodies`, means "do not touch this point": a read that failed, a
        revision that is gone, an empty body. The deadline is the body read's, `_BODY_RPC_DEADLINE`.
        """
        if not revisions:
            return {}
        stub, channel = create_stub(
            GraphServiceStub, settings.graph_service_host, timeout=_BODY_RPC_DEADLINE,
        )
        try:
            resp = await stub.get_knowledge_revision_bodies(
                KnowledgeRevisionBodiesRequest(project_id=project_id, revisions=list(revisions)),
            )
            named = json.loads(resp.json_payload or "{}").get("revisions") or {}
        except Exception:
            logger.warning("Revision bodies unreadable for project=%s", project_id, exc_info=True)
            return {}
        finally:
            await close_channel_safely(channel)
        return {str(address): str(body) for address, body in named.items() if body}

    async def remove(
        self,
        *,
        project_id: str,
        fqns: list[str],
    ) -> int:
        """Delete vectors for a set of knowledge entries.

        Safe to call with an empty list, with FQNs that have no
        corresponding Qdrant point, or against a collection that was
        never created — vector-service treats all of these as no-ops.
        """
        if not fqns:
            return 0

        point_ids = [knowledge_point_id(f) for f in fqns]
        channel = self._make_channel(settings.vector_service_host)
        try:
            stub = stub_for_channel(VectorServiceStub, channel)
            resp = await stub.delete_points(
                DeletePointsRequest(
                    collection_name=_KNOWLEDGE_COLLECTION,
                    point_ids=point_ids,
                ),
            )
        finally:
            await close_channel_safely(channel)

        logger.debug(
            "removed knowledge vectors: project=%s count=%d",
            project_id,
            resp.deleted_count,
        )
        return resp.deleted_count

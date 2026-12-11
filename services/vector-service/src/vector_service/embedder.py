from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor

from ai_council_shared.embedding_model import EmbeddingModel, every_model_in_use, model_for
from ai_council_shared.embedding_text import as_document_for, as_query_for, cap_embedding_text
from fastembed import TextEmbedding

from vector_service.config import settings
from vector_service.model_sources import register_if_custom

logger = logging.getLogger(__name__)

#: Texts per call into a model, and per turn on the embedding thread. Every model shares ONE thread,
#: so a call is how long everything behind it waits — a search question included. Measured
#: 2026-10-08 on the stand host (8 intra-op threads, the knowledge collection's 512-character texts):
#: `multilingual-e5-large` 1.0 s for 4 texts, 2.0 s for 8, 101 s for 256; a 200-text page of code on
#: `bge-small-en-v1.5` held the thread ~4 s. Small calls are not dearer per text — 258 ms at 4 against
#: 394 at 256 on e5, 7.7 ms at 8 against 18.9 at 200 on bge — because a batch pads to its longest text.
DOCUMENT_SLICE = 4


def _resolve_embedding_threads() -> int:
    """Resolve the ONNX intra-op thread count for embedding.

    ``settings.embedding_threads == 0`` means auto: ``min(8, cpu_count)``.
    Past ~8 threads ONNX oversubscribes on the short texts this pipeline
    embeds (sync overhead > parallel gain) — see ``config.embedding_threads``.
    A positive override is honoured verbatim.
    """
    configured = settings.embedding_threads
    if configured > 0:
        return configured
    return min(8, os.cpu_count() or 8)


class Embedder:
    """Wrapper around fastembed, holding one model per model NAME in use.

    ## There is no `embed()` here, and that is the design (AF-196)

    These models are ASYMMETRIC: a card prescribes one thing in front of a query and something
    else — often nothing — in front of a document. For as long as this class had one unnamed
    `embed()`, both sides went through it and every cosine the system computed was a symmetric
    number from an asymmetric model — worth a measured 25% of R@5 on the live corpus.

    A prefix could have been added inside a single `embed()` guarded by a boolean. It is two
    methods instead because the defect was never "we forgot a string": it was that the call
    site did not have to say which side it was on, so nobody noticed there were two. Method
    names make the side part of the call rather than part of the caller's memory, and
    `tests/unit/test_vector/test_the_model_is_called_by_side.py` executes that.

    ## Why the model is chosen by COLLECTION and not held as one instance (AF-260)

    Every public method here already took a `collection`, because the character cap is a
    property of one (ADR-080(b)). The model is the other half of that identity
    (`ai_council_shared.embedding_model`), so it is resolved the same way and cached by name —
    two collections naming the same model share one loaded model, and a collection that names
    a different one gets a different model without any caller changing.

    This is what lets the knowledge collection sit on a multilingual model while `code_elements`
    stays on the incumbent: those are two different retrieval problems (bilingual prose against
    identifier-shaped code) and two different re-index costs, ~1500 points against ~190 000.

    Embedding is CPU-bound (ONNX) and the model already parallelises across its intra-op threads
    per call, so the async wrappers run it on dedicated single-worker threads — the gRPC event loop
    stays free — and there are exactly TWO lanes:

    * **stored texts** (`embed_documents_async`) on one thread, a `DOCUMENT_SLICE` at a time, so N
      writers interleave by slice and no batch holds a page's worth of memory;
    * **search questions** (`embed_queries_async`) on their own thread, so a question never queues
      behind stored texts. One shared thread bounded its wait by one slice, and the live move of
      the knowledge collection (2026-10-08, e5-large, 4 intra-op threads, a slice ~2 s) showed that
      is not enough: knowledge searches answered at a median of 567 ms and up to 3.2 s, code searches
      up to 4.4 s, against ~0.15 s before the move.

    Two lanes, not one per model and not a pool: a question's own compute is 5–40 ms, so at most
    one question and one slice share the CPU, never N all-core calls. Calling one loaded model from
    both lanes at once is safe: fastembed configures the tokenizer once at load and a call only
    reads it, and onnxruntime's `InferenceSession.run` is thread-safe.
    """

    def __init__(self) -> None:
        self._models: dict[str, TextEmbedding] = {}
        #: The models readiness waits for — the registry's, plus whatever serves a collection.
        self._required: set[str] = {m.name for m in every_model_in_use()}
        # One worker per lane on purpose — see class docstring.
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="embed-documents")
        self._query_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="embed-queries")

    def warmup(self, serving: Sequence[EmbeddingModel] = ()) -> None:
        """Force every model this deployment will need, now.

        Fail-fast at startup rather than on the first request, and ALL of them rather than the
        default one: a second model that only loads when the knowledge collection is first
        searched would turn a missing model file into a runtime error on a user's question
        instead of a container that refuses to come up. ``serving`` adds the models that built the
        generations serving each collection (ADR-199) — during a move between models that is a
        model the registry no longer names, and the collection is unusable without it.
        """
        self._required = {m.name for m in (*every_model_in_use(), *serving)}
        for name in self._required:
            self._load(name)

    def _load(self, name: str) -> TextEmbedding:
        """The one place a model is constructed, keyed by name so collections can share one."""
        model = self._models.get(name)
        if model is None:
            threads = _resolve_embedding_threads()
            logger.info("Loading embedding model: %s (intra-op threads=%d)", name, threads)
            register_if_custom(name)
            model = TextEmbedding(model_name=name, threads=threads)
            self._models[name] = model
            logger.info("Embedding model loaded: %s", name)
        return model

    @property
    def is_ready(self) -> bool:
        """True once every model this deployment needs has been loaded.

        All of them, not any of them: readiness that goes green while the knowledge collection's
        model is still absent promises a capability the process does not have.
        """
        return all(name in self._models for name in self._required)

    def _embed_capped(
        self, texts: Sequence[str], collection: str, model: EmbeddingModel,
    ) -> list[list[float]]:
        """Embed already-side-resolved texts, truncating each to ``collection``'s cap.

        Private, and deliberately so: this is the only place in the process that can embed a
        text without saying which side it is, and having it reachable by name is exactly how
        the side stopped being asked for. Callers use `embed_documents` / `embed_queries`.

        The cap comes from `ai_council_shared.embedding_text`, keyed by collection, and the
        WRITER has normally applied it already — this is a backstop, not the decision (AF-221).
        It stays because the reason for it is about this process rather than about meaning: the
        model attends to its first ~512 tokens regardless, but an uncapped multi-KB text
        inflates tokenisation *and* pads the whole batch to that length (attention is
        O(seq_len²)), so one pathological text makes the entire 200-row batch tens of times
        slower. A writer that skipped the cap must not be able to do that to everyone else.
        """
        session = self._load(model.name)
        capped = [cap_embedding_text(t, collection) for t in texts]
        # fastembed returns a generator of numpy arrays; its own batch is bounded as well, so a
        # synchronous caller with many texts does not pad and hold them all at once.
        embeddings = list(session.embed(capped, batch_size=DOCUMENT_SLICE))
        return [embedding.tolist() for embedding in embeddings]

    def embed_documents(
        self, texts: Sequence[str], collection: str, model: EmbeddingModel | None = None,
    ) -> list[list[float]]:
        """Embed STORED texts — with whatever the collection's model puts on the document side.

        For `bge` that is nothing, and it is load-bearing rather than an omission: a prefix
        shared by every stored text is a shared head on every vector, which is the AF-143
        defect (unrelated entries at cosine 0.751) rebuilt on purpose.

        It goes through `as_document` anyway, because "nothing" is a fact about ONE model and
        this method serves whichever model the collection names. An `e5` is trained with
        `passage: ` in front of its documents and scores worse without it, so the branch that
        used to be absent here is now a lookup — and a model whose document side is non-empty
        is adopted only with the pairwise-distribution measurement that AF-143 taught this
        project to demand.
        """
        model = model or model_for(collection)
        return self._embed_capped(
            [as_document_for(t, model) for t in texts], collection, model,
        )

    def embed_queries(
        self, texts: Sequence[str], collection: str, model: EmbeddingModel | None = None,
    ) -> list[list[float]]:
        """Embed SEARCH texts — each with the model's query instruction in front.

        `BAAI/bge-small-en-v1.5` is asymmetric and this service called it symmetrically for as
        long as it existed. `ai_council_shared.embedding_text.as_query` carries the wording,
        the measurement (+25% R@5) and the trap about `fastembed.query_embed`.

        The prefix is applied BEFORE the cap, on purpose: it is ~55 characters of the budget,
        and the alternative — capping first — would let a long query push the instruction out
        of the window it exists to open.

        The query is capped by the cap of the collection it is being compared AGAINST: a query
        that outruns the window its documents live in is comparing two different amounts of
        text, which is not a cosine anybody chose.
        """
        model = model or model_for(collection)
        return self._embed_capped(
            [as_query_for(t, model) for t in texts], collection, model,
        )

    @staticmethod
    async def _in_slices(
        lane: ThreadPoolExecutor,
        embed: Callable[[Sequence[str], str, EmbeddingModel | None], list[list[float]]],
        texts: Sequence[str],
        collection: str,
        model: EmbeddingModel | None,
    ) -> list[list[float]]:
        """Run ``embed`` on ``lane`` one `DOCUMENT_SLICE` at a time, in order.

        Each slice is submitted only after the previous one returned, so whatever was queued on the
        lane meanwhile — another writer's slice — runs between them: the lane is never held longer
        than one slice. Not pre-emption: a slice that has started finishes.
        """
        loop = asyncio.get_running_loop()
        texts = list(texts)
        vectors: list[list[float]] = []
        for start in range(0, len(texts), DOCUMENT_SLICE):
            vectors.extend(await loop.run_in_executor(
                lane, embed, texts[start:start + DOCUMENT_SLICE], collection, model,
            ))
        return vectors

    async def embed_documents_async(
        self, texts: Sequence[str], collection: str, model: EmbeddingModel | None = None,
    ) -> list[list[float]]:
        """Async wrapper around :meth:`embed_documents` — runs on the dedicated embed thread so
        the caller's event loop is never blocked by ONNX inference, a slice at a time so writers
        interleave."""
        return await self._in_slices(self._executor, self.embed_documents, texts, collection, model)

    async def embed_queries_async(
        self, texts: Sequence[str], collection: str, model: EmbeddingModel | None = None,
    ) -> list[list[float]]:
        """Async variant of :meth:`embed_queries` — on the question lane, behind no stored text."""
        return await self._in_slices(self._query_executor, self.embed_queries, texts, collection, model)

    async def embed_query_async(
        self, text: str, collection: str, model: EmbeddingModel | None = None,
    ) -> list[float]:
        """One search text, asynchronously. The single-query shape the Search RPC needs."""
        results = await self.embed_queries_async([text], collection, model)
        return results[0]

    @staticmethod
    def dimension(collection: str) -> int:
        """Vector length for ``collection``, from the model that owns it.

        A method taking a collection rather than a property, because with a per-collection
        model there is no single dimensionality of "the embedder" any more, and a property
        that answered anyway would answer for whichever model happened to be the default.
        """
        return model_for(collection).dim

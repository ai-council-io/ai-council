from __future__ import annotations

from ai_council_shared.config import BaseServiceSettings


class Settings(BaseServiceSettings):
    """Configuration for vector-service."""

    service_name: str = "vector-service"
    grpc_port: int = 50053
    http_port: int = 8003

    # Qdrant
    qdrant_url: str = "http://localhost:6333"
    qdrant_api_key: str | None = None
    qdrant_timeout: float = 60.0

    # The MODEL and its DIMENSION used to live here, as `embedding_model` and
    # `embedding_dimension`, which made both settable per installation through
    # `AI_COUNCIL_EMBEDDING_MODEL` / `AI_COUNCIL_EMBEDDING_DIMENSION`. They are gone for exactly
    # the reason the per-text cap below is gone, and it is the same reason twice (AF-270):
    # the model decides what a stored vector MEANS, it now participates in the content hash
    # that decides staleness, and a hash input that one deployment can override gives two
    # stands different identities for the same entry with neither able to tell.
    #
    # They also could not be one value any more: the model is declared PER COLLECTION in
    # `ai_council_shared.embedding_model`, so that bilingual prose (~1500 points) and
    # identifier-shaped code (~190 000 points) can be answered by different models with
    # different re-index costs. `model_for(collection)` is the reader; changing a model is a
    # code change with a measurement beside it, not a deployment knob.

    # ONNX intra-op thread count for embedding. Left unset, ONNX Runtime grabs
    # ALL cores, which OVERSUBSCRIBES on many-core hosts: for the short texts
    # this pipeline embeds (capped per collection, see below) the per-op sync
    # overhead dominates past ~8 threads. Measured on a 16-core host with
    # 160-char texts: unbounded (all cores) = 69 emb/s, threads=8 = 104 emb/s
    # (~1.5x). ``0`` means auto = ``min(8, cpu_count)`` — the measured sweet
    # spot that also avoids oversubscription on small hosts.
    embedding_threads: int = 0
    # The per-text char cap USED to live here as `embedding_max_chars`, defaulted from the
    # shared constant and overridable by `AI_COUNCIL_EMBEDDING_MAX_CHARS`. It is gone, and its
    # absence is the point (AF-221): the cap decides what a stored vector MEANS, and the writer
    # now hashes the capped text so that changing the cap makes stored vectors stale and they
    # heal themselves. A per-deployment env override of a value that participates in a content
    # hash would give two installations different identities for the same entry, and neither
    # would be able to tell. The cap is `ai_council_shared.embedding_text.max_chars_for`,
    # per collection, changed by editing code and re-measuring — not by an env var.

    # Default search parameters
    default_search_limit: int = 10

    # Retry configuration for upsert operations
    upsert_max_retries: int = 3
    upsert_retry_min_wait: float = 1.0
    upsert_retry_max_wait: float = 10.0


settings = Settings()

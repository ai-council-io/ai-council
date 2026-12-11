"""How `fastembed` OBTAINS a model it does not ship a description for.

`ai_council_shared.embedding_model` says which model a collection is stored with — that is
identity, it crosses service boundaries, and it participates in a content hash. This module is
the other thing entirely: the library-specific recipe for making one loadable. It lives in
`vector-service` because nothing else in the system loads a model, and putting a fastembed
`PoolingType` in a shared package would export one library's vocabulary to four services that
never call it.

## Why any of this is needed

`fastembed` 0.8.0 ships descriptions for ~30 models. `intfloat/multilingual-e5-large` is among
them; `intfloat/multilingual-e5-small` is not, although it is the model ADR-009 named as its
own fallback and the only multilingual candidate that keeps this system's incumbent 384-dim
vector length. The library's answer to that is `TextEmbedding.add_custom_model`, which takes
the pooling and normalisation the checkpoint expects plus a repository holding an ONNX export.

`intfloat` publishes PyTorch weights without an `onnx/` directory, so the ONNX comes from
`Xenova/multilingual-e5-small` — the transformers.js export of the same checkpoint. That is a
real dependency on a third party's export and it is named here rather than buried: it is the
one place in this build where "the model" is not the file the model's own authors published.

## Registration is idempotent and happens before the load, never at import

`add_custom_model` mutates a process-global registry in the library. Doing it at import time
would make the mere presence of this module change how another module behaves, which is the
kind of action-at-a-distance that makes a test suite order-dependent. So it is a call, made by
`Embedder._load` immediately before constructing the model, and a second call for a name
already registered is a no-op rather than an error.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Final

logger = logging.getLogger(__name__)

__all__ = ["register_if_custom"]


@dataclass(frozen=True)
class _CustomSource:
    """Everything `fastembed.TextEmbedding.add_custom_model` needs for one checkpoint."""

    #: Repository that actually holds the ONNX export.
    hf_repo: str
    #: Path to the graph inside that repository.
    model_file: str
    #: How token vectors become a sentence vector. Must match how the checkpoint was trained —
    #: an e5 is mean-pooled, and CLS-pooling one produces vectors that look fine and rank badly.
    pooling: str
    #: Whether the model's own output is L2-normalised before it leaves the library.
    normalization: bool
    #: Vector length, repeated here because the library asks for it at registration time. It is
    #: checked against `ai_council_shared.embedding_model` by
    #: `tests/unit/test_vector/test_model_sources_agree_with_the_registry.py`, so the two
    #: cannot drift into disagreeing about the same model.
    dim: int


#: Models this deployment may name that `fastembed` does not describe itself.
#:
#: A name absent from here is expected to be in the library's own registry; `register_if_custom`
#: says nothing about it and `TextEmbedding` fails loudly if it was wrong. That is deliberate —
#: a fallback that silently substituted a similar model would be the worst possible failure in
#: this system, because every vector it produced would be the right shape.
_CUSTOM_SOURCES: Final[dict[str, _CustomSource]] = {
    "intfloat/multilingual-e5-small": _CustomSource(
        hf_repo="Xenova/multilingual-e5-small",
        model_file="onnx/model.onnx",
        pooling="MEAN",
        normalization=True,
        dim=384,
    ),
}


def register_if_custom(model_name: str) -> None:
    """Teach `fastembed` about ``model_name`` if it is one the library does not ship.

    Silent and idempotent for anything else: the library raises on a duplicate registration,
    and a model that is already loadable must not be re-described by us — its own description
    is the more authoritative one.
    """
    source = _CUSTOM_SOURCES.get(model_name)
    if source is None:
        return

    from fastembed import TextEmbedding
    from fastembed.common.model_description import ModelSource, PoolingType

    if any(m.get("model") == model_name for m in TextEmbedding.list_supported_models()):
        return

    TextEmbedding.add_custom_model(
        model=model_name,
        pooling=PoolingType[source.pooling],
        normalization=source.normalization,
        sources=ModelSource(hf=source.hf_repo),
        dim=source.dim,
        model_file=source.model_file,
    )
    logger.info(
        "Registered custom embedding model %s from %s", model_name, source.hf_repo,
    )


def custom_source_for(model_name: str) -> _CustomSource | None:
    """The recipe for ``model_name``, or None when the library describes it itself.

    Public for the build and for the gate that keeps this table honest against
    `ai_council_shared.embedding_model`; the runtime path uses `register_if_custom`.
    """
    return _CUSTOM_SOURCES.get(model_name)

"""The embedder cannot be called without saying which side the text is on (AF-196).

`BAAI/bge-small-en-v1.5` is asymmetric: its card prescribes
`"Represent this sentence for searching relevant passages: "` in front of a QUERY and nothing
in front of a DOCUMENT. This service had one `embed()` for both, so every cosine it ever
computed was a symmetric number from an asymmetric model — measured at 25% of R@5 on the live
corpus (`knowledge/note/8075a89a09e54fa6bd73ca871958e761`).

## Why the gate is about NAMES and not about a string

The fix could have been `embed(texts, is_query=False)`. It is two methods because the defect
was never a forgotten string: it was that a call site did not have to say which side it was
on, so for the whole life of the service nobody noticed there were two sides. A boolean with a
default reproduces exactly that — the next caller takes the default and is wrong silently.

So the check below is derived from the class itself: any public method that can reach the
model must carry a side in its name. Nothing here lists the current methods, so a third one
added later is covered without anyone remembering this file.

The behavioural half uses a fake model that RECORDS what it was handed. Asserting that
`embed_queries` returns something is not a test of a prefix; asserting what the model saw is.
"""

from __future__ import annotations

import ast
import inspect
import pathlib
from collections.abc import Iterator

import numpy
import pytest
from ai_council_shared import embedding_model
from ai_council_shared.embedding_model import EmbeddingModel, model_for
from ai_council_shared.embedding_text import EMBEDDING_MAX_CHARS
from ai_council_shared.vector_collections import CODE_ELEMENTS
from numpy.typing import NDArray
from vector_service.embedder import Embedder

NumpyArray = NDArray[numpy.float64]

#: A public method reaching the model must say which side it serves. Matched on the name, in
#: lowercase, so `embed_queries_async` and `embed_document_batch` both read as declared.
_SIDE_WORDS = ("document", "quer")


class _RecordingModel:
    """Stands in for fastembed and keeps every text it was asked to embed.

    Returns numpy arrays because that is what fastembed returns and what the caller calls
    `.tolist()` on — a fake whose return shape differs from the real one tests the fake.
    """

    def __init__(self) -> None:
        self.seen: list[str] = []

    def embed(self, texts: list[str], batch_size: int = 256) -> list[NumpyArray]:
        self.seen.extend(texts)
        return [numpy.array([0.0, 1.0]) for _ in texts]


@pytest.fixture
def embedder() -> tuple[Embedder, _RecordingModel]:
    return _embedder_for(CODE_ELEMENTS)


def _embedder_for(collection: str) -> tuple[Embedder, _RecordingModel]:
    """An `Embedder` whose model for ``collection`` is the recorder.

    Seeded by NAME rather than by a single `_model` attribute, because the embedder holds one
    model per model name now (AF-260): a collection resolves to a model, and two collections on
    the same model share one instance.
    """
    instance = Embedder()
    model = _RecordingModel()
    instance._models[model_for(collection).name] = model  # type: ignore[assignment]  # noqa: SLF001
    return instance, model


@pytest.fixture
def a_model_with_a_document_prefix() -> Iterator[str]:
    """Registers a collection whose model prefixes BOTH sides, and yields its name.

    Without it the document half of this file is vacuous: the default model's document prefix
    is the empty string, so "the document reached the model verbatim" and "the document prefix
    was dropped on the floor" are the same observation. e5 is the family that makes them
    different — it is trained with `passage: ` in front of every stored text — so the gate
    exercises a model that HAS one rather than asserting that the incumbent has none.
    """
    collection = "__prefixed_side__"
    embedding_model._MODEL_BY_COLLECTION[collection] = EmbeddingModel(  # noqa: SLF001
        name="test/two-sided", dim=4, query_prefix="query: ", document_prefix="passage: ",
    )
    try:
        yield collection
    finally:
        embedding_model._MODEL_BY_COLLECTION.pop(collection, None)  # noqa: SLF001


class TestNoDoorIsUnnamed:
    def test_every_public_embedding_method_declares_a_side(self) -> None:
        """Derived from the class, so a method added tomorrow is covered today."""
        source = pathlib.Path(inspect.getfile(Embedder)).read_text(encoding="utf-8")
        tree = ast.parse(source)
        klass = next(
            node
            for node in ast.walk(tree)
            if isinstance(node, ast.ClassDef) and node.name == "Embedder"
        )

        reaches_model: list[str] = []
        for node in klass.body:
            if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            if node.name.startswith("_"):
                continue
            body = ast.dump(node)
            # Either it truncates-and-embeds itself, or it delegates to something that does.
            if "_embed_capped" in body or "embed_documents" in body or "embed_queries" in body:
                reaches_model.append(node.name)

        assert reaches_model, "no public method reaches the model — the class was restructured"
        unnamed = [
            name for name in reaches_model
            if not any(word in name.lower() for word in _SIDE_WORDS)
        ]
        assert not unnamed, (
            f"{unnamed} can embed without naming a side. This model is asymmetric: a caller "
            f"that does not have to say which side it is on will eventually be on the wrong "
            f"one, which is the whole of AF-196. Name the method for its side."
        )


class TestTheModelSeesWhatTheSidePromises:
    def test_a_document_reaches_the_model_with_its_own_document_side(
        self, embedder: tuple[Embedder, _RecordingModel],
    ) -> None:
        instance, model = embedder
        expected = model_for(CODE_ELEMENTS).document_prefix + "UserRepository | type: repository"
        instance.embed_documents(["UserRepository | type: repository"], CODE_ELEMENTS)
        assert model.seen == [expected]

    def test_a_query_reaches_the_model_with_its_instruction(
        self, embedder: tuple[Embedder, _RecordingModel],
    ) -> None:
        instance, model = embedder
        expected = model_for(CODE_ELEMENTS).query_prefix + "where are books stored"
        instance.embed_queries(["where are books stored"], CODE_ELEMENTS)
        assert model.seen == [expected]

    def test_both_prefixes_come_from_the_registry_not_from_this_service(
        self, a_model_with_a_document_prefix: str,
    ) -> None:
        """A model that prefixes BOTH sides gets both applied.

        This is the half that could not exist while the query instruction was a constant in
        `embedding_text`: the document branch was literally `return texts`, so adopting a model
        trained with `passage: ` would have silently stored unprefixed documents and compared
        them against prefixed queries — a mismatch with no symptom except worse answers.
        """
        instance, model = _embedder_for(a_model_with_a_document_prefix)
        instance.embed_documents(["thin api gateway"], a_model_with_a_document_prefix)
        instance.embed_queries(["thin api gateway"], a_model_with_a_document_prefix)
        assert model.seen == ["passage: thin api gateway", "query: thin api gateway"]

    def test_the_two_sides_do_not_produce_the_same_text(
        self, embedder: tuple[Embedder, _RecordingModel],
    ) -> None:
        """The control case: without it, a no-op prefix would satisfy both tests above.

        Derived from the registry rather than asserting that the incumbent's two sides differ:
        a model whose card prescribes nothing on either side would be a legitimate registry
        entry, and this test must fail for "the code stopped applying the prefixes", not for
        "somebody chose a symmetric model".
        """
        instance, model = embedder
        declared = model_for(CODE_ELEMENTS)
        instance.embed_documents(["thin api gateway"], CODE_ELEMENTS)
        instance.embed_queries(["thin api gateway"], CODE_ELEMENTS)
        differ = declared.query_prefix != declared.document_prefix
        assert (model.seen[0] != model.seen[1]) is differ, (
            f"{declared.name} declares query_prefix={declared.query_prefix!r} and "
            f"document_prefix={declared.document_prefix!r}, so the two sides "
            f"{'must' if differ else 'must not'} differ — but the model saw "
            f"{model.seen[0]!r} and {model.seen[1]!r}"
        )

    def test_the_instruction_is_never_what_gets_truncated(
        self, embedder: tuple[Embedder, _RecordingModel],
    ) -> None:
        """Prefix first, cap second.

        Capping the raw query and then prefixing would be the natural order to write and would
        push the instruction out of the window on any query longer than the cap — the failure
        would be invisible because short queries would still work.
        """
        instance, model = embedder
        instruction = model_for(CODE_ELEMENTS).query_prefix
        instance.embed_queries(["x" * (EMBEDDING_MAX_CHARS * 3)], CODE_ELEMENTS)
        assert model.seen[0].startswith(instruction), (
            "a long query lost its instruction to the cap — apply the prefix before truncating"
        )
        assert len(model.seen[0]) <= EMBEDDING_MAX_CHARS, "the cap stopped being applied"

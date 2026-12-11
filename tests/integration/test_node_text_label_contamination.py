"""AF-378: a property NAME in `node_to_text` matches as content — measured, both arms.

`node_to_text` emits ``f"{key}: {value}"``, so ``evidence:``, ``sub_attribute:`` and
``smell_type:`` become ordinary tokens the cosine is computed over. A query carrying a field
name then pulls nodes that share no substantive word with it.

Two arms over the SAME pool, differing only in the label heads:

    A   text exactly as the stand stores it
    C   the 13 producer-side field labels removed, the trailing ``{label}: {fqn}`` head KEPT

Arm C rather than "strip everything" on purpose: the node label says what the thing IS, which is
content, and conflating the two changes would leave the measurement unable to say which one paid.

Two numbers, and NEITHER is readable alone:

    SUBJECT  on a query carrying a field label, how many of the top 5 share no content word
    CONTROL  on a clean query, does the gold still land in the top 5

A drop in the subject with no control is indistinguishable from a page that simply got worse.

The pool is SAMPLED and its size is printed: embedding the full 19 677 points of
``architecture`` + ``quality`` takes minutes, and a test nobody runs measures nothing. The
full-population run is recorded in the audit item; this is the reproducible arm.
"""

from __future__ import annotations

import json
import os
import re
import sys
import urllib.error
import urllib.request
from collections import Counter
from pathlib import Path
from typing import Any

import pytest

_REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_REPO / "services" / "analysis-worker" / "src"))
sys.path.insert(0, str(_REPO / "packages" / "eval-harness" / "src"))

CORPUS_PATH = _REPO / "tests" / "reference" / "corpora" / "node_text_label_contamination.json"
QDRANT = os.environ.get("AI_COUNCIL_QDRANT_URL", "http://localhost:6333")
COLLECTIONS = ("architecture", "quality")
POOL_CAP = int(os.environ.get("AF378_POOL_CAP", "4000"))
SEP = " | "
#: Substantive words: 4+ chars, no paths, no fqns. A naive `.split()` keeps path
#: fragments and fqn segments, so almost any top-5 row shares SOMETHING with the query
#: and the "label-only hit" count collapses toward zero — the subject metric then
#: measures the tokenizer rather than the labels.
_WORD = re.compile(r"[a-z][a-z0-9]{3,}")


def _labels() -> tuple[str, ...]:
    """Derived from the PRODUCER, never restated here — a second copy would drift."""
    from analysis_worker.storage import _DISCRIMINATIVE_PROPERTIES, _FILE_PATH_PROPERTY

    return (*_DISCRIMINATIVE_PROPERTIES, _FILE_PATH_PROPERTY)


def _strip_field_labels(text: str, labels: tuple[str, ...]) -> str:
    out = []
    for part in text.split(SEP):
        for lab in labels:
            if part.startswith(lab + ": "):
                part = part[len(lab) + 2:]
                break
        out.append(part)
    return SEP.join(out)


def _reachable() -> str:
    try:
        urllib.request.urlopen(f"{QDRANT}/collections", timeout=3).read()
    except (urllib.error.URLError, OSError) as exc:
        return f"no Qdrant at {QDRANT}: {exc}"
    return ""


def _suffix(fqn: str) -> str:
    """The corpus names gold by the FQN after `::` (its `_ids_are_fqn_suffixes`): the prefix is
    the project's UUID, which differs on every installation."""
    return fqn.split("::", 1)[-1]


def _scroll(collection: str, cap: int, wanted: set[str] | None = None) -> list[dict[str, Any]]:
    """Points from ``collection``: those whose fqn suffix is WANTED first, then others up to ``cap``.

    The gold has to be IN the pool or nothing can be ranked against it. The corpus samples
    gold across the whole 19 677-point population, so taking the first N by scroll order put
    0 of 60 gold nodes in the sample — the fixture skipped, loudly, rather than scoring an
    empty set. Fetching the gold explicitly and filling the rest with distractors keeps the
    ranking meaningful at a size that actually runs.
    """
    gold_rows: list[dict[str, Any]] = []
    filler: list[dict[str, Any]] = []
    seen: set[str] = set()
    offset = None
    while True:
        body: dict[str, Any] = {"limit": 512, "with_payload": True, "with_vector": False}
        if offset:
            body["offset"] = offset
        request = urllib.request.Request(
            f"{QDRANT}/collections/{collection}/points/scroll",
            data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
        result = json.load(urllib.request.urlopen(request, timeout=60))["result"]
        for point in result["points"]:
            fqn = point["payload"].get("fqn", "")
            if fqn in seen:
                continue
            seen.add(fqn)
            if wanted and _suffix(fqn) in wanted:
                gold_rows.append(point)
            elif len(filler) < cap:
                filler.append(point)
        offset = result.get("next_page_offset")
        if not offset:
            break
    return gold_rows + filler


@pytest.fixture(scope="module")
def measured() -> dict[str, tuple[float, float]]:
    reason = _reachable()
    if reason:
        pytest.skip(reason)

    import numpy as np
    from ai_council_eval.corpus import load_corpus
    from vector_service.embedder import Embedder

    labels = _labels()
    corpus_early = load_corpus(CORPUS_PATH)
    wanted = {_suffix(next(iter(q.gold))) for q in corpus_early.questions}
    pool: list[dict[str, Any]] = []
    for collection in COLLECTIONS:
        for point in _scroll(collection, POOL_CAP // len(COLLECTIONS), wanted):
            text = point["payload"].get("text") or ""
            if text:
                pool.append({"fqn": point["payload"].get("fqn", ""), "A": text,
                             "C": _strip_field_labels(text, labels)})
    assert pool, "the stand holds no architecture/quality points — nothing to measure"

    corpus = corpus_early
    clean = [q for q in corpus.questions if q.kind == "content-only"]
    dirty = {q.id.replace("-labelled", ""): q
             for q in corpus.questions if q.kind == "label-contaminated"}
    # Only questions whose gold is actually in the sampled pool can be scored. Saying how many
    # were dropped matters: a corpus silently reduced to its easy half reads as a good result.
    # A suffix two points share (another installation's twin projects) names no single gold, so
    # such a question is dropped and counted with the rest rather than ranked against either.
    suffixes = [_suffix(row["fqn"]) for row in pool]
    shared = {s for s, n in Counter(suffixes).items() if n > 1}
    index = {s: i for i, s in enumerate(suffixes) if s not in shared}
    usable = [q for q in clean if next(iter(q.gold)) in index]
    print(f"\npool of {len(pool)} points (cap {POOL_CAP}); "
          f"questions with gold in the pool: {len(usable)} of {len(clean)}")
    if len(usable) < 5:
        pytest.skip(f"only {len(usable)} gold nodes are in this sample — too few to measure")

    def _content(text: str) -> set[str]:
        stripped = _strip_field_labels(text, labels)
        prose = SEP.join(p for p in stripped.split(SEP) if "::" not in p and "/" not in p)
        return set(_WORD.findall(prose.lower()))

    words = [_content(r["A"]) for r in pool]
    embedder = Embedder()
    out: dict[str, tuple[float, float]] = {}
    qc = np.asarray(embedder.embed_queries([q.question for q in usable], "architecture"),
                    dtype=np.float32)
    qd = np.asarray(
        embedder.embed_queries([dirty[q.id.replace("-clean", "")].question for q in usable],
                               "architecture"), dtype=np.float32)
    qc /= np.linalg.norm(qc, axis=1, keepdims=True) + 1e-9
    qd /= np.linalg.norm(qd, axis=1, keepdims=True) + 1e-9

    for arm in ("A", "C"):
        matrix = np.asarray(embedder.embed_documents([r[arm] for r in pool], "architecture"),
                            dtype=np.float32)
        matrix /= np.linalg.norm(matrix, axis=1, keepdims=True) + 1e-9
        hits, label_only = 0, 0
        for qi, question in enumerate(usable):
            ranked = np.argsort(-(matrix @ qc[qi]))
            hits += int(np.where(ranked == index[next(iter(question.gold))])[0][0]) < 5
            asked = set(_WORD.findall(question.question.lower()))
            label_only += sum(1 for j in np.argsort(-(matrix @ qd[qi]))[:5]
                              if not (words[j] & asked))
        out[arm] = (hits / len(usable), label_only / len(usable))
        print(f"  arm {arm}: recall@5 {out[arm][0]:.3f}   label-only hits/5 {out[arm][1]:.2f}")
    return out


def test_a_field_label_stops_pulling_nodes_with_no_content_in_common(
    measured: dict[str, tuple[float, float]],
) -> None:
    """SUBJECT. A query carrying `sub_attribute` must stop returning a page of nodes that
    contain neither of its other words."""
    before, after = measured["A"][1], measured["C"][1]
    assert after < before, (
        f"stripping the field labels did not reduce label-only hits: {before:.2f} -> {after:.2f}"
    )


def test_a_clean_query_does_not_lose_its_gold(
    measured: dict[str, tuple[float, float]],
) -> None:
    """CONTROL, and without it the test above is worth nothing.

    Emptying the text entirely would drive label-only hits to zero and pass the subject. What
    must NOT happen is the gold falling out of the page, so this asserts recall@5 does not drop
    by more than 0.05. Measured values per corpus version: knowledge entry of OC-6.15.
    """
    before, after = measured["A"][0], measured["C"][0]
    assert after >= before - 0.05, (
        f"recall@5 fell when the labels were stripped: {before:.3f} -> {after:.3f}. "
        "The subject metric alone cannot tell this apart from a real improvement."
    )

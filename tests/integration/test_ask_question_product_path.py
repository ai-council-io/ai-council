"""Rank the reference corpora on the PRODUCT path — `ask_question` — not on a screening arm.

## What this does NOT do, and each limit is measured rather than assumed

**It cannot report any k above the product's own page.** `evidence_answer.MAX_SOURCES` bounds
`sources`, and those rows are the only machine-readable identities an agent ever receives. A gold
entry ranked below that bound is INDISTINGUISHABLE here from one the retrieval never found. This
is why `knowledge_retrieval_live.json` declares `ks = [5, 10, 25, 50]` and this harness ignores
the last two: 25 and 50 are meaningful against a raw Qdrant search of depth 200 and are not
meaningful against a page of 15. The ceiling is IMPORTED from the product, never restated, so
raising `MAX_SOURCES` moves this instrument with it.

**It resolves gold out of band, and a failure to resolve is not a retrieval failure.** `sources`
rows carry `fqn`, `source`, `file_path` and `score` and **no title at all** — the title lives in the
chunk's metadata and is printed in the excerpt header for the top rows only. So gold is mapped to
FQNs from the Qdrant payload. Two corpus shapes are read: `knowledge_retrieval_live.json` names gold
by TITLE (its `_why_gold_is_a_title`), `knowledge_retrieval_product_path.json` by `{fqn, title}`
(its `_how_gold_is_named`) since titles there went stale under ordinary curation. Gold the index
does not hold is reported as UNRESOLVED and counted apart from a miss: conflating them would let an
entry renamed since indexing read as a retrieval regression. A keyed entry whose stored title moved
is only DRIFT — the identity still holds.

**It measures one installation's index.** Ranks depend on what this stand holds, so a number here
is not a property of the code alone.

## What it does, and why the denominator is fixed

Every question counts in every denominator. A question whose gold never reaches the page is rank
∞, not an exclusion — measured 2026-08-27 by another session (`knowledge/note/4fe349db`): an arm
that ANSWERS MORE QUESTIONS prints a WORSE median when the denominator is "questions that
answered", so the metric penalises the improvement it is read for. The same trap is sharper here
because the page is 15 rows deep by construction.

## The control is a permutation of the same rows, so it costs no extra queries

Each question is also scored against ANOTHER question's gold. The real arm and the permuted arm
run on identical pages; if they do not separate, this harness is measuring "the page contains
knowledge entries" rather than "the page contains THE answer". Without it a high score would be
consistent with a broken instrument, since most rows on most pages are knowledge entries.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from rag_service.evidence_answer import MAX_SOURCES

#: `tests/`, so the corpora resolve from this file rather than from the caller's cwd.
_TESTS = Path(__file__).resolve().parents[1]
CORPUS_DIR = _TESTS / "reference" / "corpora"

QDRANT = os.getenv("AI_COUNCIL_SWEEP_QDRANT", "http://localhost:6333")
RAG_CONTAINER = os.getenv("AI_COUNCIL_RAG_CONTAINER", "ai-council-rag-service-1")
KNOWLEDGE_COLLECTION = "architecture_insights"

#: Reported cut-offs. Derived from the product's page bound rather than from the corpus, because
#: a k above the page cannot distinguish "ranked low" from "never retrieved".
KS = [k for k in (1, 5, 10) if k <= MAX_SOURCES] + [MAX_SOURCES]


def _run(cmd: list[str], stdin: str | None = None, timeout: int = 600) -> str:
    done = subprocess.run(  # noqa: S603
        cmd, input=stdin, capture_output=True, text=True, timeout=timeout, check=False,
    )
    if done.returncode != 0:
        raise RuntimeError(f"{cmd[0]} failed: {done.stderr.strip()[:800]}")
    return done.stdout


def _stand_is_reachable() -> str:
    """Return a skip reason, or an empty string when the whole path can actually run."""
    if shutil.which("docker") is None:
        return "docker is not on PATH — the product path runs inside the rag-service container"
    try:
        names = _run(["docker", "ps", "--format", "{{.Names}}"], timeout=20)
    except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
        return f"docker ps failed: {exc}"
    if RAG_CONTAINER not in names.split():
        return (
            f"container {RAG_CONTAINER} is not running — graph-service and vector-service "
            "publish no host ports, so `ask_question` can only be driven from inside it"
        )
    try:
        _run(["curl", "-sf", "-m", "5", f"{QDRANT}/collections"], timeout=20)
    except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
        return f"Qdrant at {QDRANT} is unreachable, so gold titles cannot be resolved: {exc}"
    return ""


@dataclass(frozen=True)
class _Index:
    """What the knowledge index holds, read both ways a corpus can name its gold."""

    #: stored title -> full fqn
    by_title: dict[str, str]
    #: the fqn without its project id (`knowledge/<type>/<id>`) -> (full fqn, stored title)
    by_key: dict[str, tuple[str, str]]


def _knowledge_index() -> _Index:
    """The index's titles and fqns, from the payloads it actually holds."""
    titles: dict[str, str] = {}
    keys: dict[str, tuple[str, str]] = {}
    offset: Any = None
    while True:
        body: dict[str, Any] = {"limit": 512, "with_payload": True}
        if offset is not None:
            body["offset"] = offset
        raw = _run(
            [
                "curl", "-sf", "-m", "30", "-X", "POST",
                f"{QDRANT}/collections/{KNOWLEDGE_COLLECTION}/points/scroll",
                "-H", "Content-Type: application/json", "-d", json.dumps(body),
            ],
            timeout=60,
        )
        page = json.loads(raw)["result"]
        for point in page["points"]:
            payload = point.get("payload") or {}
            title = str(payload.get("title") or "").strip()
            fqn = str(payload.get("fqn") or "")
            if title and fqn:
                titles.setdefault(title, fqn)
            if fqn:
                keys.setdefault(fqn.split("::", 1)[-1], (fqn, title))
        offset = page.get("next_page_offset")
        if offset is None:
            return _Index(by_title=titles, by_key=keys)


def _project_id() -> str:
    raw = _run(
        [
            "curl", "-sf", "-m", "15", "-X", "POST",
            f"{QDRANT}/collections/{KNOWLEDGE_COLLECTION}/points/scroll",
            "-H", "Content-Type: application/json",
            "-d", json.dumps({"limit": 1, "with_payload": True}),
        ],
        timeout=30,
    )
    points = json.loads(raw)["result"]["points"]
    if not points:
        raise RuntimeError(f"{KNOWLEDGE_COLLECTION} is empty — nothing to rank against")
    return str(points[0]["payload"]["project_id"])


#: Driven inside the container because that is where the peers are addressable. `use_cache=False`
#: is not tidiness: a cached answer would measure Redis, and every arm would agree by construction.
_DRIVER = """
import asyncio, json, sys
from rag_service.grpc_server import RAGServiceServicer
from rag_service.router import QueryRouter
from rag_service.assembler import ContextAssembler
from ai_council_shared.knowledge_visibility import NO_LINE

payload = json.load(sys.stdin)

async def main():
    servicer = RAGServiceServicer(router=QueryRouter(), assembler=ContextAssembler())
    out = []
    for item in payload["questions"]:
        answer = await servicer.answer_question(
            payload["project_id"], item["question"], use_cache=False, line=NO_LINE,
        )
        out.append({
            "id": item["id"],
            "fqns": [row["fqn"] for row in answer["sources"]],
            "degraded": answer["degraded"],
            "routing": answer["routing"]["path"],
        })
    print("@@RESULT@@" + json.dumps(out))

asyncio.run(main())
"""


def _ask(project_id: str, questions: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    stdout = _run(
        ["docker", "exec", "-i", RAG_CONTAINER, "python", "-c", _DRIVER],
        stdin=json.dumps({"project_id": project_id, "questions": questions}),
        timeout=900,
    )
    marker = "@@RESULT@@"
    if marker not in stdout:
        raise RuntimeError(f"driver produced no result block: {stdout[-800:]}")
    rows = json.loads(stdout.split(marker, 1)[1].strip())
    return {row["id"]: row for row in rows}


def _first_gold_rank(fqns: list[str], gold_fqns: set[str]) -> int | None:
    for position, fqn in enumerate(fqns, start=1):
        if fqn in gold_fqns:
            return position
    return None


def _score(ranks: list[int | None]) -> dict[str, float]:
    """Fixed denominator: every question counts, a miss is rank infinity."""
    total = len(ranks)
    out = {f"recall@{k}": sum(1 for r in ranks if r is not None and r <= k) / total for k in KS}
    out["MRR"] = sum(1.0 / r for r in ranks if r is not None) / total
    return out


@pytest.fixture(scope="module")
def stand() -> tuple[str, _Index]:
    reason = _stand_is_reachable()
    if reason:
        pytest.skip(f"product path not measurable here — {reason}")
    return _project_id(), _knowledge_index()


@dataclass
class _Gold:
    """A corpus's gold, resolved against one index."""

    fqns: dict[str, set[str]]
    #: (question, how the corpus named it) the index does not hold — an instrument failure
    unresolved: list[tuple[str, str]]
    #: (question, corpus title, stored title) — keyed gold whose title moved; identity holds
    drift: list[tuple[str, str, str]]


def _resolve(corpus: dict[str, Any], index: _Index) -> _Gold:
    """Gold FQNs per question, from either corpus shape: a bare title, or `{fqn, title}`."""
    gold = _Gold(fqns={}, unresolved=[], drift=[])
    for item in corpus["questions"]:
        fqns: set[str] = set()
        for named in item["gold"]:
            if isinstance(named, dict):
                hit = index.by_key.get(str(named["fqn"]))
                if hit is None:
                    gold.unresolved.append((item["id"], str(named["fqn"])))
                    continue
                fqn, stored_title = hit
                if stored_title != named.get("title"):
                    gold.drift.append((item["id"], str(named.get("title")), stored_title))
            else:
                fqn = index.by_title.get(named)
                if fqn is None:
                    gold.unresolved.append((item["id"], named))
                    continue
            fqns.add(fqn)
        gold.fqns[item["id"]] = fqns
    return gold


def _report(name: str, ranks: dict[str, int | None], scores: dict[str, float]) -> str:
    lines = [f"\n=== {name} — {len(ranks)} questions, page depth {MAX_SOURCES} ==="]
    for key, value in scores.items():
        lines.append(f"  {key:<12} {value:.3f}")
    found = sorted(r for r in ranks.values() if r is not None)
    lines.append(f"  found        {len(found)}/{len(ranks)}")
    if found:
        lines.append(
            f"  median rank  {found[len(found) // 2]}"
            f"   (over the {len(found)} that reached the page — NOT comparable across arms"
            " that found different numbers of questions)"
        )
    lines.append("  per question:")
    for qid, rank in ranks.items():
        lines.append(f"    {qid:<34} {'—' if rank is None else rank}")
    return "\n".join(lines)


class TestTheProductPathRanksTheReferenceCorpus:
    """AF-D2's COVERAGE criterion: a scorecard column that passes through `ask_question`."""

    def test_the_corpus_ranks_on_ask_question_and_the_permuted_control_does_not(
        self, stand: tuple[str, _Index],
    ) -> None:
        project_id, index = stand
        corpus = json.loads((CORPUS_DIR / "knowledge_retrieval_live.json").read_text())
        resolved = _resolve(corpus, index)
        gold, unresolved = resolved.fqns, resolved.unresolved

        answers = _ask(project_id, corpus["questions"])

        degraded = {qid: row["degraded"] for qid, row in answers.items() if row["degraded"]}
        assert not degraded, (
            "a retriever declared itself degraded, so these ranks would measure an outage "
            f"rather than the retrieval: {degraded}"
        )

        ids = [item["id"] for item in corpus["questions"]]
        ranks = {qid: _first_gold_rank(answers[qid]["fqns"], gold[qid]) for qid in ids}
        scores = _score([ranks[qid] for qid in ids])

        # CONTROL: the same pages, another question's gold. Most rows on most pages are knowledge
        # entries, so a high real score is equally consistent with an instrument that cannot tell
        # one entry from another — this arm is what separates the two readings, and it costs no
        # extra query because it re-scores rows already fetched.
        shifted = {qid: gold[ids[(i + 1) % len(ids)]] for i, qid in enumerate(ids)}
        control = {qid: _first_gold_rank(answers[qid]["fqns"], shifted[qid]) for qid in ids}
        control_scores = _score([control[qid] for qid in ids])

        print(_report("PRODUCT PATH (ask_question)", ranks, scores))
        print(_report("CONTROL — permuted gold", control, control_scores))
        print(f"\n  routing taken: {sorted({row['routing'] for row in answers.values()})}")
        if unresolved:
            print(
                f"\n  UNRESOLVED gold — {len(unresolved)} title(s) match no stored payload."
                " These are INSTRUMENT failures, not retrieval misses:"
            )
            for qid, title in unresolved:
                print(f"    {qid:<34} {title[:88]}")

        assert scores["MRR"] > control_scores["MRR"], (
            f"the permuted control scores as well as the real gold "
            f"(MRR {scores['MRR']:.3f} vs {control_scores['MRR']:.3f}) — this harness would be "
            "measuring that the page holds knowledge entries, not that it holds the answer"
        )


PRODUCT_CORPUS = CORPUS_DIR / "knowledge_retrieval_product_path.json"


def _mrr(ranks: list[int | None]) -> float:
    return sum(1.0 / r for r in ranks if r is not None) / len(ranks)


class TestTheProductPathCorpusIsCalibrated:
    """AF-D2's corpus, and the property that says whether its calibration is still good.

    The corpus is three groups whose MEASURED positions differ by construction — `head` at rank 1,
    `band` at 2-4, `tail` absent from the page. Their reciprocal ranks must therefore come out
    strictly ordered. That ordering is what makes the corpus an instrument rather than a list: it
    holds for any retrieval whose behaviour on these questions still resembles the day the ranks
    were recorded, and it breaks when the calibration goes stale — which is the signal to
    re-measure, not a defect in the retrieval.

    Deliberately NOT asserted: each question's exact recorded rank. A test pinned to 21 integers
    would go red on every ordinary improvement, and a gate that cries wolf trains dismissal. The
    drift table is PRINTED instead, so a reader sees which way the corpus moved.
    """

    def test_the_three_groups_stay_ordered_and_the_drift_is_printed(
        self, stand: tuple[str, _Index],
    ) -> None:
        project_id, index = stand
        corpus = json.loads(PRODUCT_CORPUS.read_text())
        resolved = _resolve(corpus, index)
        gold = resolved.fqns
        assert not resolved.unresolved, (
            f"gold the index does not hold — an INSTRUMENT failure, and this corpus must not "
            f"carry any: {resolved.unresolved}"
        )
        for qid, was, now in resolved.drift:
            print(f"  title drift {qid}: recorded {was[:60]!r} -> stored {now[:60]!r}")

        answers = _ask(project_id, corpus["questions"])
        degraded = {q: r["degraded"] for q, r in answers.items() if r["degraded"]}
        assert not degraded, f"a retriever declared itself degraded: {degraded}"

        by_kind: dict[str, list[int | None]] = {"head": [], "band": [], "tail": []}
        drift: list[str] = []
        for item in corpus["questions"]:
            live = _first_gold_rank(answers[item["id"]]["fqns"], gold[item["id"]])
            by_kind[item["kind"]].append(live)
            was = item["measured_rank"]
            if live != was:
                drift.append(
                    f"    {item['id']:<28} {item['kind']:<5} "
                    f"recorded {'—' if was is None else was} -> now {'—' if live is None else live}"
                )

        scores = {k: _mrr(v) for k, v in by_kind.items()}
        print(f"\n=== {corpus['name']} — {len(corpus['questions'])} questions, page {MAX_SOURCES} ===")
        for kind in ("head", "band", "tail"):
            found = sum(1 for r in by_kind[kind] if r is not None)
            print(
                f"  {kind:<5} n={len(by_kind[kind])}  MRR {scores[kind]:.3f}  "
                f"found {found}/{len(by_kind[kind])}  ranks "
                f"{[('—' if r is None else r) for r in by_kind[kind]]}"
            )
        overall = _score([r for v in by_kind.values() for r in v])
        print("  whole corpus: " + "  ".join(f"{k} {v:.3f}" for k, v in overall.items()))
        print(f"  drift against the recorded calibration: {len(drift)} of "
              f"{len(corpus['questions'])}")
        for line in drift:
            print(line)

        assert scores["head"] > scores["band"] > scores["tail"], (
            f"the corpus groups are no longer ordered (head {scores['head']:.3f}, "
            f"band {scores['band']:.3f}, tail {scores['tail']:.3f}) — the calibration recorded in "
            f"{PRODUCT_CORPUS.name} is stale and the drift table above says how"
        )

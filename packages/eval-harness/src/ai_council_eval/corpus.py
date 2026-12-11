"""The corpus format and its loader (AM-8.1.a).

A corpus is the part of a benchmark that silently decides the answer, so every way it can be
wrong is refused at load rather than discovered as a strange number later.

## What is refused, and what each refusal prevents

| refused | what it would otherwise look like |
|---|---|
| a row with no gold | an invented metric, believable in either direction |
| a duplicate question id | a double-counted question and unaddressable rows |
| an empty corpus | a run printing zeros that read as a failing system |
| no `ks`, or a `k` below 1 | a window nobody declared |
| gold that does not exist | a permanent retrieval failure that is really a typo |

The last one is not enforced at load, because the loader cannot know the project's ids. It
is a separate, explicit step (`verify_gold_exists`) — but it matters most, because exact id
matching means a mistyped gold id scores 0 on every future run and is indistinguishable from
the retriever missing it.

JSON, not YAML: the run output is NDJSON, one parser is enough, and
`.benchmarks/skill-evals/evals.json` already holds this kind of material as JSON.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

__all__ = ["Corpus", "CorpusError", "Question", "load_corpus", "verify_gold_exists"]


class CorpusError(Exception):
    """A corpus that cannot be trusted to produce interpretable numbers."""


@dataclass(frozen=True)
class Question:
    """One question and the ids that answer it.

    ``kind`` exists because a single aggregate hides the finding that
    `knowledge/note/1591c8d133cb478dbace1fe32264dd84` §8 reports as the most useful one upstream: preferences
    retrieve far worse than facts. A report that cannot be cut by kind cannot see that.
    """

    id: str
    question: str
    gold: frozenset[str]
    kind: str = "unspecified"


@dataclass(frozen=True)
class Corpus:
    name: str
    project: str
    ks: tuple[int, ...]
    questions: tuple[Question, ...]


def _read_json(path: Path) -> dict[str, Any]:
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise CorpusError(f"cannot read corpus {path}: {exc}") from exc
    try:
        parsed = json.loads(raw)
    except ValueError as exc:
        raise CorpusError(f"corpus {path} is not valid JSON: {exc}") from exc
    if not isinstance(parsed, dict):
        raise CorpusError(f"corpus {path} must be a JSON object, got {type(parsed).__name__}")
    return parsed


def _parse_ks(payload: dict[str, Any], path: Path) -> tuple[int, ...]:
    raw_ks = payload.get("ks")
    if not isinstance(raw_ks, list) or not raw_ks:
        raise CorpusError(f"corpus {path} declares no ks — the report needs a window")
    ks: set[int] = set()
    for value in raw_ks:
        if not isinstance(value, int) or isinstance(value, bool) or value < 1:
            raise CorpusError(f"corpus {path} declares an invalid k: {value!r} (need >= 1)")
        ks.add(value)
    return tuple(sorted(ks))


def _parse_questions(payload: dict[str, Any], path: Path) -> tuple[Question, ...]:
    raw_questions = payload.get("questions")
    if not isinstance(raw_questions, list) or not raw_questions:
        raise CorpusError(f"corpus {path} has no questions — a run over zero rows prints zeros")

    questions: list[Question] = []
    seen: set[str] = set()
    for index, raw in enumerate(raw_questions):
        if not isinstance(raw, dict):
            raise CorpusError(f"corpus {path} question #{index} is not an object")
        qid = str(raw.get("id") or "").strip()
        if not qid:
            raise CorpusError(f"corpus {path} question #{index} has no id")
        if qid in seen:
            raise CorpusError(
                f"corpus {path} repeats question id {qid!r} — the aggregate would "
                "double-count it and its rows would not be addressable",
            )
        seen.add(qid)

        text = str(raw.get("question") or "").strip()
        if not text:
            raise CorpusError(f"corpus {path} question {qid!r} has no question text")

        raw_gold = raw.get("gold")
        if not isinstance(raw_gold, list) or not raw_gold:
            raise CorpusError(
                f"corpus {path} question {qid!r} has no gold — every metric on it "
                "would be invented",
            )
        gold = frozenset(str(g).strip() for g in raw_gold if str(g).strip())
        if not gold:
            raise CorpusError(f"corpus {path} question {qid!r} has only blank gold ids")

        questions.append(
            Question(
                id=qid,
                question=text,
                gold=gold,
                kind=str(raw.get("kind") or "unspecified"),
            ),
        )
    return tuple(questions)


def load_corpus(path: Path) -> Corpus:
    """Read and validate a corpus file, or raise `CorpusError` naming the path and row."""
    payload = _read_json(Path(path))
    return Corpus(
        name=str(payload.get("name") or Path(path).stem),
        project=str(payload.get("project") or ""),
        ks=_parse_ks(payload, Path(path)),
        questions=_parse_questions(payload, Path(path)),
    )


def verify_gold_exists(
    corpus: Corpus, known_ids: frozenset[str] | set[str],
) -> dict[str, frozenset[str]]:
    """Gold ids that are not in ``known_ids``, per question id. Empty means all verified.

    Run this against real ids from the project before trusting a corpus. Without it a
    mistyped gold id scores 0 forever and reads as a retrieval failure.

    An EMPTY ``known_ids`` reports every gold id as missing rather than passing: the likely
    cause is that the id source itself failed, and passing would stamp an unverified corpus
    as verified — the same failure shape as a rollup that reports zeros over intact rows.
    """
    known = set(known_ids)
    missing: dict[str, frozenset[str]] = {}
    for question in corpus.questions:
        absent = frozenset(question.gold - known)
        if absent:
            missing[question.id] = absent
    return missing

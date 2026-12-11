"""The body measure that decides whether a store receipt may call a neighbour a likely duplicate.

Every case in ``tests/reference/corpora/merge_body_gate.json`` reproduces the SHAPE of a merge the
live curator performed (ADR-079) and carries the score it was measured at; the live table is
``knowledge/note/86a14cecf7ae4ccc801d3fc971847e0f``. The curator is gone (KC-2.21), the question is not: the write
path asks it of every neighbour whose title resembles the new entry's (defect 7a99f9e4).

The corpus is deliberately harsher than the live base: its bodies are hundreds of characters where
the live ones are thousands, which costs a near-duplicate shingles to share and gives an unrelated
pair a smaller denominator. A floor that holds here holds on longer text.
"""

from __future__ import annotations

import json
import pathlib
import random
from typing import Any

import pytest
from mcp_server.knowledge_overlap import (
    MEASURED_BODY_AGREEMENT_FLOOR,
    SHINGLE_SIZE,
    body_containment,
)

_CORPUS = (
    pathlib.Path(__file__).resolve().parents[3]
    / "tests"
    / "reference"
    / "corpora"
    / "merge_body_gate.json"
)


def _corpus() -> dict[str, Any]:
    return json.loads(_CORPUS.read_text(encoding="utf-8"))


def _cases() -> list[dict[str, Any]]:
    return _corpus()["cases"]


def _weakest(case: dict[str, Any]) -> float:
    """A case is only as much one entry as its least agreeing member."""
    return min(body_containment(case["target"], m["body"]) for m in case["members"])


def test_the_corpus_floor_is_the_shipped_floor() -> None:
    """Derived from the module rather than restated: a corpus pinned to its own number would keep
    passing after the shipped floor moved."""
    assert _corpus()["floor"] == pytest.approx(MEASURED_BODY_AGREEMENT_FLOOR)


@pytest.mark.parametrize("case", _cases(), ids=lambda c: c["id"])
def test_every_observed_shape_is_decided_correctly(case: dict[str, Any]) -> None:
    score = _weakest(case)
    assert (score >= MEASURED_BODY_AGREEMENT_FLOOR) is case["should_merge"], (
        f"{case['id']}: scored {score:.2f} against floor {MEASURED_BODY_AGREEMENT_FLOOR:.2f} "
        f"— {case['observed_as']}"
    )


def test_the_corpus_covers_both_answers() -> None:
    """A corpus that only contains refusals would pass with a measure that refuses everything."""
    assert {case["should_merge"] for case in _cases()} == {True, False}


def test_the_two_populations_do_not_touch() -> None:
    """The floor sits in an empty band, and the test says how wide it still is: if an edit to the
    measure narrows the gap, this fails while every individual case still passes."""
    scored: dict[bool, list[float]] = {True: [], False: []}
    for case in _cases():
        scored[case["should_merge"]].append(_weakest(case))
    highest_wrong, lowest_right = max(scored[False]), min(scored[True])
    assert highest_wrong < MEASURED_BODY_AGREEMENT_FLOOR < lowest_right, (
        f"the floor no longer separates: wrong merges reach {highest_wrong:.2f}, genuine "
        f"duplicates fall to {lowest_right:.2f}, floor {MEASURED_BODY_AGREEMENT_FLOOR}"
    )


def test_containment_is_symmetric() -> None:
    long_body = (
        "Curation pass notes for this project, newest first. Pass of 2026-07-09: "
        "fifty-three clusters reviewed and twelve orphans read, zero merges."
    )
    short_body = (
        "Pass of 2026-07-09: fifty-three clusters reviewed and twelve orphans read, zero merges."
    )
    assert body_containment(long_body, short_body) == pytest.approx(
        body_containment(short_body, long_body),
    )


def test_a_short_body_inside_a_long_one_still_counts_as_a_duplicate() -> None:
    """Jaccard would punish this pair for its length difference; containment must not."""
    long_body = (
        "Curation pass notes for this project, newest first. Pass of 2026-07-09: "
        "fifty-three clusters reviewed and twelve orphans read, zero merges and zero "
        "deletions, because every cluster turned out to be related-but-distinct decisions. "
        "Pass of 2026-07-13: five clusters reviewed, the same outcome."
    )
    short_body = (
        "Pass of 2026-07-09: fifty-three clusters reviewed and twelve orphans read, zero "
        "merges and zero deletions, because every cluster turned out to be "
        "related-but-distinct decisions."
    )
    assert body_containment(long_body, short_body) > 0.9


def test_an_empty_body_agrees_with_nothing_including_another_empty_one() -> None:
    """"No evidence" must never read as "identical"."""
    assert body_containment("", "") == 0.0
    assert body_containment("", "anything at all here") == 0.0


def test_bodies_too_short_to_shingle_are_compared_whole() -> None:
    assert len(["baseline", "for", "repo", "A"]) < SHINGLE_SIZE
    assert body_containment("baseline for repo A", "Baseline for repo A.") == 1.0
    assert body_containment("baseline for repo A", "verification note for repo A") == 0.0


def test_a_short_body_is_compared_by_everything_it_contains() -> None:
    """Two unrelated diagrams hold one discriminative word each — and it is the same word."""
    left = "flowchart TB\n  A --> B"
    right = "flowchart LR\n  C --> D\n  D --> E"
    assert body_containment(left, right) == 0.0
    assert body_containment(left, "flowchart TB\n A --> B\n") == 1.0


def test_shared_vocabulary_alone_does_not_make_two_entries_one() -> None:
    """Same nouns, same style, different subject — why the measure counts runs of words."""
    left = (
        "Field mappings from the vendor API into the raw layer keep the vendor column names, "
        "store values as text and add the ingest timestamp in the loader."
    )
    right = (
        "Field mappings from the raw layer into the staging layer normalise the column names, "
        "cast the values and route a failing cast into the rejects table."
    )
    assert body_containment(left, right) < MEASURED_BODY_AGREEMENT_FLOOR


_SERIES_HEADER = (
    "Замер keycloak, серия A и B: статья задачи. Ведущий, скрытые тесты, регрессия, своя "
    "работа — термины те же, что в остальных статьях серии.\n\n"
)


_WORDS = (
    "сторона ведущий прогон тест федерация токен клиент realm сессия транзакция модуль правка "
    "чтение запись цена повтор регрессия провал проход ошибка класс метод файл ветка коммит "
    "проверка подпись ключ сервер запрос ответ таймаут кеш индекс схема миграция адаптер"
)
_VOCABULARY = tuple(_WORDS.split())


def _article(task: int, paragraphs: int) -> str:
    """An article of the series: the shared header, then findings of its own task — word runs
    drawn per task, so two tasks share the header and the vocabulary and nothing else."""
    rng = random.Random(task)
    own = [" ".join(rng.choice(_VOCABULARY) for _ in range(24)) for _ in range(paragraphs)]
    return _SERIES_HEADER + "\n\n".join(own)


def test_a_shared_template_header_alone_does_not_make_two_articles_one() -> None:
    """The shape of defect 7a99f9e4: articles of one measurement series open with the same
    template and share its vocabulary, and say different things. Measured on the live pairs of
    the defect (bodies of 9–39 KB, header a few hundred characters): 0.000–0.060."""
    assert body_containment(_article(3, 40), _article(5, 40)) < MEASURED_BODY_AGREEMENT_FLOOR


def test_a_short_body_that_is_mostly_template_reads_as_its_template() -> None:
    """The limit stated in the module's docstring, pinned so it is a known answer rather than a
    surprise: when the shared template IS most of the text, the measure sees mostly template."""
    assert body_containment(_article(3, 1), _article(5, 1)) >= MEASURED_BODY_AGREEMENT_FLOOR


@pytest.mark.parametrize(
    "body",
    [
        "Η πύλη πέρασε πράσινη επειδή ο έλεγχος δεν έφτασε ποτέ στο αντικείμενο που μετρούσε",
        "البوابة أصبحت خضراء لأن الفحص لم يصل أبدا إلى الشيء الذي كان يقيسه في الواقع",
        "Брама стала зеленою, бо перевірка так і не дійшла до того, що вона мала вимірювати",
    ],
)
def test_a_body_in_any_script_is_seen_by_the_measure(body: str) -> None:
    """Defect 77534ec1: the word class was Latin and Cyrillic only, so a Greek or Arabic body had no
    words, agreed with nothing — itself included — and its duplicate was never named."""
    assert body_containment(body, body) == 1.0
    assert body_containment(body, "an unrelated English body about release scripts and gates") == 0.0

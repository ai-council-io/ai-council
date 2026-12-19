"""Exercise the evidence required for a merge suggestion in the `store_knowledge` receipt.

The receipt's neighbours come from the knowledge vector, which is built from the title and the type
only (ADR-077). Until this check a neighbour above the model's likely-duplicate bar was called a
duplicate on that number alone, and the receipt handed the author a ready `merge_knowledge` that
would retire it. Measured 2026-11-06..12 on project ai_council: four articles of one benchmark series
at 0.901–0.911, raw-data records of one series at 0.914–0.969 — every one a different entry. On the
bodies the articles score 0.000–0.060; the raw-data records share their structure (0.60–0.80) but no
file.

Each case drives the real `_render_stored` with the gateway as the one double: `/knowledge-similar`
answers the neighbours, `GET /knowledge/{fqn}` their bodies under `content` — the key the
`get_knowledge` tool reads off the same route. The raw-data bodies are built by the assembler
`store_knowledge_files` uses, so the fixture cannot drift from the format the check reads.
"""

from __future__ import annotations

import random
from typing import Any
from xml.etree import ElementTree

import httpx
import pytest
from ai_council_shared.embedding_model import MULTILINGUAL_E5_LARGE
from ai_council_shared.retrieval_floors import likely_duplicate_floor_for_model
from mcp_server.knowledge_files import EntryHead, FilePart, ReadFile, render_entry
from mcp_server.knowledge_overlap import MEASURED_BODY_AGREEMENT_FLOOR, body_containment
from mcp_server.tools.branch_anchors import AnchorResolution
from mcp_server.tools.knowledge_tool import _render_stored

from tests.unit.gateway_double import gateway_double

_E5 = MULTILINGUAL_E5_LARGE.name
#: Above e5-large's likely-duplicate bar, where the four articles of the defect stood.
_ABOVE = 0.91
_NEW_FQN = "p::knowledge/note/new"

_WORDS = (
    "сторона ведущий прогон тест федерация токен клиент realm сессия транзакция модуль правка "
    "чтение запись цена повтор регрессия провал проход ошибка класс метод файл ветка коммит "
    "проверка подпись ключ сервер запрос ответ таймаут кеш индекс схема миграция адаптер"
)
_VOCABULARY = tuple(_WORDS.split())


def _article(task: int) -> str:
    """An article of one measurement series: the template it shares, then its own findings."""
    rng = random.Random(task)
    own = "\n\n".join(" ".join(rng.choice(_VOCABULARY) for _ in range(24)) for _ in range(40))
    return (
        f"# Замер keycloak, задача {task}: статья\n\nСерия A и B. Ведущий, скрытые тесты, регрессия, "
        "своя работа — термины те же, что в остальных статьях серии.\n\n" + own
    )


def _record(*files: ReadFile) -> str:
    head = EntryHead(lead="Сырые данные замера keycloak, перенесены с диска без правок.",
                     about="Запись прогона.", refs="`knowledge/note/b261ecfb3325411493afa55dbe32a4d7`")
    return render_entry(head, [FilePart(path=f.shown) for f in files], {f.shown: f for f in files})


def _run_json(run: str, digest: str) -> ReadFile:
    """A run record of the series: the same keys and the same side B, a different side A."""
    side_b = "\n".join(f'  "b_step_{n}": {{"file": "TokenManager.java", "verdict": "kept"}},' for n in range(60))
    side_a = "\n".join(f'  "a_step_{n}": {{"file": "Realm{run}.java", "verdict": "{run}"}},' for n in range(20))
    return ReadFile(shown=f"~/bench/series/{run}.json", text=f"{{\n{side_b}\n{side_a}\n}}\n", sha256=digest * 8)


def _row(fqn: str, title: str, score: float = _ABOVE, tags: list[str] | None = None) -> dict[str, Any]:
    return {"fqn": fqn, "title": title, "type": "note", "score": score, "tags": tags or []}


async def _receipt(
    rows: list[dict[str, Any]],
    bodies: dict[str, str | BaseException],
    *,
    content: str,
    tags: list[str] | None = None,
) -> tuple[str, Any]:
    client = gateway_double(
        find_similar_knowledge={"results": rows, "total": len(rows), "model": _E5, "floor": 0.84},
        get_knowledge={},
    )

    async def read(project_id: str, fqn: str, **_: object) -> dict[str, Any]:
        body = bodies[fqn]
        if isinstance(body, BaseException):
            raise body
        return {"fqn": fqn, "title": "t", "type": "note", "content": body}

    client.get_knowledge.side_effect = read
    out = await _render_stored(
        client, "pid", {"fqn": _NEW_FQN, "linked_count": 0, "upserted": False},
        title="New entry", content=content, entry_type="note", patterns=[],
        resolution=AnchorResolution(anchors=[]), tags=tags,
    )
    return out, client


def test_the_fixture_score_clears_the_bar_it_is_meant_to() -> None:
    assert likely_duplicate_floor_for_model(_E5) <= _ABOVE


class TestEntriesThatAreNotOne:
    @pytest.mark.parametrize("sub, days", [("other-tenant", 30), ("sample-tenant", 30)])
    async def test_distinct_entries_with_a_shared_template_stay_similar(self, sub: str, days: int) -> None:
        template = (
            "## Выпуск лицензии\n\n"
            "| Поле | Значение |\n| --- | --- |\n| sub | {sub} |\n| days | {days} |\n\n"
            "## Проверено\n\n"
            "Отпечаток ключа сверили с конфигурацией сервиса перед выпуском лицензии. "
            "Срок записали в формате RFC3339 после проверки часового пояса. "
            "Сам токен здесь не записан и хранится отдельно от этой записи."
        )
        new = template.format(sub="sample-tenant", days=60)
        other = template.format(sub=sub, days=days)
        assert body_containment(new, other) >= MEASURED_BODY_AGREEMENT_FLOOR
        distinct_fqn = "p::knowledge/changelog/distinct-entry"
        copy_fqn = "p::knowledge/changelog/copied-entry"
        out, _ = await _receipt(
            [_row(distinct_fqn, "Другой выпуск"), _row(copy_fqn, "Копия выпуска")],
            {distinct_fqn: other, copy_fqn: new},
            content=new,
        )
        tree = ElementTree.fromstring(out)
        assert [e.get("fqn") for e in tree.findall("./likely_duplicates/entry")] == [copy_fqn]
        similar = tree.find("./similar_entries/entry")
        assert similar is not None and similar.get("fqn") == distinct_fqn
        assert "shared wording" in similar.get("duplicate_check", "")
        assert f'source_fqns="{copy_fqn}"' in out

    async def test_articles_of_one_series_are_not_offered_for_merging(self) -> None:
        out, _ = await _receipt(
            [_row("p::knowledge/note/task7", "Замер keycloak, задача 7")],
            {"p::knowledge/note/task7": _article(7)},
            content=_article(3),
        )
        assert "<likely_duplicates" not in out, out
        assert "merge_knowledge(" not in out, "a ready command to retire a different entry"
        assert "Замер keycloak, задача 7" in out, "the neighbour is still shown"
        assert "bodies differ" in out, "and the receipt says why it is not a duplicate"

    async def test_records_of_different_files_are_not_duplicates_however_alike(self) -> None:
        new = _record(_run_json("r2", "aa"))
        old = _record(_run_json("r1", "bb"))
        # The control: on the bodies alone this pair reads as one, so the check below can only
        # pass by reading the files the two entries record.
        assert body_containment(new, old) >= MEASURED_BODY_AGREEMENT_FLOOR
        out, _ = await _receipt(
            [_row("p::knowledge/note/r1", "Сырые данные замера keycloak, r1")],
            {"p::knowledge/note/r1": old},
            content=new,
        )
        assert "<likely_duplicates" not in out, out
        assert "merge_knowledge(" not in out
        assert "no file in common" in out

    async def test_records_with_a_shared_file_can_both_have_unique_files(self) -> None:
        shared = _run_json("shared", "aa")
        new = _record(shared, _run_json("r2", "bb"))
        old = _record(shared, _run_json("r1", "cc"))
        assert body_containment(new, old) >= MEASURED_BODY_AGREEMENT_FLOOR
        out, _ = await _receipt(
            [_row("p::knowledge/note/r1", "Earlier run")],
            {"p::knowledge/note/r1": old},
            content=new,
        )
        assert "<likely_duplicates" not in out, out
        assert "merge_knowledge(" not in out
        assert "both entries list files unique" in out

    async def test_entries_about_different_tickets_are_not_read_at_all(self) -> None:
        out, client = await _receipt(
            [_row("p::knowledge/note/t2", "Ticket 10543", tags=["ticket_id=10543"])],
            {},
            content="distillation of ticket 10542",
            tags=["ticket_id=10542"],
        )
        assert "<likely_duplicates" not in out
        assert "different ticket" in out
        assert client.get_knowledge.await_count == 0, "a different ticket is decided by its tag"

    async def test_a_neighbour_below_the_title_bar_is_not_read(self) -> None:
        out, client = await _receipt(
            [_row("p::knowledge/note/near", "Related entry", score=0.86)], {}, content=_article(3),
        )
        assert "<similar_entries" in out and "Related entry" in out
        assert client.get_knowledge.await_count == 0


class TestEntriesThatAreOne:
    async def test_a_note_written_twice_is_a_likely_duplicate(self) -> None:
        body = _article(4)
        out, _ = await _receipt(
            [_row("p::knowledge/note/old", "Written yesterday")],
            {"p::knowledge/note/old": body + "\n\nOne more sentence was added today."},
            content=body,
        )
        assert "<likely_duplicates" in out, out
        assert "merge_knowledge(" in out
        assert 'body_overlap="1.00"' in out, "the evidence is printed beside the verdict"

    async def test_a_record_whose_files_the_new_entry_holds_is_a_likely_duplicate(self) -> None:
        """The positive control of the files reading, the shape met live: an entry whose ten files
        all stand in a larger one at 0.97 (`a7b7e39e` inside `a6dca91c`)."""
        shared = _run_json("r1", "bb")
        out, _ = await _receipt(
            [_row("p::knowledge/note/r1", "Сырые данные замера keycloak, r1")],
            {"p::knowledge/note/r1": _record(shared)},
            content=_record(shared, _run_json("copy", "cc")),
        )
        assert "<likely_duplicates" in out, out
        assert "merge_knowledge(" in out


class TestABodyThatCouldNotBeRead:
    async def test_it_is_not_judged_and_says_so(self) -> None:
        out, _ = await _receipt(
            [_row("p::knowledge/note/far", "Unreadable neighbour")],
            {"p::knowledge/note/far": httpx.ConnectError("graph-service is restarting")},
            content=_article(3),
        )
        assert "<likely_duplicates" not in out
        assert "merge_knowledge(" not in out, "no verdict, so no command"
        assert "<degraded" in out and 'kind="likely_duplicates"' in out, out
        assert "not judged" in out and "Unreadable neighbour" in out


class TestWhatTheReceiptPrints:
    async def test_a_neighbour_s_title_and_reason_survive_a_parser(self) -> None:
        """Titles come from other authors and the reason quotes a gateway error: both are escaped."""
        poison = 'a < b & c > d "quoted" </title><injected/>'
        out, _ = await _receipt(
            [_row("p::knowledge/note/far", poison), _row("p::knowledge/note/twin", poison)],
            {"p::knowledge/note/far": httpx.ConnectError(poison), "p::knowledge/note/twin": _article(3)},
            content=_article(3),
        )
        tree = ElementTree.fromstring(out)
        titles = [e.text or "" for e in tree.iter("entry")]
        assert titles.count(poison) == 2, out
        reasons = [e.get("duplicate_check", "") for e in tree.iter("entry")]
        assert any(poison in r for r in reasons), "the unread reason carries the error verbatim"

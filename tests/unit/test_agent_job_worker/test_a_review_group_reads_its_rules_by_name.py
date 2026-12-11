"""The host worker reads a group's rules BY NAME and hands back a bounded answer (v10, ADR-169).

Three properties, each on an input where the wrong version answers differently:

* **the same prompt** — a group whose rules arrive by name produces the prompt, byte for byte,
  that the same rules carried inline produced. The fingerprint signs the rules; the model must
  read exactly those, in that order;
* **refused before a model** — a name the worker cannot read (never staged, reclaimed, a bind
  mount pointing elsewhere) fails the group with the name and the place it looked, before a model
  is spent. Reviewing against the rules it DID find would sign the unit with rules the model never
  read;
* **bounded** — an answer larger than `REVIEW_REPLY_CAP_BYTES`, as Temporal will carry it, is
  refused by size: sixteen answers share one result message, and one long answer would otherwise
  cost the fifteen beside it.

And the envelope says how many rule bodies reached the prompt (`rules_read`), inline and named
together, which is what review-service compares with what it sent.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from agent_job_worker.activities import review
from ai_council_shared.agent_job_contract import (
    REVIEW_EXAMINED_FIELDS,
    REVIEW_EXAMINED_KEY,
    REVIEW_REPLY_CAP_BYTES,
    ReviewGroupInput,
    ReviewUnitInput,
    ReviewVerdict,
    review_answer_wire_bytes,
    unwrap_review_answer,
)
from ai_council_shared.self_correct import CorrectedResult
from ai_council_shared.staging import REVIEW_RULES_AREA, StagingArea, staged_rule_name

_RULES = [
    "The gateway is a thin proxy; business logic lives in a domain service.",
    "Правило проекта: сервисный слой не вызывает репозиторий напрямую.",
]
_IDENTITIES = [(f"p::convention/r{i}", str(i) * 64) for i in range(len(_RULES))]
_MATERIAL = "--- api/gateway.py ---\n@@ -1 +1 @@\n-old\n+new_call_to_domain()"


def _group(**overrides: object) -> ReviewGroupInput:
    values: dict = {
        "anchor": "api",
        "units": [ReviewUnitInput(
            path="api/gateway.py", operation="modified",
            hunks="@@ -1 +1 @@\n-old\n+new_call_to_domain()",
        )],
        "model": "claude-opus-5",
        "language": "en",
    }
    values.update(overrides)
    return ReviewGroupInput(**values)  # type: ignore[arg-type]


def _stage(clones: Path, identities: list[tuple[str, str]], texts: list[str]) -> list[str]:
    area = StagingArea(clones, REVIEW_RULES_AREA)
    area.root.mkdir(parents=True, exist_ok=True)
    names = []
    for (fqn, content_hash), text in zip(identities, texts, strict=True):
        name = staged_rule_name(fqn, content_hash)
        area.path(name).write_text(text, encoding="utf-8")
        names.append(name)
    return names


def _answer() -> str:
    return json.dumps({"findings": [], REVIEW_EXAMINED_KEY: [{
        REVIEW_EXAMINED_FIELDS["file_path"]: "api/gateway.py",
        REVIEW_EXAMINED_FIELDS["verdict"]: ReviewVerdict.REVIEWED,
        REVIEW_EXAMINED_FIELDS["reason"]: "",
    }]})


@pytest.fixture
def clones(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(review.settings, "clones_dir", str(tmp_path))
    return tmp_path


@pytest.mark.asyncio
async def test_rules_read_by_name_make_the_prompt_rules_carried_inline_make(
    clones: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    names = _stage(clones, _IDENTITIES, _RULES)
    prompts: list[str] = []

    async def _fake_run_agent(**kwargs: object) -> CorrectedResult:
        prompts.append(str(kwargs["prompt"]))
        return CorrectedResult(value=_answer(), attempts=1)

    monkeypatch.setattr(review.agent_runner, "run_agent", _fake_run_agent)

    await review.run_review_group(_group(rule_refs=names))
    await review.run_review_group(_group(rules=list(_RULES)))

    assert prompts[0] == prompts[1]
    assert _RULES[1] in prompts[0]


@pytest.mark.asyncio
async def test_inline_rules_come_first_and_every_one_is_counted(
    clones: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    names = _stage(clones, _IDENTITIES[1:], _RULES[1:])
    prompts: list[str] = []

    async def _fake_run_agent(**kwargs: object) -> CorrectedResult:
        prompts.append(str(kwargs["prompt"]))
        return CorrectedResult(value=_answer(), attempts=1)

    monkeypatch.setattr(review.agent_runner, "run_agent", _fake_run_agent)

    answer = unwrap_review_answer(
        await review.run_review_group(_group(rules=_RULES[:1], rule_refs=names)),
    )

    assert answer.rules_read == 2  # noqa: PLR2004 - one inline, one by name
    assert prompts[0].index(_RULES[0]) < prompts[0].index(_RULES[1])


@pytest.mark.asyncio
async def test_a_name_the_worker_cannot_read_refuses_the_group_before_a_model(
    clones: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    present = _stage(clones, _IDENTITIES[:1], _RULES[:1])
    missing = staged_rule_name(*_IDENTITIES[1])
    called: list[object] = []

    async def _fake_run_agent(**kwargs: object) -> CorrectedResult:
        called.append(kwargs)
        return CorrectedResult(value=_answer(), attempts=1)

    monkeypatch.setattr(review.agent_runner, "run_agent", _fake_run_agent)

    with pytest.raises(review.ReviewGroupError) as refused:
        await review.run_review_group(_group(rule_refs=[*present, missing]))

    assert called == [], "a model was spent on a group missing one of its rules"
    assert missing in str(refused.value)
    assert REVIEW_RULES_AREA in str(refused.value)
    assert "Nothing was reviewed" in str(refused.value)


@pytest.mark.asyncio
async def test_an_empty_rule_body_refuses_rather_than_reads_as_a_rule(
    clones: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    names = _stage(clones, _IDENTITIES[:1], ["   \n"])

    async def _fake_run_agent(**_kwargs: object) -> CorrectedResult:
        return CorrectedResult(value=_answer(), attempts=1)

    monkeypatch.setattr(review.agent_runner, "run_agent", _fake_run_agent)

    with pytest.raises(review.ReviewGroupError, match="empty"):
        await review.run_review_group(_group(rule_refs=names))


@pytest.mark.asyncio
async def test_an_answer_over_the_cap_is_refused_by_size(
    clones: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    long_comment = "Длинное замечание ревьюера. " * (REVIEW_REPLY_CAP_BYTES // 40)
    reply = json.dumps({"findings": [{"file": "api/gateway.py", "quote": "x",
                                      "comment": long_comment}],
                        REVIEW_EXAMINED_KEY: json.loads(_answer())[REVIEW_EXAMINED_KEY]})

    async def _fake_run_agent(**_kwargs: object) -> CorrectedResult:
        return CorrectedResult(value=reply, attempts=1)

    monkeypatch.setattr(review.agent_runner, "run_agent", _fake_run_agent)

    with pytest.raises(review.ReviewGroupError) as refused:
        await review.run_review_group(_group(rules=list(_RULES)))

    assert str(REVIEW_REPLY_CAP_BYTES) in str(refused.value)


@pytest.mark.asyncio
async def test_an_answer_under_the_cap_is_handed_back_whole(
    clones: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The control: the cap measures the answer, it does not refuse answers."""
    async def _fake_run_agent(**_kwargs: object) -> CorrectedResult:
        return CorrectedResult(value=_answer(), attempts=1)

    monkeypatch.setattr(review.agent_runner, "run_agent", _fake_run_agent)

    wrapped = await review.run_review_group(_group(rules=list(_RULES)))

    assert review_answer_wire_bytes(wrapped) < REVIEW_REPLY_CAP_BYTES
    assert unwrap_review_answer(wrapped).reply == _answer()

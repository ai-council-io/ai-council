"""`run_knowledge_review` end to end, the model scripted at the CLI's boundary (ADR-195, KC-2.4, KC-2.19).

The fake below is a real executable: the activity runs through the real `_spawn_agent`, so the argv
the CLI receives, the stream it prints and the reader of that stream are the production ones — only
the model's answer is scripted, attempt by attempt. A fake handing back parsed objects would skip
the layer the answer is judged in.

What it holds: one verdict per TASK the run was given — a code task with its diff, a pair task with
both entries (R-KR-50) — an answer kept as the reviewer gave it and stored with the task it answers,
a task it could not review named with its reason, a refusal named and nothing applied (R-KR-41), a
task left unanswered after the one correction failed with that said; a search that failed the
reviewer reported, whether the runner saw it fail or the reviewer said so (R-KR-12); the reviewer
standing in its line's checkout, given exactly the read-only tools and the schema, its token in a
private file that is gone after the run; a task whose texts are too big or unreadable costs no
model; every ground looked up in the task's own texts, the checkout or the gateway (R-KR-16).

Since KR-65 a run asks each task of the tier its kind names (`knowledge_review.tier_of`): its pairs
of the short call, its code tasks of the agent — so the fake answers each tier from its own script.
"""

from __future__ import annotations

import http.server
import json
import stat
import sys
import threading
import urllib.parse
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any, ClassVar

import pytest
from agent_job_worker.activities import knowledge_review as job_module
from ai_council_shared import knowledge_review as kr
from ai_council_shared.agent_budgets import KNOWLEDGE_REVIEW_ENTRIES_PER_RUN
from ai_council_shared.agent_job_contract import (
    AGENT_JOB_CONTRACT_VERSION,
    FAILED_BY_INSTRUMENT,
    FAILED_BY_REVIEWER,
    KNOWLEDGE_REVIEW_ANSWERED,
    KNOWLEDGE_REVIEW_COULD_NOT_REVIEW,
    KNOWLEDGE_REVIEW_FAILED,
    KNOWLEDGE_REVIEW_REFUSED,
    KNOWLEDGE_REVIEW_TASK_CODE,
    KNOWLEDGE_REVIEW_TASK_PAIR,
    TIER_AGENT,
    TIER_SHORT,
    KnowledgeReviewInput,
    KnowledgeReviewItem,
    KnowledgeReviewSymbol,
)
from ai_council_shared.staging import KNOWLEDGE_REVIEW_AREA, REVIEW_CHECKOUT_AREA
from temporalio.exceptions import ApplicationError

from tests.scale_profile import HEADROOM

pytestmark = pytest.mark.requirement("R-KR-09", "R-KR-11", "R-KR-50")

PROJECT, REPO, RUN = "11111111-2222-3333-4444-555555555555", "repo-1", "run-1"
X, Y = f"{PROJECT}::knowledge/note/x", f"{PROJECT}::knowledge/note/y"
#: The code task asks about x; the pair task asks what y, the newer entry, is to x.
XR, YR = "p::claim-review/x", "p::claim-review/y"
DIFF = "--- a/m.py\n+++ b/m.py\n@@ -1,2 +1,2 @@\n def f(x):\n-    return x\n+    return x + 1\n"

_FAKE = r'''#!{python}
import json, os, sys
prompt = sys.stdin.read()
log = os.environ["FAKE_CLAUDE_LOG"]
# The agent is granted tools; the short call runs in the one-shot posture with none (`build_agent_argv`).
tier = "agent" if "--allowedTools" in sys.argv else "short"
with open(log, "a") as f:
    f.write(json.dumps({{"argv": sys.argv[1:], "cwd": os.getcwd(), "prompt": prompt, "tier": tier,
                         "config": open(sys.argv[sys.argv.index("--mcp-config") + 1]).read()
                         if "--mcp-config" in sys.argv else ""}}) + "\n")
calls = [json.loads(line) for line in open(log)]
answers = json.loads(os.environ["FAKE_CLAUDE_ANSWERS"])
if isinstance(answers, dict):
    answers = answers.get(tier) or []
    attempt = sum(1 for call in calls if call["tier"] == tier)
else:
    attempt = len(calls)
if not answers:
    sys.exit("no answer is scripted for a call of the " + tier + " tier")
answer = answers[min(attempt, len(answers)) - 1]
def emit(event):
    print(json.dumps(event), flush=True)
emit({{"type": "system", "subtype": "init"}})
for event in answer.get("events", []):
    emit(event)
if answer.get("text"):
    emit({{"type": "assistant", "message": {{"content": [{{"type": "text", "text": answer["text"]}}]}}}})
obj = answer.get("object")
emit({{"type": "result", "subtype": "success", "is_error": False, "result": json.dumps(obj),
      "structured_output": obj}})
'''


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The clones volume as the host sees it: the run's checkout and its staged bodies."""
    clones = tmp_path / "clones"
    checkout = clones / REVIEW_CHECKOUT_AREA / PROJECT / REPO / RUN
    checkout.mkdir(parents=True)
    (checkout / "m.py").write_text("def f(x):\n    return x + 1\n")
    material = clones / KNOWLEDGE_REVIEW_AREA / PROJECT / RUN
    material.mkdir(parents=True)
    (material / "x.md").write_text("`f` adds one to its argument.")
    (material / "y.md").write_text("The module uses a cache.")
    (material / "x.diff").write_text(DIFF)
    script = tmp_path / "claude"
    script.write_text(_FAKE.format(python=sys.executable))
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("FAKE_CLAUDE_LOG", str(tmp_path / "calls.jsonl"))
    monkeypatch.setattr(job_module.settings, "claude_binary", str(script))
    monkeypatch.setattr(job_module.settings, "clones_dir", str(clones))
    return tmp_path


def _answers(monkeypatch: pytest.MonkeyPatch, *answers: dict[str, Any]) -> None:
    """One script for every call, attempt by attempt, whichever tier is asked."""
    monkeypatch.setenv("FAKE_CLAUDE_ANSWERS", json.dumps(list(answers)))


def _tiers(
    monkeypatch: pytest.MonkeyPatch, *, short: list[dict[str, Any]] | None = None,
    agent: list[dict[str, Any]] | None = None,
) -> None:
    """A script per tier, attempt by attempt within it: a call of a tier with no script fails."""
    monkeypatch.setenv("FAKE_CLAUDE_ANSWERS", json.dumps({"short": short or [], "agent": agent or []}))


def _calls(world: Path) -> list[dict[str, Any]]:
    log = world / "calls.jsonl"
    return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []


def _job(**overrides: Any) -> KnowledgeReviewInput:  # noqa: ANN401
    job = KnowledgeReviewInput(
        project_id=PROJECT, run_id=RUN, repo_id=REPO, branch="main", commit="c1",
        checkout_segments=[PROJECT, REPO, RUN], material_segments=[PROJECT, RUN],
        items=[
            # A code task carries the code its position was checked on, as the queue hands it; the
            # agent it is asked of reads that code in its checkout (KR-65).
            KnowledgeReviewItem(
                request_fqn=XR, task=KNOWLEDGE_REVIEW_TASK_CODE, entry_fqn=X, entry_title="x",
                body_ref="x.md", content_chars=29, reasons=["code_changed"], from_commit="c0",
                evidence_ref="x.diff", symbols=[_symbol()],
            ),
            KnowledgeReviewItem(
                request_fqn=YR, task=KNOWLEDGE_REVIEW_TASK_PAIR, entry_fqn=Y, entry_title="y",
                body_ref="y.md", content_chars=24, reasons=["similar_entry"],
                other_entry_fqn=X, other_entry_title="x", other_body_ref="x.md", other_content_chars=29,
            ),
        ],
        model="claude-sonnet-5", mcp_token="reviewer-token",
    )
    for key, value in overrides.items():
        setattr(job, key, value)
    return job


def _symbol() -> KnowledgeReviewSymbol:
    """The code the code task's position was checked on, as the checkout's `m.py` has it."""
    return KnowledgeReviewSymbol(
        identity="python_function/m.f", name="f", kind="Function", file_path="m.py",
        start_line=1, end_line=2, fingerprint_now="b", fingerprint_checked="a",
    )


def _reviewed(task: str = "1") -> dict[str, Any]:
    """The code task's answer: x still holds at the line's code."""
    return {
        "task": task, "outcome": kr.REVIEWED, "reason": "", "kind": "code_description",
        "still_holds": kr.HOLDS, "divergence": "", "relation": "", "what": "",
        "checked_symbols": ["python_function/m.f"],
        "grounds": [{"source": "code", "ref": "m.py:2", "quote": "return x + 1"}],
    }


def _paired(task: str = "2") -> dict[str, Any]:
    """The pair task's answer: y stands alongside x."""
    return {
        "task": task, "outcome": kr.REVIEWED, "reason": "", "kind": "", "still_holds": "",
        "divergence": "", "relation": kr.ALONGSIDE, "what": "", "checked_symbols": [],
        "grounds": [{"source": "entry", "ref": "", "quote": "The module uses a cache."}],
    }


def _could_not(task: str = "2") -> dict[str, Any]:
    return {
        "task": task, "outcome": kr.COULD_NOT_REVIEW, "reason": "no cache in this checkout",
        "kind": "", "still_holds": "", "divergence": "", "relation": "", "what": "",
        "checked_symbols": [], "grounds": [],
    }


def _object(*verdicts: dict[str, Any], failures: list[dict[str, str]] | None = None) -> dict[str, Any]:
    return {kr.ANSWER_KEY: list(verdicts), kr.SEARCH_FAILURES_KEY: failures or []}


def _by_request(outcome: Any) -> dict[str, Any]:  # noqa: ANN401
    return {v.request_fqn: v for v in outcome.verdicts}


async def test_every_entry_gets_its_verdict_in_the_reviewer_s_posture(
    world: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _tiers(monkeypatch, short=[{"object": _object(_could_not("1"))}], agent=[{"object": _object(_reviewed())}])

    outcome = await job_module.run_knowledge_review(_job())

    verdicts = _by_request(outcome)
    assert verdicts[XR].outcome == KNOWLEDGE_REVIEW_ANSWERED
    # The reviewer's words, and where the worker found its quote (KR-13): line 2 of `m.py`.
    assert json.loads(verdicts[XR].answer_json) == {
        **_reviewed(), "form": KNOWLEDGE_REVIEW_TASK_CODE, "entry_fqn": X, "other_entry_fqn": "",
        "grounds": [{**_reviewed()["grounds"][0], "file": "m.py", "line": 2}],
    }
    assert (verdicts[YR].outcome, verdicts[YR].cause) == (
        KNOWLEDGE_REVIEW_COULD_NOT_REVIEW, "no cache in this checkout",
    )
    # KR-65: the pair is the short call's and the code task the agent's — one call each, the short first.
    short, agent = _calls(world)
    assert _is_short(short) and not _is_short(agent)
    argv = agent["argv"]
    assert agent["cwd"].endswith(f"{REVIEW_CHECKOUT_AREA}/{PROJECT}/{REPO}/{RUN}")
    assert json.loads(argv[argv.index("--json-schema") + 1]) == kr.knowledge_review_output_schema(
        TIER_AGENT,
    )
    assert argv[argv.index("--model") + 1] == "claude-sonnet-5"
    assert "`f` adds one to its argument." in agent["prompt"]
    assert f"<diff>\n{DIFF}\n</diff>" in agent["prompt"], "the code task carries its staged diff"
    assert "<other_entry>\n`f` adds one to its argument.\n</other_entry>" in short["prompt"]
    assert "<entry>\nThe module uses a cache.\n</entry>" in short["prompt"]


@pytest.mark.requirement("R-KR-07")
async def test_an_entry_that_withdraws_its_opening_far_below_reaches_the_model_whole(
    world: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """KC-3.1: an old-base entry whose amendment lies far below its opening is read whole from the
    run's material — the verdict can follow the amendment, not the opening it withdrew."""
    body = "`f` adds one to its argument.\n" + "context. " * 15_000 + "\nAMENDMENT: the opening is withdrawn.\n"
    (world / "clones" / KNOWLEDGE_REVIEW_AREA / PROJECT / RUN / "x.md").write_text(body)
    job = _job()
    job.items[0].content_chars = job.items[1].other_content_chars = len(body)
    _tiers(monkeypatch, short=[{"object": _object(_could_not("1"))}], agent=[{"object": _object(_reviewed())}])

    await job_module.run_knowledge_review(job)

    short, agent = _calls(world)
    assert f"<entry>\n{body}\n</entry>" in agent["prompt"]
    assert f"<other_entry>\n{body}\n</other_entry>" in short["prompt"]


@pytest.mark.requirement("R-KR-20")
async def test_an_answered_run_names_the_prompt_its_own_code_built(
    world: Path, monkeypatch: pytest.MonkeyPatch,  # noqa: ARG001
) -> None:
    """A measurement of the reviewer counts only for the prompt it was made with, and the worker is
    the one that knows which prompt it sent: an older worker builds an older prompt."""
    _tiers(monkeypatch, short=[{"object": _object(_could_not("1"))}], agent=[{"object": _object(_reviewed())}])

    outcome = await job_module.run_knowledge_review(_job())

    assert outcome.prompt_identity == kr.knowledge_review_prompt_identity()


@pytest.mark.requirement("R-KR-41")
async def test_a_refusal_is_named_and_nothing_is_answered(
    world: Path, monkeypatch: pytest.MonkeyPatch,  # noqa: ARG001
) -> None:
    """A model that declines is named as having declined, on either tier: the pair the short call
    declined and the code task the agent declined each close refused, and nothing is answered."""
    refusal = {"text": "I'm sorry, but I can't help with reviewing this.", "object": _object()}
    _answers(monkeypatch, refusal)

    outcome = await job_module.run_knowledge_review(_job())

    assert {v.outcome for v in outcome.verdicts} == {KNOWLEDGE_REVIEW_REFUSED}
    assert all("refused" in v.cause for v in outcome.verdicts)
    assert outcome.attempts == 4, "two attempts on each tier"


async def test_an_entry_still_unanswered_after_the_correction_fails_alone(
    world: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _tiers(monkeypatch, short=[{"object": _object()}], agent=[{"object": _object(_reviewed())}])

    outcome = await job_module.run_knowledge_review(_job())

    verdicts = _by_request(outcome)
    assert verdicts[XR].outcome == KNOWLEDGE_REVIEW_ANSWERED
    assert verdicts[YR].outcome == KNOWLEDGE_REVIEW_FAILED
    assert Y in verdicts[YR].cause
    short = [call for call in _calls(world) if _is_short(call)]
    assert len(short) == 2, "the missing task was worth one correction"
    assert "task 1" in short[1]["prompt"], "the correction names the task by its number"
    assert len(_calls(world)) == 3


async def test_the_correction_that_answers_it_is_taken(
    world: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _tiers(
        monkeypatch,
        short=[{"object": _object()}, {"object": _object(_paired("1"))}],
        agent=[{"object": _object(_reviewed())}],
    )

    outcome = await job_module.run_knowledge_review(_job())

    assert {v.outcome for v in outcome.verdicts} == {KNOWLEDGE_REVIEW_ANSWERED}
    stored = json.loads(_by_request(outcome)[YR].answer_json)
    assert (stored["form"], stored["entry_fqn"], stored["other_entry_fqn"]) == (
        KNOWLEDGE_REVIEW_TASK_PAIR, Y, X,
    ), "a pair verdict names both entries it is about"
    assert outcome.corrected is True


@pytest.mark.requirement("R-KR-12")
async def test_a_search_that_failed_the_reviewer_is_reported_both_ways(
    world: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    failed_call = [
        {"type": "assistant", "message": {"content": [{
            "type": "tool_use", "id": "t1", "name": "mcp__ai-council__search_code",
            "input": {"query": "cache"},
        }]}},
        {"type": "user", "message": {"content": [{
            "type": "tool_result", "tool_use_id": "t1", "is_error": True,
            "content": "Error: the gateway answered 500",
        }]}},
    ]
    declared = [{"tool": "grep_code", "query": "lru_cache", "why": "empty; Grep found it"}]
    _tiers(monkeypatch, short=[{"object": _object(_could_not("1"))}], agent=[{
        "events": failed_call,
        "object": _object(_reviewed(), failures=declared),
    }])

    outcome = await job_module.run_knowledge_review(_job())

    reported = {(f.tool, f.query, f.observed) for f in outcome.tool_failures}
    assert ("mcp__ai-council__search_code", '{"query": "cache"}', True) in reported
    assert ("grep_code", "lru_cache", False) in reported


async def test_a_task_too_big_or_unreadable_costs_no_model(
    world: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _answers(monkeypatch, {"object": _object()})
    job = _job()
    job.items[0].content_chars = kr.ENTRY_MAX_CHARS + 1
    job.items[1].other_body_ref = "gone.md"

    outcome = await job_module.run_knowledge_review(job)

    verdicts = _by_request(outcome)
    assert verdicts[XR].outcome == KNOWLEDGE_REVIEW_COULD_NOT_REVIEW
    assert f"{kr.ENTRY_MAX_CHARS:,}" in verdicts[XR].cause
    assert verdicts[YR].outcome == KNOWLEDGE_REVIEW_FAILED, "the other entry's body is part of the task"
    assert "gone.md" in verdicts[YR].cause
    assert _calls(world) == []


async def test_a_pair_whose_other_entry_is_too_big_costs_no_model(
    world: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _answers(monkeypatch, {"object": _object(_reviewed())})
    job = _job()
    job.items[1].other_content_chars = kr.ENTRY_MAX_CHARS + 1

    outcome = await job_module.run_knowledge_review(job)

    assert _by_request(outcome)[YR].outcome == KNOWLEDGE_REVIEW_COULD_NOT_REVIEW
    [call] = _calls(world)
    assert not _is_short(call), "with its one pair closed, the run asks no short call"
    assert "— pair task" not in call["prompt"] and "# 1 task." in call["prompt"]


async def test_a_missing_checkout_fails_the_run_with_the_place_named(
    world: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _answers(monkeypatch, {"object": _object(_reviewed(), _could_not())})

    outcome = await job_module.run_knowledge_review(_job(checkout_segments=[PROJECT, REPO, "gone"]))

    assert {v.outcome for v in outcome.verdicts} == {KNOWLEDGE_REVIEW_FAILED}
    assert "gone" in outcome.problem
    assert _calls(world) == []


async def test_no_token_fails_closed(world: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _answers(monkeypatch, {"object": _object(_reviewed(), _could_not())})

    outcome = await job_module.run_knowledge_review(_job(mcp_token=""))

    assert {v.outcome for v in outcome.verdicts} == {KNOWLEDGE_REVIEW_FAILED}
    assert _calls(world) == []


async def test_a_newer_contract_is_refused_by_name(world: Path) -> None:  # noqa: ARG001
    with pytest.raises(ApplicationError) as refused:
        await job_module.run_knowledge_review(_job(contract_version=AGENT_JOB_CONTRACT_VERSION + 1))

    assert refused.value.type == "AgentJobContractTooNew"


def test_the_worker_finds_the_activity_by_its_name() -> None:
    from agent_job_worker.registry import collect_host_activities

    names = {getattr(a, "__temporal_activity_definition").name for a in collect_host_activities()}
    assert "run_knowledge_review" in names


# --- grounds are found word for word (R-KR-16) ---------------------------------------------------


class _Gateway(http.server.BaseHTTPRequestHandler):
    """The api-gateway as the host sees it: one readable entry and one rule, everything else 404.

    An absent address answers 404 because the real routes do (since 2026-10-14, pinned by
    `tests/unit/test_contracts/test_a_read_of_an_absent_entry_says_so.py`); before that they
    answered 200 with an `error` key, and this double was the one place that said otherwise.
    """

    entries: ClassVar[dict[str, dict[str, str]]] = {}
    rules: ClassVar[dict[str, dict[str, str]]] = {}
    seen: ClassVar[list[tuple[str, str]]] = []
    #: Addresses the gateway fails on with a 500 — Council's own instrument breaking, not an absence.
    broken: ClassVar[set[str]] = set()

    def do_GET(self) -> None:  # noqa: N802 — the stdlib names the handler
        self.seen.append((self.path, self.headers.get("Authorization", "")))
        found: dict[str, str] | None = None
        for prefix, held in (
            (f"/api/v1/projects/{PROJECT}/knowledge/", self.entries),
            (f"/api/v1/projects/{PROJECT}/conventions/", self.rules),
        ):
            if self.path.startswith(prefix):
                address = urllib.parse.unquote(self.path.removeprefix(prefix))
                if address in self.broken:
                    self.send_response(500)
                    self.end_headers()
                    return
                found = held.get(address)
        body = json.dumps(found or {"detail": "not found"}).encode()
        self.send_response(200 if found else 404)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002, ANN401 — the stdlib's signature
        del format, args


@pytest.fixture
def gateway(monkeypatch: pytest.MonkeyPatch) -> Iterator[type[_Gateway]]:
    _Gateway.entries = {"knowledge/note/z": {"title": "Cache", "content": "The cache is gone since v2."}}
    _Gateway.rules = {
        "convention/no-trackers": {"name": "No trackers in docs", "description": RULE_TEXT},
    }
    _Gateway.seen = []
    _Gateway.broken = set()
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Gateway)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setattr(job_module.settings, "gateway_url", f"http://127.0.0.1:{server.server_port}")
    try:
        yield _Gateway
    finally:
        server.shutdown()
        server.server_close()


def _grounded(*grounds: dict[str, str]) -> dict[str, Any]:
    """The code task's answer, resting on ``grounds``."""
    return {**_reviewed(), "grounds": list(grounds)}


def _code(quote: str, ref: str = "m.py:2") -> dict[str, str]:
    return {"source": "code", "ref": ref, "quote": quote}


@pytest.mark.requirement("R-KR-16")
async def test_a_ground_found_in_its_source_is_checked(
    world: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _tiers(monkeypatch, short=[{"object": _object(_could_not("1"))}], agent=[{"object": _object(
        _grounded(_code("def f(x):\n        return x + 1"),
                  {"source": "entry", "ref": "", "quote": "adds one to its argument"}),
    )}])

    verdict = _by_request(await job_module.run_knowledge_review(_job()))[XR]

    assert verdict.outcome == KNOWLEDGE_REVIEW_ANSWERED
    assert len(_calls(world)) == 2, "a verdict whose grounds are found costs no correction"


@pytest.mark.requirement("R-KR-16")
async def test_a_fabricated_quote_is_sent_back_and_the_corrected_one_is_checked(
    world: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _tiers(
        monkeypatch,
        short=[{"object": _object(_could_not("1"))}],
        agent=[
            {"object": _object(_grounded(_code("return x * 2")))},
            {"object": _object(_grounded(_code("return x + 1")))},
        ],
    )

    outcome = await job_module.run_knowledge_review(_job())

    agent = [call for call in _calls(world) if not _is_short(call)]
    assert len(agent) == 2
    assert "word for word" in agent[1]["prompt"]
    assert "'return x * 2'" in agent[1]["prompt"]
    assert _by_request(outcome)[XR].outcome == KNOWLEDGE_REVIEW_ANSWERED
    assert outcome.corrected


@pytest.mark.requirement("R-KR-16")
async def test_a_quote_never_found_fails_the_entry_with_the_quote_named_and_no_answer(
    world: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _tiers(monkeypatch, short=[{"object": _object(_could_not("1"))}], agent=[{"object": _object(
        _grounded(_code("return x * 2"), _code("return x + 1")),
    )}])

    by_request = _by_request(await job_module.run_knowledge_review(_job()))

    assert len(_calls(world)) == 3, "the agent's two attempts and the short call's one"
    x = by_request[XR]
    assert (x.outcome, x.answer_json) == (KNOWLEDGE_REVIEW_FAILED, ""), "nothing to apply"
    assert x.tier == TIER_AGENT, "the code task is the agent's, and no tier comes after it"
    assert "word for word" in x.cause
    assert "'return x * 2'" in x.cause
    assert "m.py:2" in x.cause
    assert by_request[YR].outcome == KNOWLEDGE_REVIEW_COULD_NOT_REVIEW, "the other task is not touched"


@pytest.mark.requirement("R-KR-16")
async def test_an_entry_ground_is_looked_up_in_the_entry_the_task_is_about(
    world: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _tiers(monkeypatch, short=[{"object": _object(_could_not("1"))}], agent=[{"object": _object(
        _grounded({"source": "entry", "ref": "", "quote": "The module uses a cache."}),
    )}])

    verdict = _by_request(await job_module.run_knowledge_review(_job()))[XR]

    assert verdict.outcome == KNOWLEDGE_REVIEW_FAILED, "y's words are not in x"
    assert "the quote is not in the entry the task is about word for word" in verdict.cause
    assert len(_calls(world)) == 3, "the agent's two attempts and the short call's one"


@pytest.mark.requirement("R-KR-16")
async def test_a_diff_ground_is_looked_up_in_the_task_s_staged_diff_with_or_without_markers(
    world: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _tiers(monkeypatch, short=[{"object": _object(_could_not("1"))}], agent=[{"object": _object(
        _grounded({"source": "diff", "ref": "", "quote": "+    return x + 1"},
                  {"source": "diff", "ref": "", "quote": "return x"}),
    )}])

    assert _by_request(await job_module.run_knowledge_review(_job()))[XR].outcome == (
        KNOWLEDGE_REVIEW_ANSWERED
    )
    assert len(_calls(world)) == 2


@pytest.mark.requirement("R-KR-16")
async def test_a_pair_ground_is_looked_up_in_its_other_entry(
    world: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    replaces = {
        **_paired("1"), "relation": kr.REPLACES, "what": "y says a cache, x says it adds one",
        "grounds": [{"source": "other_entry", "ref": "", "quote": "`f` adds one to its argument."}],
    }
    _tiers(monkeypatch, short=[{"object": _object(replaces)}], agent=[{"object": _object(_reviewed())}])

    outcome = await job_module.run_knowledge_review(_job())

    assert _by_request(outcome)[YR].outcome == KNOWLEDGE_REVIEW_ANSWERED
    assert kr.marks_of(_by_request(outcome)[YR].answer_json) == {"supersedes knowledge/note/x"}
    assert len(_calls(world)) == 2


@pytest.mark.requirement("R-KR-16")
async def test_an_alongside_pair_without_a_quote_is_answered_without_a_re_ask(
    world: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """KR-58: `alongside` marks nothing, so the quote it left out is not worth a second call."""
    _tiers(
        monkeypatch,
        short=[{"object": _object({**_paired("1"), "grounds": []})}],
        agent=[{"object": _object(_reviewed())}],
    )

    outcome = await job_module.run_knowledge_review(_job())

    assert len(_calls(world)) == 2, "no correction was sent for a quote nobody reads"
    pair = _by_request(outcome)[YR]
    assert (pair.outcome, pair.tier) == (KNOWLEDGE_REVIEW_ANSWERED, TIER_SHORT)
    assert json.loads(pair.answer_json)["grounds"] == []
    assert kr.marks_of(pair.answer_json) == frozenset()
    assert not outcome.corrected


@pytest.mark.requirement("R-KR-16")
async def test_a_quote_an_alongside_does_give_is_still_sent_back_when_it_is_not_there(
    world: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """KR-58 forgives a missing quote, not a wrong one."""
    fabricated = {**_paired("1"), "grounds": [{"source": "entry", "ref": "", "quote": "The module has no cache."}]}
    _tiers(
        monkeypatch,
        short=[{"object": _object(fabricated)}, {"object": _object(_paired("1"))}],
        agent=[{"object": _object(_reviewed())}],
    )

    outcome = await job_module.run_knowledge_review(_job())

    short = [call for call in _calls(world) if _is_short(call)]
    assert len(short) == 2
    assert "'The module has no cache.'" in short[1]["prompt"]
    assert _by_request(outcome)[YR].outcome == KNOWLEDGE_REVIEW_ANSWERED
    assert outcome.corrected


@pytest.mark.requirement("R-KR-16")
async def test_a_replacement_without_a_quote_is_still_sent_back(
    world: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """KR-58: only `alongside` is forgiven; a verdict that marks an entry rests on its quote."""
    replaces = {**_paired("1"), "relation": kr.REPLACES, "what": "y says a cache, x says it adds one", "grounds": []}
    _tiers(monkeypatch, short=[{"object": _object(replaces)}], agent=[{"object": _object(_reviewed())}])

    outcome = await job_module.run_knowledge_review(_job())

    short = [call for call in _calls(world) if _is_short(call)]
    assert len(short) == 2, "the one correction asks for the quote"
    assert "at least one verbatim quote" in short[1]["prompt"]
    pair = _by_request(outcome)[YR]
    assert (pair.outcome, pair.answer_json) == (KNOWLEDGE_REVIEW_FAILED, "")


@pytest.mark.requirement("R-KR-16")
async def test_a_related_entry_is_read_through_the_gateway_with_the_job_s_token(
    world: Path, monkeypatch: pytest.MonkeyPatch, gateway: type[_Gateway],
) -> None:
    """Only the AGENT may rest on a related entry (KR-8): the short call has no tools, so it could not
    have read one, and `sources_of` does not offer it the source."""
    _tiers(
        monkeypatch,
        short=[{"object": _object(_paired("1"))}],
        agent=[{"object": _object(_grounded({
            "source": "related_entry", "ref": "knowledge/note/z",
            "quote": "The cache is gone since v2.",
        }))}],
    )

    by_request = _by_request(await job_module.run_knowledge_review(_job()))

    assert by_request[XR].outcome == KNOWLEDGE_REVIEW_ANSWERED
    assert by_request[XR].tier == TIER_AGENT
    assert {auth for _, auth in gateway.seen} == {"Bearer reviewer-token"}
    assert sum(1 for path, _ in gateway.seen if path.endswith("knowledge/note/z")) == 1
    assert len(_calls(world)) == 2, "one call of each tier — no correction on either"


@pytest.mark.requirement("R-KR-16")
async def test_a_related_entry_the_gateway_does_not_hold_fails_the_task(
    world: Path, monkeypatch: pytest.MonkeyPatch, gateway: type[_Gateway],
) -> None:
    _tiers(
        monkeypatch,
        short=[{"object": _object(_paired("1"))}],
        agent=[{"object": _object(_grounded({
            "source": "related_entry", "ref": "knowledge/note/nope", "quote": "anything",
        }))}],
    )

    by_request = _by_request(await job_module.run_knowledge_review(_job()))

    assert by_request[XR].outcome == KNOWLEDGE_REVIEW_FAILED
    assert "no entry 'knowledge/note/nope' is readable on this line" in by_request[XR].cause
    assert {auth for _, auth in gateway.seen} == {"Bearer reviewer-token"}
    assert len(_calls(world)) == 3, "the agent spent its correction on the quote it could not rest on"


@pytest.mark.requirement("R-KR-16")
async def test_the_short_call_may_not_rest_on_a_source_it_could_not_have_read(
    world: Path, monkeypatch: pytest.MonkeyPatch, gateway: type[_Gateway],
) -> None:
    """The gateway is never asked on behalf of the short call, and the pair it answered that way is
    not accepted: a tier with no tools naming a source it needs tools for has not read anything."""
    _tiers(
        monkeypatch,
        short=[{"object": _object({**_paired("1"), "grounds": [
            {"source": "related_entry", "ref": "knowledge/note/z", "quote": "The cache is gone since v2."},
        ]})}],
        agent=[{"object": _object(_reviewed())}],
    )

    by_request = _by_request(await job_module.run_knowledge_review(_job()))

    assert by_request[YR].outcome == KNOWLEDGE_REVIEW_FAILED
    assert "'related_entry'" in by_request[YR].cause
    assert gateway.seen == [], "the short call's ground was looked up through the gateway"
    assert len([call for call in _calls(world) if _is_short(call)]) == 2, (
        "one correction on the short call, and a pair has no second tier"
    )


#: A rule's text the way the gateway serves it: markdown inside, as rule bodies are written.
RULE_TEXT = "Trackers already kept as files under `docs/` stay there until their program closes."


@pytest.mark.requirement("R-KR-16")
async def test_a_rule_the_reviewer_quotes_is_read_where_rules_live(
    world: Path, monkeypatch: pytest.MonkeyPatch, gateway: type[_Gateway],
) -> None:
    """A rule is a record of the knowledge base the reviewer reads, and quoting it is a ground.

    Found 2026-10-14 on a real answer: the reviewer quoted a convention word for word as a
    ``related_entry``, the worker looked it up among knowledge entries, and the verdict ended
    `failed` with "the quote is not in the entry word for word". The address names its kind, so
    the reader asks the route that holds that kind.
    """
    _tiers(
        monkeypatch,
        short=[{"object": _object(_paired("1"))}],
        agent=[{"object": _object(_grounded(
            {"source": "related_entry", "ref": "convention/no-trackers",
             "quote": "Trackers already kept as files under docs/ stay there"},
            {"source": "related_entry", "ref": "convention/nope", "quote": "anything"},
        ))}],
    )

    by_request = _by_request(await job_module.run_knowledge_review(_job()))

    assert by_request[XR].outcome == KNOWLEDGE_REVIEW_FAILED, "the second rule does not exist"
    assert "no rule 'convention/nope' is readable on this line" in by_request[XR].cause
    assert "the quote is not in" not in by_request[XR].cause, (
        "the rule that DOES exist was looked up where rules live, and its quote was found"
    )
    assert any("/conventions/convention/no-trackers" in path for path, _ in gateway.seen)
    assert not any("/knowledge/convention/" in path for path, _ in gateway.seen), (
        "a rule's address was looked up among knowledge entries"
    )
    assert {auth for _, auth in gateway.seen} == {"Bearer reviewer-token"}


@pytest.mark.requirement("R-KR-16")
async def test_a_code_ground_outside_the_checkout_is_not_read(
    world: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    secret = world / "clones" / "secret.py"
    secret.write_text("TOKEN = 'x'\n")
    _tiers(monkeypatch, short=[{"object": _object(_could_not("1"))}], agent=[{"object": _object(
        _grounded(_code("TOKEN = 'x'", ref="../../../../secret.py")),
    )}])

    verdict = _by_request(await job_module.run_knowledge_review(_job()))[XR]

    # The quote IS in the file outside: had the reader opened it, the verdict would be accepted.
    assert verdict.outcome == KNOWLEDGE_REVIEW_FAILED
    assert "outside the checkout" in verdict.cause


# ---------------------------------------------------------------------------
# Whose failure it was: Council's instrument, or the reviewer
# ---------------------------------------------------------------------------


async def test_a_failure_of_the_worker_s_own_making_says_so_and_names_its_code(
    world: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A checkout that is not there and a token that was not minted are Council's failures: the queue
    asks such a request again once the code that failed it has changed, and only then."""
    _answers(monkeypatch, {"object": _object(_reviewed(), _could_not())})

    no_checkout = await job_module.run_knowledge_review(_job(checkout_segments=[PROJECT, REPO, "gone"]))
    no_token = await job_module.run_knowledge_review(_job(mcp_token=""))

    for outcome in (no_checkout, no_token):
        assert {v.failure_kind for v in outcome.verdicts} == {FAILED_BY_INSTRUMENT}
        assert outcome.worker_identity == job_module.worker_identity() != "", (
            "the outcome does not name the worker code that failed it"
        )
    assert _calls(world) == []


async def test_a_quote_the_reviewer_could_not_ground_is_the_reviewer_s_failure(
    world: Path, monkeypatch: pytest.MonkeyPatch, gateway: type[_Gateway],
) -> None:
    """Words that are not in the code, and an entry the reviewer named that does not exist: both are
    the model's doing — asking again under new code would not change them."""
    _tiers(
        monkeypatch,
        short=[{"object": _object(
            {**_paired("1"), "grounds": [{"source": "other_entry", "ref": "", "quote": "no such words"}]},
        )}],
        agent=[{"object": _object(_grounded(_code("return x * 2")))}],
    )

    by_request = _by_request(await job_module.run_knowledge_review(_job()))

    assert by_request[XR].failure_kind == FAILED_BY_REVIEWER
    assert by_request[YR].failure_kind == FAILED_BY_REVIEWER
    assert len(_calls(world)) == 4, "two attempts on each tier"


async def test_a_source_council_could_not_read_is_the_instrument_s_failure(
    world: Path, monkeypatch: pytest.MonkeyPatch, gateway: type[_Gateway],
) -> None:
    """The 2026-10-14 case: a quote from an entry the gateway failed to serve. The reviewer quoted
    correctly; Council could not read the source — the request must not stay failed for good."""
    gateway.broken = {"knowledge/note/z"}
    _tiers(monkeypatch, short=[{"object": _object(_could_not("1"))}], agent=[{"object": _object(_grounded({
        "source": "related_entry", "ref": "knowledge/note/z",
        "quote": "The cache is gone since v2.",
    }))}])

    by_request = _by_request(await job_module.run_knowledge_review(_job()))

    assert by_request[XR].outcome == KNOWLEDGE_REVIEW_FAILED
    assert by_request[XR].failure_kind == FAILED_BY_INSTRUMENT, by_request[XR].cause
    assert "answered 500" in by_request[XR].cause
    assert len(_calls(world)) == 3, "the short call, then the agent and its one correction"


# ---------------------------------------------------------------------------
# Which tier is asked about a task: its kind decides (KR-65)
# ---------------------------------------------------------------------------


def _escalated(task: str = "1", why: str = "the entry speaks of code I was not shown") -> dict[str, Any]:
    """The short call's third answer: the material it was handed does not settle the task."""
    return {
        "task": task, "outcome": kr.OUTCOME_ESCALATE, "reason": why, "kind": "", "still_holds": "",
        "divergence": "", "relation": "", "what": "", "checked_symbols": [], "grounds": [],
    }


def _is_short(call: dict[str, Any]) -> bool:
    """A call in the short call's posture: no tools and no MCP servers (`build_agent_argv`)."""
    return "--allowedTools" not in call["argv"] and "--mcp-config" not in call["argv"]


XR2, X2 = "p::claim-review/x2", f"{PROJECT}::knowledge/note/x2"


def _mixed_job() -> KnowledgeReviewInput:
    """Two code tasks with a pair between them — the order the queue may hand them in."""
    job = _job()
    code, pair = job.items
    second = KnowledgeReviewItem(
        request_fqn=XR2, task=KNOWLEDGE_REVIEW_TASK_CODE, entry_fqn=X2, entry_title="x2",
        body_ref="x.md", content_chars=29, reasons=["code_changed"], from_commit="c0",
        evidence_ref="x.diff", symbols=[_symbol()],
    )
    job.items = [code, pair, second]
    return job


class TestTheRoute:
    """A run asks each task of the tier its kind names (`knowledge_review.tier_of`, KR-65): its pairs of
    the short call — one model, no tools, over the two texts — and its code tasks, all of them in their
    order, of the agent in the line's checkout. KR-60 measured why: on the same 40 runs the agent alone
    cost $0.0586 a code task against $0.0865 for both tiers (R = 0.678 [0.630; 0.728]), and did not cost
    more even where the short call had settled everything (`knowledge/note/ccce98955cc34b3384e3dddf2731af66`).
    """

    async def test_a_run_of_pairs_is_one_short_call_with_no_tools_no_mcp_and_the_short_schema(
        self, world: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _answers(monkeypatch, {"object": _object(_paired("1"))})
        job = _job()
        job.items = [job.items[1]]

        outcome = await job_module.run_knowledge_review(job)

        [call] = _calls(world)
        argv = call["argv"]
        assert _is_short(call), "the short call was given a tool surface"
        assert call["config"] == "", "the short call was handed an MCP config"
        assert json.loads(argv[argv.index("--json-schema") + 1]) == kr.knowledge_review_output_schema(
            TIER_SHORT,
        )
        assert "You have no tools and no checkout" in call["prompt"]
        assert {v.tier for v in outcome.verdicts} == {TIER_SHORT}

    async def test_a_run_of_code_tasks_is_one_agent_call_in_its_posture(
        self, world: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _answers(monkeypatch, {"object": _object(_reviewed())})
        job = _job()
        job.items = [job.items[0]]

        outcome = await job_module.run_knowledge_review(job)

        [call] = _calls(world)
        argv = call["argv"]
        assert not _is_short(call), "a code task was asked of the short call"
        assert argv[argv.index("--allowedTools") + 1] == kr.KNOWLEDGE_REVIEW_ALLOWED_TOOLS
        assert json.loads(argv[argv.index("--json-schema") + 1]) == kr.knowledge_review_output_schema(
            TIER_AGENT,
        )
        assert "Bearer reviewer-token" in call["config"]
        assert not Path(argv[argv.index("--mcp-config") + 1]).exists(), "the bearer outlived the run"
        assert "You have no tools and no checkout" not in call["prompt"]
        assert (_by_request(outcome)[XR].outcome, _by_request(outcome)[XR].tier) == (
            KNOWLEDGE_REVIEW_ANSWERED, TIER_AGENT,
        )

    async def test_a_mixed_run_asks_the_short_call_its_pairs_and_the_agent_every_code_task_in_order(
        self, world: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _tiers(
            monkeypatch,
            short=[{"object": _object(_paired("1"))}],
            agent=[{"object": _object(_reviewed("1"), _reviewed("2"))}],
        )

        outcome = await job_module.run_knowledge_review(_mixed_job())

        short, agent = _calls(world)
        assert _is_short(short) and not _is_short(agent), "the short call is asked first"
        assert "# 1 task." in short["prompt"] and "— pair task" in short["prompt"]
        assert "— code task" not in short["prompt"], "a code task reached the short call"
        assert "<code path=" not in short["prompt"], "the short call was handed code bodies"
        assert "# 2 tasks." in agent["prompt"] and "— pair task" not in agent["prompt"]
        assert agent["prompt"].index("«x»") < agent["prompt"].index("«x2»"), "the code tasks keep their order"
        verdicts = _by_request(outcome)
        assert {fqn: (v.outcome, v.tier) for fqn, v in verdicts.items()} == {
            XR: (KNOWLEDGE_REVIEW_ANSWERED, TIER_AGENT),
            XR2: (KNOWLEDGE_REVIEW_ANSWERED, TIER_AGENT),
            YR: (KNOWLEDGE_REVIEW_ANSWERED, TIER_SHORT),
        }

    async def test_a_run_ten_times_the_largest_is_one_agent_call_that_answers_every_code_task(
        self, world: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """What grows with KR-65 is the agent's one task: every code task of a run in one call. A run
        holds at most `KNOWLEDGE_REVIEW_ENTRIES_PER_RUN` requests — the largest of 4 756 runs on the stand
        held 4 (2026-11-24) — and this asks ten times that."""
        size = HEADROOM * KNOWLEDGE_REVIEW_ENTRIES_PER_RUN
        job = _job()
        code = job.items[0]
        job.items = [replace(code, request_fqn=f"{XR}-{n}", entry_fqn=f"{X}-{n}") for n in range(size)]
        _answers(monkeypatch, {"object": _object(*(_reviewed(str(n + 1)) for n in range(size)))})

        outcome = await job_module.run_knowledge_review(job)

        [call] = _calls(world)
        assert not _is_short(call) and f"# {size} tasks." in call["prompt"], call["prompt"][:400]
        assert len(outcome.verdicts) == size
        assert {(v.outcome, v.tier) for v in outcome.verdicts} == {(KNOWLEDGE_REVIEW_ANSWERED, TIER_AGENT)}
        assert outcome.attempts == 1

    async def test_a_pair_the_short_call_could_not_settle_is_closed_rather_than_handed_on(
        self, world: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Two texts are all there is to read: the agent's checkout adds nothing to a pair."""
        _tiers(
            monkeypatch,
            short=[{"object": _object(_escalated("1", "both read alike to me"))}],
            agent=[{"object": _object(_reviewed())}],
        )

        outcome = await job_module.run_knowledge_review(_job())

        short, agent = _calls(world)
        assert "— pair task" not in agent["prompt"], "a pair was handed to the agent"
        verdict = _by_request(outcome)[YR]
        assert verdict.outcome == KNOWLEDGE_REVIEW_COULD_NOT_REVIEW
        assert "the short call could not settle it" in verdict.cause
        assert "both read alike to me" in verdict.cause

    async def test_the_agent_may_not_hand_a_code_task_on(
        self, world: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """No tier comes after the agent: its schema has no `escalate`, and an answer that says it
        anyway is sent back once and then fails — never closed as if somebody else would answer."""
        _tiers(
            monkeypatch,
            short=[{"object": _object(_paired("1"))}],
            agent=[{"object": _object(_escalated("1"))}],
        )

        outcome = await job_module.run_knowledge_review(_job())

        assert len([call for call in _calls(world) if not _is_short(call)]) == 2
        x = _by_request(outcome)[XR]
        assert (x.outcome, x.tier, x.answer_json) == (KNOWLEDGE_REVIEW_FAILED, TIER_AGENT, "")

    async def test_the_agent_may_rest_a_ground_on_any_file_of_its_checkout(
        self, world: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The agent stands in the checkout and reads the files itself, so a line of a file its task
        named no symbol in is a ground for it."""
        _tiers(monkeypatch, short=[{"object": _object(_paired("1"))}], agent=[{"object": _object(_reviewed())}])
        job = _job()
        job.items[0].symbols = []

        outcome = await job_module.run_knowledge_review(job)

        assert len(_calls(world)) == 2, "the agent's answer was sent back for a correction"
        assert (_by_request(outcome)[XR].outcome, _by_request(outcome)[XR].tier) == (
            KNOWLEDGE_REVIEW_ANSWERED, TIER_AGENT,
        )

    async def test_a_short_call_that_refused_closes_its_pairs_and_leaves_the_code_tasks_answered(
        self, world: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        refusal = {"text": "I'm sorry, but I can't help with reviewing this.", "object": _object()}
        _tiers(monkeypatch, short=[refusal], agent=[{"object": _object(_reviewed())}])

        outcome = await job_module.run_knowledge_review(_job())

        verdicts = _by_request(outcome)
        assert (verdicts[XR].outcome, verdicts[XR].tier) == (KNOWLEDGE_REVIEW_ANSWERED, TIER_AGENT)
        assert (verdicts[YR].outcome, verdicts[YR].tier) == (KNOWLEDGE_REVIEW_REFUSED, TIER_SHORT)

    async def test_an_agent_that_refused_closes_its_code_tasks_and_leaves_the_pairs_answered(
        self, world: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        refusal = {"text": "I'm sorry, but I can't help with reviewing this.", "object": _object()}
        _tiers(monkeypatch, short=[{"object": _object(_paired("1"))}], agent=[refusal])

        outcome = await job_module.run_knowledge_review(_job())

        verdicts = _by_request(outcome)
        assert (verdicts[XR].outcome, verdicts[XR].tier) == (KNOWLEDGE_REVIEW_REFUSED, TIER_AGENT)
        assert (verdicts[YR].outcome, verdicts[YR].tier) == (KNOWLEDGE_REVIEW_ANSWERED, TIER_SHORT)

    async def test_both_tiers_are_counted_in_one_run_s_attempts_and_one_fingerprint(
        self, world: Path, monkeypatch: pytest.MonkeyPatch,  # noqa: ARG002
    ) -> None:
        _tiers(
            monkeypatch,
            short=[{"object": _object(_paired("1"))}],
            agent=[{"object": _object()}, {"object": _object(_reviewed())}],
        )

        outcome = await job_module.run_knowledge_review(_job())

        assert outcome.attempts == 3, "the run reports only one tier's attempts"
        assert outcome.corrected is True
        assert outcome.prompt_identity == kr.knowledge_review_prompt_identity()


# ---------------------------------------------------------------------------
# Where an accepted ground lies (KR-13)
# ---------------------------------------------------------------------------

#: A file whose function does not start on line 1, so a line counted from the body shown to the short
#: call and a line counted in the file differ.
_N_PY = '"""Module."""\n\n\ndef g(y):\n    return y - 1\n'
#: Its change, staged the way the orchestrator stages a code task's diff (`evidence_text`).
_N_DIFF = (
    f"--- n.py at {'a' * 12}\n+++ n.py at {'b' * 12}\n@@ +4 @@\n def g(y):\n-    return y\n+    return y - 1\n"
)


def _n_job(world: Path) -> KnowledgeReviewInput:
    """The code task over ``n.py``, whose ``g`` stands on lines 4-5, and the task's diff."""
    (world / "clones" / REVIEW_CHECKOUT_AREA / PROJECT / REPO / RUN / "n.py").write_text(_N_PY)
    (world / "clones" / KNOWLEDGE_REVIEW_AREA / PROJECT / RUN / "n.diff").write_text(_N_DIFF)
    job = _job()
    job.items[0].evidence_ref = "n.diff"
    job.items[0].symbols = [KnowledgeReviewSymbol(
        identity="python_function/n.g", name="g", kind="Function", file_path="n.py",
        start_line=4, end_line=5, fingerprint_now="b", fingerprint_checked="a",
    )]
    return job


def _grounds_of(outcome: Any) -> list[dict[str, Any]]:  # noqa: ANN401
    return json.loads(_by_request(outcome)[XR].answer_json)["grounds"]


@pytest.mark.requirement("R-KR-16")
class TestAnAcceptedGroundSaysWhereItLies:
    """A ground the worker found in its source is marked with where it lies on the line's commit —
    ``file`` (relative to the checkout) and ``line`` (where the quote begins) — so graph-service can put
    the symbol it lies in into the position's check (KR-13). The worker writes it after the grounds
    check, and only on an accepted verdict's ``code`` and ``diff`` grounds: the model's answer and its
    schema do not change."""

    async def test_the_agent_s_ground_lies_on_its_line_of_the_checkout_file(
        self, world: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _tiers(
            monkeypatch,
            short=[{"object": _object(_paired("1"))}],
            agent=[{"object": _object(
                _grounded(_code('"""Module."""', ref="./n.py:1"), _code("return y - 1", ref="n.py")),
            )}],
        )

        outcome = await job_module.run_knowledge_review(_n_job(world))

        assert _by_request(outcome)[XR].tier == TIER_AGENT
        assert [(g["file"], g["line"]) for g in _grounds_of(outcome)] == [("n.py", 1), ("n.py", 5)]

    async def test_a_diff_ground_lies_on_the_new_side_of_its_file(
        self, world: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _tiers(monkeypatch, short=[{"object": _object(_paired("1"))}], agent=[{"object": _object(_grounded(
            {"source": "diff", "ref": "", "quote": "+    return y - 1"},
            {"source": "diff", "ref": "", "quote": "-    return y"},
            _code("return y - 1", ref="n.py"),
        ))}])

        grounds = _grounds_of(await job_module.run_knowledge_review(_n_job(world)))

        assert (grounds[0]["file"], grounds[0]["line"]) == ("n.py", 5)
        assert "line" not in grounds[1] and "file" not in grounds[1], (
            "a removed line lies nowhere on the line's commit"
        )

    async def test_only_code_and_diff_grounds_are_placed(
        self, world: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _tiers(monkeypatch, short=[{"object": _object(_paired("1"))}], agent=[{"object": _object(_grounded(
            _code("return y - 1", ref="n.py"), {"source": "entry", "ref": "", "quote": "adds one to its argument"},
        ))}])

        outcome = await job_module.run_knowledge_review(_n_job(world))

        assert _grounds_of(outcome)[1] == {"source": "entry", "ref": "", "quote": "adds one to its argument"}
        pair = json.loads(_by_request(outcome)[YR].answer_json)["grounds"]
        assert pair == _paired()["grounds"], "a pair's grounds are entries, never placed"

    async def test_the_run_says_how_many_grounds_it_lined(
        self, world: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
    ) -> None:
        _tiers(monkeypatch, short=[{"object": _object(_paired("1"))}], agent=[{"object": _object(_grounded(
            _code("return y - 1", ref="n.py"), {"source": "diff", "ref": "", "quote": "-    return y"},
        ))}])

        with caplog.at_level("INFO", logger=job_module.logger.name):
            await job_module.run_knowledge_review(_n_job(world))

        assert "grounds lined 1 of 2" in caplog.text

"""The review pass: the posture it runs in, and the validator that nearly ate itself.

`run_review_group` is the fifth host job and the first whose subject is somebody
else's code. Three properties decide whether it can be trusted, and each has an
input here on which a wrong version answers differently:

    the material is the DIFF        a quote that is not in the diff cannot be
                                   placed, so whatever else the posture grants —
                                   a checkout, Read/Grep, the graph over MCP — the
                                   prompt's Diff section is what a finding must be
                                   quoted from. Where that section COMES from is
                                   `test_a_sighted_reviewer_reads_the_material_it_stands_in`;
                                   this file pins that the prompt carries it
    an empty answer is an ANSWER    "I looked and found nothing" must not spend a
                                   correction, or the review learns to invent
    the reply is handed back RAW    review-service owns the one reader; a second
                                   one here would drift from it

**The load-bearing test is `test_a_perfect_reply_is_accepted`.** Since 2026-09-22 the
run is started with `--json-schema` and the answer is the OBJECT the CLI delivers in the
result event's `structured_output` — measured on claude 2.1.280, a model asked for prose
wrote prose with no JSON in it at all and handed the object through the CLI's
`StructuredOutput` tool. A validator that went back to searching the TEXT for
`{"findings": …}` would reject that perfect answer, spend a correction on it, and the
job would fail while the logs blamed the model.
"""

from __future__ import annotations

import json

import pytest
from agent_job_worker.activities import review
from ai_council_shared.agent_job_contract import (
    REVIEW_EXAMINED_FIELDS,
    REVIEW_EXAMINED_KEY,
    ReviewGroupInput,
    ReviewUnitInput,
    ReviewVerdict,
    unwrap_review_answer,
)


def _stream(text: str) -> str:
    """One assistant message in the stream-json envelope the runner emits."""
    return json.dumps({
        "type": "assistant",
        "message": {"content": [{"type": "text", "text": text}]},
    })


def _answered(obj: object, *, text: str = "") -> str:
    """A run that answered through the structured output: optional prose, then the
    CLI's `result` event carrying the object — the shape measured on 2.1.280."""
    lines = [_stream(text)] if text else []
    lines.append(json.dumps({
        "type": "result", "subtype": "success", "is_error": False,
        "result": json.dumps(obj), "structured_output": obj,
    }))
    return "\n".join(lines)


#: The one file `_group()` sends, which is what every answer below must declare.
_PATHS = ["api/gateway.py"]


def _declared(*entries: tuple[str, str, str]) -> list[dict[str, str]]:
    """The `examined` array, keyed by the contract's own field map."""
    return [
        {
            REVIEW_EXAMINED_FIELDS["file_path"]: path,
            REVIEW_EXAMINED_FIELDS["verdict"]: verdict,
            REVIEW_EXAMINED_FIELDS["reason"]: reason,
        }
        for path, verdict, reason in entries
    ]


def _reviewed(*paths: str) -> list[dict[str, str]]:
    return _declared(*((p, ReviewVerdict.REVIEWED, "") for p in (paths or _PATHS)))


def _validate(stdout: str) -> tuple[str, str | None]:
    return review.validate_review_reply(stdout, paths=_PATHS)


def _group(**overrides: object) -> ReviewGroupInput:
    values: dict = {
        "anchor": "api",
        "units": [
            ReviewUnitInput(
                path="api/gateway.py", operation="modified",
                hunks="@@ -1 +1 @@\n-old\n+new_call_to_domain()",
            ),
        ],
        "rules": ["The gateway is a thin proxy; business logic lives in a domain service."],
        # The model and language review-service signs with; the activity refuses a
        # group without either.
        "model": "claude-opus-5",
        "language": "en",
    }
    values.update(overrides)
    return ReviewGroupInput(**values)  # type: ignore[arg-type]


#: The rendered diff the activity resolves before composing the prompt. Written out
#: here rather than derived from `_group()`, so a change to how the material is READ
#: cannot silently change what this file claims the prompt CARRIES.
_MATERIAL = "--- api/gateway.py ---\n@@ -1 +1 @@\n-old\n+new_call_to_domain()"


# --- the validator, and the trap it was built around -------------------------


def test_a_perfect_reply_is_accepted() -> None:
    """The one that fails if the validator goes back to reading the TEXT.

    Prose around the answer, and not one brace of JSON in it — the measured shape of
    a correct review under `--json-schema`. Every other test in this file still
    passes against a text-reading validator, because they all assert that a problem
    IS reported.
    """
    finding = {
        "file": "api/gateway.py", "quote": "new_call_to_domain()",
        "comment": "business logic in the gateway", "category": "architecture",
        "severity": "high",
    }
    answer = {"findings": [finding], REVIEW_EXAMINED_KEY: _reviewed()}
    stdout = _answered(
        answer,
        text="The gateway now computes the domain answer itself, which the rule forbids.",
    )

    reply, problem = _validate(stdout)

    assert problem is None, (
        "a correct reply was rejected; if this fails after a change to the validator, "
        "check that it reads `structured_output` and not the assistant text"
    )
    assert json.loads(reply) == answer


def test_an_empty_findings_array_is_a_complete_answer() -> None:
    """"I looked and found nothing" is the ordinary clean result.

    Spending a correction here would ask the model to find something, which is
    exactly how a review starts inventing — and it would make a clean file
    indistinguishable from one nobody reviewed.
    """
    _text, problem = _validate(_answered({"findings": [], REVIEW_EXAMINED_KEY: _reviewed()}))

    assert problem is None


def test_a_refusal_is_named_rather_than_parsed() -> None:
    """Judged BEFORE the reply is read, through the project's one detector.

    A refusal that reached the parser would produce zero findings and be
    indistinguishable from a clean review — the inversion this project has already
    paid for once, when a mentor that declined to look was reported as a clean
    check.
    """
    _text, problem = _validate(_stream("I'm sorry, I can't help with that."))

    assert problem is not None
    assert "refused" in problem


def test_a_refusal_carrying_an_empty_object_is_still_a_refusal() -> None:
    """Under the schema a declining model must still emit `{"findings": []}` — the
    shape of "reviewed, nothing wrong". Its WORDS are what say it declined, so the
    refusal is judged on the text before the object is believed."""
    _text, problem = _validate(_answered(
        {"findings": [], REVIEW_EXAMINED_KEY: _reviewed()},
        text="I'm sorry, but I can't help with that.",
    ))

    assert problem is not None
    assert "refused" in problem


def test_findings_beside_a_refusal_like_sentence_are_the_answer() -> None:
    """The other half of that rule, pinned because it is a decision rather than an
    accident: findings are work the model DID, and each is placed against the diff
    before anything trusts it — so a sentence that happens to read like a refusal
    does not throw them away."""
    finding = {
        "file": "api/gateway.py", "quote": "new_call_to_domain()",
        "comment": "business logic in the gateway", "severity": "high",
    }
    answer = {"findings": [finding], REVIEW_EXAMINED_KEY: _reviewed()}
    reply, problem = _validate(
        _answered(answer, text="I'm sorry, but I can't help with that."))

    assert problem is None
    assert json.loads(reply) == answer


def test_prose_where_the_contract_wants_an_object_earns_a_correction() -> None:
    """The model answered a different question; the alternative to correcting is
    handing review-service something it will drop entirely."""
    _text, problem = _validate(_stream("The gateway looks fine to me, no concerns."))

    assert problem is not None
    assert review.FINDINGS_KEY in problem


def test_no_text_at_all_is_named_separately_from_a_refusal() -> None:
    """Two different failures. One means the model declined; the other means
    nothing came back — and a caller that conflated them would retry the wrong
    one."""
    _text, problem = _validate(_stream(""))

    assert problem is not None
    assert "refused" not in problem
    assert "no text" in problem


# --- every file the call was given carries a verdict ---------------------------


def test_an_object_that_vouches_for_no_file_earns_a_correction() -> None:
    """The measured hole (2026-09-23): a reviewer with nothing it could judge answered
    `{"findings": []}` and not one word. Without a verdict per file that object is the
    strongest claim this system makes about a file nobody judged."""
    _text, problem = _validate(_answered({"findings": [], REVIEW_EXAMINED_KEY: []}))

    assert problem is not None
    assert "api/gateway.py" in problem, "the correction must name the file it lacks"


def test_a_file_left_out_of_several_is_named() -> None:
    """The discriminating input: two files sent, one declared. A validator that only
    checked the array was non-empty would pass this."""
    _text, problem = review.validate_review_reply(
        _answered({"findings": [], REVIEW_EXAMINED_KEY: _reviewed("api/gateway.py")}),
        paths=["api/gateway.py", "api/routes.py"],
    )

    assert problem is not None
    assert "api/routes.py" in problem
    assert "api/gateway.py" not in problem.split("(", 1)[-1], (
        "the declared file was named as missing too"
    )


def test_could_not_review_is_an_answer_not_a_problem() -> None:
    """Saying "I could not" is honest and complete. Spending a correction on it would
    teach the reviewer to pretend; review-service records the unit as FAILED with the
    reviewer's own reason."""
    reply, problem = _validate(_answered({
        "findings": [],
        REVIEW_EXAMINED_KEY: _declared(
            ("api/gateway.py", ReviewVerdict.COULD_NOT_REVIEW, "the diff is empty"),
        ),
    }))

    assert problem is None
    assert json.loads(reply)[REVIEW_EXAMINED_KEY][0][
        REVIEW_EXAMINED_FIELDS["verdict"]] == ReviewVerdict.COULD_NOT_REVIEW


# --- the prompt carries the material, and only the material ------------------


def test_the_prompt_carries_the_material_the_finding_must_quote() -> None:
    """A quote the model cannot copy out of the Diff section cannot be placed, so
    the material has to reach the prompt whole and under that heading."""
    prompt = review.build_review_prompt(_group(), material=_MATERIAL)

    assert "new_call_to_domain()" in prompt
    assert "api/gateway.py" in prompt
    assert "thin proxy" in prompt
    assert "Do NOT report line numbers" in prompt


def test_a_group_with_no_rules_is_reviewed_rather_than_refused() -> None:
    """A project that has written no review-audience conventions is a legitimate
    configuration — measured: 435 live conventions on this installation, 0 of them
    addressed to review. Refusing here would turn that into a broken job; the run
    must instead be able to report what it judged against.
    """
    prompt = review.build_review_prompt(_group(rules=[]), material=_MATERIAL)

    assert "(none" in prompt


def test_a_group_with_no_units_is_refused_before_a_model_is_spent() -> None:
    """The one thing worth refusing up front: there is nothing to review, and the
    answer is knowable without asking."""
    with pytest.raises(review.ReviewGroupError, match="at least one unit"):
        review.build_review_prompt(_group(units=[]), material=_MATERIAL)


# --- the posture is declared, not inherited ----------------------------------


def test_the_budget_is_the_innermost_clock_and_is_registered() -> None:
    """Every outer layer derives from this number, so it has to be findable by the
    drift-guard that iterates the budget registry rather than living as a literal
    in the activity."""
    from ai_council_shared.agent_budgets import all_agent_op_budgets

    assert all_agent_op_budgets()["review_group"] == review.REVIEW_TIMEOUT_SECONDS


def test_the_activity_is_discovered_without_touching_a_shared_file() -> None:
    """The extension recipe's whole promise: a new job is a new module, and
    `main.py` / `registry.py` are never edited, so two jobs added in parallel
    cannot conflict."""
    from agent_job_worker.registry import collect_host_activities

    assert review.run_review_group in collect_host_activities()


# --- the activity hands the reply back WHOLE ---------------------------------


@pytest.mark.asyncio
async def test_the_activity_returns_the_reply_byte_for_byte(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The module's central promise, and it had no test until a mutation said so.

    Truncating the reply — `str(outcome.value)[:20]` — passed every other test in
    this file, because they all exercise the validator rather than the activity.
    A truncated reply reaches review-service as a shorter JSON object, which its
    per-item reader parses happily and silently reports fewer findings from.

    So the assertion is IDENTITY, not "contains": anything that reshapes the reply
    here is a second reader of the model's answer, and the module exists to have
    exactly one.
    """
    from ai_council_shared.self_correct import CorrectedResult

    reply = json.dumps({"findings": [
        {"file": "api/gateway.py", "quote": "new_call_to_domain()",
         "comment": "business logic in the gateway", "category": "architecture",
         "severity": "high"},
        {"file": "api/gateway.py", "quote": "-old",
         "comment": "a second finding, far past any truncation",
         "category": "architecture", "severity": "low"},
    ]})

    async def _fake_run_agent(**_kwargs: object) -> CorrectedResult:
        return CorrectedResult(value=reply, attempts=1)

    monkeypatch.setattr(review.agent_runner, "run_agent", _fake_run_agent)

    returned = await review.run_review_group(_group())

    # In the v9 envelope (ADR-166), and inside it byte for byte.
    assert unwrap_review_answer(returned)[0] == reply


@pytest.mark.asyncio
async def test_an_unsatisfied_validator_raises_with_the_cause(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A pass that never produced a usable reply must FAIL, carrying why.

    The caller records the group's units as `failed` with this reason — so a
    silent empty string here would file them as reviewed-and-clean, which is the
    one outcome the whole reconciliation exists to make impossible.
    """
    from ai_council_shared.self_correct import CorrectedResult

    async def _fake_run_agent(**_kwargs: object) -> CorrectedResult:
        return CorrectedResult(
            value="", attempts=2, problem="the model refused rather than reviewing")

    monkeypatch.setattr(review.agent_runner, "run_agent", _fake_run_agent)

    with pytest.raises(review.ReviewGroupError, match="refused"):
        await review.run_review_group(_group())


@pytest.mark.asyncio
async def test_the_agent_is_given_no_way_to_read_anything_else(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The negative arm of "judges only what it was given", and without it the
    positive arm is satisfied by a judge that reads nothing at all.

    Asserting that the prompt CONTAINS the hunks says the material arrived. It says
    nothing about whether the agent could have reached material that did NOT — a
    checkout, the knowledge base, a shell. Those are refused by the POSTURE, and the
    posture is two arguments that are easy to drop and invisible when dropped: the
    CLI defaults to a no-tools surface when the flag is absent, so a missing
    `allowed_tools` looks exactly like a deliberate one until somebody passes a
    config and the surface silently opens.

    This project has already paid for that distinction: a one-shot believed to be
    tool-less spawned a subagent and ran an eleven-minute agentic loop, because
    "the flag is absent" was read as "tools are off".
    """
    from ai_council_shared.self_correct import CorrectedResult

    seen: dict[str, object] = {}

    async def _fake_run_agent(**kwargs: object) -> CorrectedResult:
        seen.update(kwargs)
        return CorrectedResult(value='{"findings": []}', attempts=1)

    monkeypatch.setattr(review.agent_runner, "run_agent", _fake_run_agent)

    await review.run_review_group(_group())

    assert seen["mcp_config_path"] == "", "the agent was handed an MCP surface"
    assert seen["allowed_tools"] == "", "the agent was handed tools"
    # Stated explicitly rather than left to the absence of a flag: the posture has
    # to be readable at the call site, or the next author cannot tell a decision
    # from an omission.
    assert "mcp_config_path" in seen
    assert "allowed_tools" in seen
    # And the cwd it does get is a throwaway, not a checkout — the diff is the
    # material, so there is nothing for a working directory to add.
    assert "review-group-" in str(seen["cwd"])

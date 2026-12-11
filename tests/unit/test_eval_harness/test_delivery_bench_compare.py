"""B minus A on the delivery bench's rows — the figures `knowledge/note/f16a91d8b9af454e9733bb8aa0f265ce` prints.

The comparison is code in the repository, not a script beside a session, so a reader can recompute
every number of the scorecard from the rows. What holds, each on rows whose answer is known:

* a difference is B minus A of per-run means, with a percentile-bootstrap interval that resamples runs
  within each arm, reproducible by seed;
* the client's token counts are compared kind by kind; no price is fitted or printed (owner decision
  2026-10-28: only the numbers the API reports);
* rows made through another hooks version are left out and named, unless the versions are declared
  equivalent; a run the hooks changed under (`a->b`) counts only when both are declared;
* a run whose check could not call the function wrote no code; it is counted apart, and can be left
  out, because a run that stops early is also a cheap run.
"""

from __future__ import annotations

import dataclasses

import pytest
from ai_council_eval.delivery_bench import compare, records


def _run(run_id: str, arm: str, *, out: int = 1000, cache_write: int = 20_000,
         cache_read: int = 100_000, fact: bool = True, hooks: str = "h1", task: str = "refund",
         reissue: int = 0, no_code: bool = False) -> records.AgentRun:
    checks: dict[str, object] = (
        {"error": "ImportError: cannot import name"} if no_code else {"fact_used": fact, "rule_followed": fact})
    return records.AgentRun(
        run_id=run_id, plan="p", task=task, arm=arm, repeat=1, executor="m", client="9", fixture="f",
        started_at="2026-09-28T19:00:00+00:00", duration_s=40.0, exit_code=0, timed_out=False, session_id="s",
        checks=checks, hooks=hooks,
        audit={"reissue_input_tokens": reissue, "first_writes": 1, "rules_before": 1,
               "fates": ["complete"],
               "stream_usage": {"input_tokens": 10, "cache_creation_input_tokens": cache_write,
                                "cache_read_input_tokens": cache_read, "output_tokens": out}},
    )


def _arms(n: int = 20) -> list[records.AgentRun]:
    runs = []
    for i in range(n):
        runs.append(_run(f"p-refund-A-{i:02d}", "A", out=1000 + (i % 5) * 10, cache_read=100_000 + i * 997,
                            cache_write=20_000 + (i % 3) * 100, reissue=35_000))
        runs.append(_run(f"p-refund-B-{i:02d}", "B", out=1300 + (i % 7) * 10, cache_read=95_000 + i * 1013,
                            cache_write=21_000 + (i % 4) * 100))
    return runs


def test_a_difference_is_b_minus_a_with_a_reproducible_interval() -> None:
    result = compare.compare(_arms(), plan="p")
    out = result["tasks"]["all"]["usage.output_tokens"]
    assert out["b_minus_a"] == pytest.approx(out["b_mean"] - out["a_mean"])
    assert 0 < out["low"] < out["b_minus_a"] < out["high"], out
    again = compare.compare(_arms(), plan="p")
    assert again["tasks"]["all"]["usage.output_tokens"] == out, "not reproducible by seed"
    reissue = result["tasks"]["all"]["reissue_input_tokens"]
    assert (reissue["a_mean"], reissue["b_mean"], reissue["low"], reissue["high"]) == (35_000, 0, -35_000, -35_000)


def test_a_row_written_with_the_whole_session_spend_reads_as_one_written_with_usage() -> None:
    """Rows since 2026-10-28 carry `stream_spend` (the client's `modelUsage`, every agent); older ones
    `stream_usage` (the main agent's `usage`). A run of this bench cannot start a subagent, so on its rows
    the two are the same count — and both must reach the comparison."""
    old = _arms()
    new = []
    for run in old:
        audit = {k: v for k, v in run.audit.items() if k != "stream_usage"}
        audit["stream_spend"] = {"by_model": {"m": run.audit["stream_usage"]}, "total": run.audit["stream_usage"]}
        new.append(dataclasses.replace(run, audit=audit))
    result = compare.compare(new, plan="p")
    assert result == compare.compare(old, plan="p") and "usage.cache_read_input_tokens" in result["tasks"]["all"]


def test_another_hooks_version_is_left_out_unless_declared_equivalent() -> None:
    runs = [*_arms(5), _run("p-refund-A-99", "A", hooks="h2"), _run("p-refund-B-99", "B", hooks="h1->h2")]
    plain = compare.compare(runs, plan="p")
    assert set(plain["left_out"]) == {"p-refund-A-99", "p-refund-B-99"}, plain["left_out"]
    only_h2 = compare.compare(runs, plan="p", hooks={"h1", "h2"})
    assert only_h2["left_out"] == [] and only_h2["tasks"]["all"]["usage.output_tokens"]["a_n"] == 6


def test_a_run_that_wrote_no_code_is_counted_apart_and_can_be_left_out() -> None:
    runs = [*_arms(5), _run("p-refund-A-50", "A", no_code=True)]
    result = compare.compare(runs, plan="p")
    assert result["no_code"] == {"A": ["p-refund-A-50"], "B": []}
    assert result["tasks"]["all"]["fact_used"]["a_n"] == 6, "a run with no code is an answer, and a wrong one"
    without = compare.compare(runs, plan="p", with_code_only=True)
    assert without["tasks"]["all"]["usage.output_tokens"]["a_n"] == 5


def test_the_render_names_every_number_it_prints() -> None:
    text = compare.render(compare.compare(_arms(), plan="p"))
    assert "usage.output_tokens" in text and "B-A" in text and "95%" in text, text
    assert "cost" not in text and "$" not in text and "per million" not in text, "the comparison prints no price"

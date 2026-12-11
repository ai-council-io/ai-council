"""The delivery benchmark's runner and records (ADR-178 stage 5), without a model.

A run is minutes of a model's time, so everything around it is pinned here on inputs whose
answers are known:

* the summary is recomputed from the rows, and a summary that disagrees with them is named;
* a run that timed out or never started is not an answer; a check that could not call the
  function is a wrong answer, and counts as one;
* a plan is every combination, in an order that interleaves arms, and resumes from its rows;
* every arm runs with no MCP server, no KB gate, no recall and no hook-triggered analysis; the
  control works where no project resolves;
* a run's record carries the client's whole-session spend (`modelUsage`), every agent in it;
* a run's delivery figures come from its own transcript, read by the hooks' delivery instrument
  (`delivery_audit.py`);
* each run names the version of the hooks it was delivered through, each version is kept once, and
  a summary names every version and model it pooled — stage 5's first item-1 plan was stopped after
  five runs when arm B turned out to let a Bash write through, and nothing in its rows said so.
"""

from __future__ import annotations

import json
import shutil
import tarfile
from pathlib import Path

import pytest
from ai_council_eval.delivery_bench import records, runner, tasks


def _run(run_id: str = "p-refund-A-01", *, arm: str = "A", checks: dict | None = None,
         timed_out: bool = False, error: str = "", audit: dict | None = None, hooks: str = "h1",
         executor: str = "claude-x") -> records.AgentRun:
    return records.AgentRun(
        run_id=run_id, plan="p", task="refund", arm=arm, repeat=1, executor=executor, client="2.1.283",
        fixture="f", started_at="2026-09-28T19:00:00+00:00", duration_s=60.0, exit_code=0,
        timed_out=timed_out, session_id="s", checks=checks if checks is not None else
        {"fact_used": True, "rule_followed": False}, audit=audit or {"reissue_requests": 1}, error=error,
        hooks=hooks,
    )


# ---------------------------------------------------------------------------
# Records
# ---------------------------------------------------------------------------


def test_the_summary_is_its_rows_and_says_when_it_is_not(tmp_path: Path) -> None:
    rows, summary = tmp_path / "runs.ndjson", tmp_path / "summary.json"
    records.append_run(rows, _run("p-refund-A-01"))
    records.append_run(rows, _run("p-refund-A-02", checks={"error": "AttributeError: no refund_invoice"}))
    records.append_run(rows, _run("p-refund-A-03", timed_out=True, checks={}))
    [group] = records.write_summary(rows, summary)
    assert (group["runs"], group["answered"], group["timed_out"]) == (3, 2, 1)
    assert group["fact_used"] == 1, "the run whose function was missing answered, and answered wrong"
    assert records.verify_summary(rows, summary) == []
    records.append_run(rows, _run("p-refund-A-04"))
    assert "the rows changed after the summary was written" in records.verify_summary(rows, summary)
    tampered = json.loads(summary.read_text(encoding="utf-8"))
    tampered["groups"][0]["fact_used"] = 3
    summary.write_text(json.dumps(tampered), encoding="utf-8")
    assert "the summary disagrees with its own rows" in records.verify_summary(rows, summary)


def test_a_run_round_trips(tmp_path: Path) -> None:
    rows = tmp_path / "runs.ndjson"
    run = _run(audit={"reissue_requests": 2, "fates": ["complete"]})
    records.append_run(rows, run)
    assert records.read_runs(rows) == [run]


def test_a_row_written_before_runs_named_their_hooks_still_reads(tmp_path: Path) -> None:
    rows = tmp_path / "runs.ndjson"
    records.append_run(rows, _run())
    old = json.loads(rows.read_text(encoding="utf-8"))
    del old["hooks"]
    rows.write_text(json.dumps(old) + "\n", encoding="utf-8")
    [run] = records.read_runs(rows)
    assert run.hooks == "", "a row that never named its hooks must say so, not borrow a version"


def test_rows_made_through_different_hooks_or_models_are_never_pooled_unnoticed() -> None:
    groups = records.summarise([
        _run("p-refund-A-01", hooks="h1"), _run("p-refund-A-02", hooks="h2", executor="claude-y"),
        _run("p-refund-B-01", arm="B", hooks="h1"),
    ])
    a = next(g for g in groups if g["arm"] == "A")
    assert a["hooks"] == ["h1", "h2"] and a["executors"] == ["claude-x", "claude-y"], a
    b = next(g for g in groups if g["arm"] == "B")
    assert b["hooks"] == ["h1"] and b["executors"] == ["claude-x"], b
    table = records.render_markdown(groups, "d")
    a_line = next(line for line in table.splitlines() if line.startswith("| p | refund | A |"))
    b_line = next(line for line in table.splitlines() if line.startswith("| p | refund | B |"))
    assert "2 hook versions" in a_line and "2 models" in a_line, a_line
    assert "version" not in b_line and "models" not in b_line, b_line


def test_the_guard_of_item_one_is_summed_with_its_denominator() -> None:
    """"Rules before the first write" is item 1's guard; the summary carries it as a count over first
    writes, and the fate of every render, so the scorecard never prints a rate without its n."""
    groups = records.summarise([
        _run("p-refund-B-01", arm="B", audit={"first_writes": 2, "rules_before": 1,
                                              "fates": ["complete", "lost_while_alive"]}),
        _run("p-refund-B-02", arm="B", audit={"first_writes": 1, "rules_before": 1, "fates": ["complete"]}),
    ])
    [b] = groups
    assert (b["first_writes_total"], b["rules_before_total"]) == (3, 2), b
    assert b["fates"] == {"complete": 2, "lost_while_alive": 1}, b
    line = next(x for x in records.render_markdown(groups, "d").splitlines() if x.startswith("| p | refund | B |"))
    assert "| 2/3 |" in line, line


# ---------------------------------------------------------------------------
# Plan
# ---------------------------------------------------------------------------


def test_a_plan_is_every_combination_interleaved_and_resumes_from_its_rows(tmp_path: Path) -> None:
    specs = runner.plan("pilot", ["refund", "display"], ["control", "A"], 3)
    assert len(specs) == 12 and len({s.run_id for s in specs}) == 12
    assert specs == runner.plan("pilot", ["refund", "display"], ["control", "A"], 3), "not reproducible"
    long = runner.plan("pilot", ["refund"], ["control", "A"], 10)
    assert len({s.arm for s in long[:10]}) > 1, "the first ten runs were one arm: arms ran one after another"
    rows = tmp_path / "runs.ndjson"
    records.append_run(rows, _run(specs[3].run_id))
    left = runner.pending(specs, rows)
    assert len(left) == 11 and specs[3] not in left
    with pytest.raises(ValueError, match="unknown task or arm"):
        runner.plan("pilot", ["no-such-task"], ["A"], 1)
    # ADR-178 item 1 was decided A on 2026-10-12 and its arm B removed from the hooks: a plan that asks
    # for it would run arm A under B's name.
    with pytest.raises(ValueError, match="unknown task or arm"):
        runner.plan("pilot", ["refund"], ["B"], 1)


# ---------------------------------------------------------------------------
# One run's command and environment
# ---------------------------------------------------------------------------


def test_every_arm_runs_without_mcp_gate_recall_or_analysis(tmp_path: Path) -> None:
    cmd = runner.command("claude")
    assert "--strict-mcp-config" in cmd and cmd[cmd.index("--mcp-config") + 1] == '{"mcpServers": {}}'
    assert any(a.startswith("--allowedTools=") for a in cmd), "a list-valued flag before a positional prompt"
    base = {"CLAUDE_PROJECT_DIR": "/launcher", "PATH": "/usr/bin"}
    for arm in runner.ARMS:
        env = runner.environment(runner.RunSpec("p", "refund", arm, 1), base)
        assert (env["AI_COUNCIL_KB_GATE_ENABLED"], env["AI_COUNCIL_RECALL_ENABLED"],
                env["AI_COUNCIL_REANALYZE_ENABLED"]) == ("false", "false", "false")
        assert "CLAUDE_PROJECT_DIR" not in env and env["PATH"] == "/usr/bin", env
    assert runner.workdir(tmp_path, runner.RunSpec("p", "refund", "A", 1)).name == tasks.PROJECT
    control = runner.workdir(tmp_path, runner.RunSpec("p", "refund", "control", 1)).name
    assert control != tasks.PROJECT and tasks.PROJECT not in control and control not in tasks.PROJECT, (
        "the hooks resolve a project by a unique partial name too; the control must match none"
    )


# What the stream says — session, model, answer, spend, limit — is one reading for both benches, pinned on
# streams the real client wrote: `test_a_stream_counts_every_agent_and_the_whole_session.py` (`cli_stream`)
# and `test_a_run_that_hit_the_account_limit_is_not_a_measurement.py` (`cli_limits`).


# ---------------------------------------------------------------------------
# One run's delivery figures, from its own transcript
# ---------------------------------------------------------------------------


def test_a_run_s_figures_come_from_its_own_transcript(tmp_path: Path) -> None:
    session = "sess-bench-1"
    stamp = "2026-09-28T19:00:{:02d}.000Z"

    def rec(i: int, kind: str, **kw: object) -> dict:
        return {"type": kind, "uuid": f"u{i}", "timestamp": stamp.format(i), "sessionId": session,
                "entrypoint": "sdk-cli", "version": "2.1.283", **kw}

    usage = {"input_tokens": 50, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0, "output_tokens": 9}
    records_ = [
        rec(1, "assistant", message={"id": "m1", "role": "assistant", "usage": usage, "content": [
            {"type": "tool_use", "id": "t1", "name": "Read", "input": {"file_path": "/w/billing/invoices.py"}}]}),
        rec(2, "user", message={"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1",
                                                              "content": "file text"}]}),
        rec(3, "attachment", attachment={
            "type": "hook_additional_context", "hookEvent": "PostToolUse", "toolUseID": "t1",
            "content": ["AI Council: the context for billing/invoices.py is 9000 characters — more than this "
                        "channel carries, so it is queued WHOLE and arrives on your next tool call."]}),
        rec(4, "assistant", message={"id": "m2", "role": "assistant", "usage": usage, "content": [
            {"type": "tool_use", "id": "t2", "name": "Read", "input": {"file_path": "/w/billing/ledger.py"}}]}),
        rec(5, "user", message={"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t2",
                                                              "is_error": True, "content":
            "PreToolUse:Read hook error: Read was not run yet — this session is receiving 1 deferred item(s) "
            "first.\n\n  [MUST] Rule body (convention/rule-x)"}]}),
        rec(6, "assistant", message={"id": "m3", "role": "assistant", "usage": {**usage, "input_tokens": 70},
                                     "content": [{"type": "text", "text": "reading again"}]}),
    ]
    project = tmp_path / "projects" / "-w-delivery-bench"
    project.mkdir(parents=True)
    (project / f"{session}.jsonl").write_text("\n".join(json.dumps(r) for r in records_) + "\n", encoding="utf-8")
    figures = runner.audit_run(session, [str(tmp_path / "projects")])
    assert figures["renders_queued"] == 1 and figures["renders_parked"] == 0, figures
    assert (figures["reissue_requests"], figures["reissue_input_tokens"]) == (1, 70), figures
    assert figures["fates"] == ["complete"], figures
    refusal = records_[4]["message"]["content"][0]["content"]
    assert figures["delivered_chars"] == len(refusal), figures
    assert figures["rule_repeat_chars"] == 0, figures
    assert "error" in runner.audit_run("no-such-session", [str(tmp_path / "projects")])


def _hooks_copy(tmp_path: Path) -> Path:
    copy = tmp_path / "hooks"
    shutil.copytree(runner.HOOKS, copy, ignore=shutil.ignore_patterns("__pycache__"))
    return copy


def test_the_hooks_version_moves_with_the_code_and_not_with_the_configuration(tmp_path: Path) -> None:
    hooks = _hooks_copy(tmp_path)
    first = runner.hooks_digest(hooks)
    (hooks / "config.json").write_text('{"api_token": "another"}', encoding="utf-8")
    (hooks / "__pycache__").mkdir(exist_ok=True)
    (hooks / "__pycache__" / "x.pyc").write_bytes(b"\0")
    (hooks / ".context.sh.new").write_text("half of an atomic replace", encoding="utf-8")
    assert runner.hooks_digest(hooks) == first, "the installation's configuration or a cache moved the version"
    script = hooks / "context.sh"
    script.write_text(script.read_text(encoding="utf-8") + "\n# changed\n", encoding="utf-8")
    assert runner.hooks_digest(hooks) != first, "a change to a hook left its version where it was"


def test_each_hooks_version_is_kept_once_without_the_configuration(tmp_path: Path) -> None:
    hooks = _hooks_copy(tmp_path)
    root = tmp_path / "records"
    version = runner.archive_hooks(root, hooks)
    kept = root / "hooks" / f"{version}.tar.gz"
    with tarfile.open(kept) as tar:
        names = tar.getnames()
    assert "context.sh" in names and "config.json" not in names, names
    stamp = kept.stat().st_mtime_ns
    assert runner.archive_hooks(root, hooks) == version and kept.stat().st_mtime_ns == stamp, "kept twice"


def test_writers_racing_for_one_version_all_get_it(tmp_path: Path) -> None:
    """Measured 2026-09-30: three threads of the currency runner asked at once, all saw no archive,
    all wrote ONE partial name, and two died on `replace` — `.<version>.tar.gz.partial` was already
    gone. Each writer owns its partial now; whoever replaces last replaces equal bytes."""
    import threading

    hooks = _hooks_copy(tmp_path)
    root = tmp_path / "records"
    versions: list[str] = []
    errors: list[BaseException] = []
    barrier = threading.Barrier(6)

    def race() -> None:
        barrier.wait()
        try:
            versions.append(runner.archive_hooks(root, hooks))
        except BaseException as exc:  # noqa: BLE001 — the race's loser is what is under test
            errors.append(exc)

    threads = [threading.Thread(target=race) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors, errors
    assert len(set(versions)) == 1 and len(versions) == 6
    assert sorted(p.name for p in (root / "hooks").iterdir()) == [f"{versions[0]}.tar.gz"], (
        "a partial was left behind"
    )


def test_a_plan_names_the_hooks_of_each_run_and_a_change_in_the_middle_of_one(tmp_path: Path) -> None:
    """The whole runner, with a stand-in for the CLI that edits a hook while it "runs" once asked to."""
    hooks = _hooks_copy(tmp_path)
    signal_file = tmp_path / "edit-a-hook"
    fake = tmp_path / "claude"
    init = {"type": "system", "subtype": "init", "session_id": "s-fake", "model": "m-x", "claude_code_version": "9"}
    # The result event the real client wrote (`cli_streams/`), so the record is read off the client's shape.
    recorded = Path(__file__).parent / "cli_streams" / "background-subagent-then-resume" / "call-2.ndjson"
    (done,) = [e for e in map(json.loads, recorded.read_text().splitlines()) if e["type"] == "result"]
    done["session_id"] = "s-fake"
    stream = tmp_path / "stream.ndjson"
    stream.write_text(json.dumps(init) + "\n" + json.dumps(done) + "\n", encoding="utf-8")
    fake.write_text(
        "#!/bin/bash\ncat > /dev/null\n"
        f'[ -f "{signal_file}" ] && printf "\\n# edited\\n" >> "{hooks / "deliver-to-agent.sh"}"\n'
        f'cat "{stream}"\n',
        encoding="utf-8",
    )
    fake.chmod(0o755)
    root, work = tmp_path / "records", tmp_path / "work"
    specs = runner.plan("t", ["refund"], ["A"], 2)
    runner.run_plan(specs[:1], root, claude=str(fake), work_root=work, hooks=hooks)
    signal_file.touch()
    runner.run_plan(specs, root, claude=str(fake), work_root=work, hooks=hooks)
    first, second = records.read_runs(root / "runs.ndjson")
    assert first.hooks and "->" not in first.hooks, first.hooks
    assert second.hooks == f"{first.hooks}->{runner.hooks_digest(hooks)}", second.hooks
    assert {p.name for p in (root / "hooks").glob("*.tar.gz")} == {
        f"{v}.tar.gz" for v in second.hooks.split("->")}, "a version the runs went through was not kept"
    # The run's spend is the client's whole-session count (`modelUsage`), every agent in it — not `usage`.
    spend = first.audit["stream_spend"]
    reads = sum(m["cacheReadInputTokens"] for m in done["modelUsage"].values())
    assert isinstance(spend, dict) and spend["total"]["cache_read_input_tokens"] == reads
    assert spend["total"]["cache_read_input_tokens"] > done["usage"]["cache_read_input_tokens"]
    assert "stream_usage" not in first.audit and "cost_usd" not in first.audit, "tokens only, no price"


def test_a_run_works_where_no_claude_md_above_it_can_speak() -> None:
    """The client reads every CLAUDE.md from the working directory up; this repository's would be a
    second road for guidance in every arm."""
    work = runner.workdir(runner.WORK_ROOT, runner.RunSpec("p", "refund", "A", 1))
    assert runner.REPO not in work.parents, "the runs work inside this repository"
    speaking = [d / "CLAUDE.md" for d in work.parents if (d / "CLAUDE.md").exists()]
    assert not speaking, f"a CLAUDE.md above the working copy: {speaking}"


def test_the_scorecard_shows_every_rate_with_its_n_and_no_rate_without_one(tmp_path: Path) -> None:
    rows_path = tmp_path / "runs.ndjson"
    records.append_run(rows_path, _run("p-refund-A-01"))
    records.append_run(rows_path, _run("p-refund-B-01", arm="B", timed_out=True, checks={}))
    table = records.render_markdown(records.summarise(records.read_runs(rows_path)), "d1")
    assert "| p | refund | A | 1 | 1 | 1/1 | 0/1 |" in table, table
    assert "| p | refund | B | 1 | 0 | — | — |" in table, "a rate was printed over no answered run"

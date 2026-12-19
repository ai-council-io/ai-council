"""Unit tests for the run_ticket_distill activity (ADR-056, phase 5).

Mirrors ``test_activity_ingest`` — the ONLY boundary mocked is
``agent_runner.run_agent`` (scripted stdout carrying a ``{"results": [...]}``
object). The worker holds NO Council secret: the orchestrator mints the
owner-scoped token in-stack and passes it in; this activity only renders the MCP
config from that token and manages its lifecycle. Tickets are not staged files —
the text is in the prompt — so the working dir is a throwaway temp dir.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest
from agent_job_worker import agent_runner, mcp_access
from agent_job_worker.activities import ticket_distill as mod
from agent_job_worker.agent_runner import AgentOutcome
from ai_council_shared.agent_job_contract import TicketDistillInput


@pytest.fixture(autouse=True)
def _no_gateway(monkeypatch: pytest.MonkeyPatch) -> None:
    # Unit tests never reach the api-gateway; attachment staging is covered
    # explicitly in test_stage_ticket_attachments_*. Stub the HTTP so
    # run_ticket_distill's staging step is a no-op (returns {}) without a request.
    monkeypatch.setattr(mod, "_http_get", lambda *_a, **_k: (0, b""))


def _tickets() -> list[dict[str, Any]]:
    # The payload is only a REFERENCE (id + subject) — the agent reads each ticket
    # in full via get_ticket, so no body/description/journals cross the queue.
    return [
        {"external_id": "101", "subject": "Fix login race"},
        {"external_id": "102", "subject": "Add export button"},
    ]


def test_redistillation_finds_history_and_distinguishes_rejection_from_open_work() -> None:
    prompt = mod.build_ticket_distill_prompt("project", "github", _tickets())
    lookup = prompt.split("  2.")[1].split("  3.")[0]
    assert "include_history=true" in lookup and "ticket_id=<id>" in lookup
    assert "state=rejected" in prompt and "state=proposed" in prompt and "state=done" in prompt
    assert "Closed as not planned" in prompt and "Closed as duplicate" in prompt
    assert "open / in-progress / rejected" not in prompt


def _stream(text: str) -> str:
    """One stream-json assistant line carrying arbitrary text."""
    event = {
        "type": "assistant",
        "message": {"content": [{"type": "text", "text": text}]},
    }
    return json.dumps(event) + "\n"


def _stdout_with_results(results: list[dict[str, Any]]) -> str:
    """Wrap a results array in a stream-json assistant line the way the real
    ``claude -p`` output carries the job's final summary."""
    return _stream(json.dumps({"results": results}))


def _capture_run(store: dict[str, Any], stdout: str) -> Any:
    """A fake run_agent that records what it was handed and reads the mcp config
    WHILE it still exists (the activity deletes it afterwards)."""
    async def fake(**kwargs: Any) -> AgentOutcome:
        store["model"] = kwargs["model"]
        store["mcp_config_path"] = kwargs["mcp_config_path"]
        store["allowed_tools"] = kwargs["allowed_tools"]
        store["cwd"] = kwargs["cwd"]
        store["config_body"] = json.loads(
            Path(kwargs["mcp_config_path"]).read_text(encoding="utf-8"),
        )
        store["mode"] = oct(os.stat(kwargs["mcp_config_path"]).st_mode & 0o777)
        store["cwd_exists_during_run"] = os.path.isdir(kwargs["cwd"])
        return AgentOutcome(ok=True, stdout=stdout)
    return fake


@pytest.mark.asyncio
async def test_happy_path_distilled(monkeypatch: pytest.MonkeyPatch) -> None:
    store: dict[str, Any] = {}
    stdout = _stdout_with_results([
        {"external_id": "101", "status": "distilled", "title": "Ticket #101: Fix login race",
         "entries_written": 2, "knowledge_fqn": "proj::knowledge/note/abc"},
        {"external_id": "102", "status": "distilled", "title": "Ticket #102: Add export button",
         "entries_written": 1},
    ])
    monkeypatch.setattr(agent_runner, "_spawn_agent", _capture_run(store, stdout))

    results = await mod.run_ticket_distill(TicketDistillInput(
        project_id="proj-1", source_id="src-1",
        provider="redmine", mcp_token="owner-token-xyz",
        tickets=_tickets(),
    ))

    by_id = {r.external_id: r for r in results}
    assert by_id["101"].status == "distilled"
    assert by_id["101"].entries_written == 2
    assert by_id["101"].knowledge_fqn == "proj::knowledge/note/abc"
    assert by_id["102"].status == "distilled"

    # The token minted in-stack is placed verbatim as the bearer at the local URL.
    server = store["config_body"]["mcpServers"]["ai-council"]
    assert server["url"] == mcp_access.LOCAL_MCP_URL
    assert server["headers"]["Authorization"] == "Bearer owner-token-xyz"
    # Config file is private…
    assert store["mode"] == "0o600"
    # …and removed after the run (holds a bearer); the throwaway cwd is gone too.
    assert not os.path.exists(store["mcp_config_path"])
    assert store["cwd_exists_during_run"] is True
    assert not os.path.exists(store["cwd"])


@pytest.mark.asyncio
@pytest.mark.requirement("R-KR-38")
@pytest.mark.parametrize(("named", "runs_with"), [
    ("claude-opus-5-5", "claude-opus-5-5"),
    # A sweep older than the project setting names none: this host's own model answers.
    ("", mod.settings.claude_model),
])
async def test_the_project_s_model_distills_and_a_sweep_naming_none_gets_the_host_s(
    monkeypatch: pytest.MonkeyPatch, named: str, runs_with: str,
) -> None:
    """KC-2.18: the model is the project's setting, carried in by the sweep — never only the host's
    environment."""
    store: dict[str, Any] = {}
    monkeypatch.setattr(agent_runner, "_spawn_agent", _capture_run(store, _stdout_with_results([
        {"external_id": "101", "status": "distilled"}, {"external_id": "102", "status": "distilled"},
    ])))

    await mod.run_ticket_distill(TicketDistillInput(
        project_id="p", source_id="s", provider="redmine", mcp_token="tok", tickets=_tickets(),
        model=named,
    ))

    assert store["model"] == runs_with


@pytest.mark.asyncio
async def test_allowlist_excludes_destructive_tools(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store: dict[str, Any] = {}
    monkeypatch.setattr(
        agent_runner, "_spawn_agent",
        _capture_run(store, _stdout_with_results([
            {"external_id": "101", "status": "distilled"},
            {"external_id": "102", "status": "distilled"},
        ])),
    )
    await mod.run_ticket_distill(TicketDistillInput(
        project_id="p", source_id="s",
        provider="redmine", mcp_token="tok",
        tickets=_tickets(),
    ))

    allowed = store["allowed_tools"]
    # Read + query + create/augment are present.
    assert "Read" in allowed
    assert "mcp__ai-council__store_knowledge" in allowed
    assert "mcp__ai-council__update_knowledge" in allowed
    # The agent reads each ticket in full itself, and code search pins real entities.
    assert "mcp__ai-council__get_ticket" in allowed
    assert "mcp__ai-council__search_code" in allowed
    assert "mcp__ai-council__grep_code" in allowed
    # Destructive / host-mutating tools are NEVER granted (bypassPermissions safe).
    for banned in (
        "Bash", "Write", "Edit",
        "delete_knowledge", "merge_knowledge",
    ):
        assert banned not in allowed


@pytest.mark.asyncio
async def test_empty_token_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    called = {"ran": False}

    async def fake(**_k: Any) -> AgentOutcome:
        called["ran"] = True
        return AgentOutcome(ok=True, stdout="")

    monkeypatch.setattr(agent_runner, "_spawn_agent", fake)
    results = await mod.run_ticket_distill(TicketDistillInput(
        project_id="p", source_id="s",
        provider="redmine", mcp_token="",
        tickets=_tickets(),
    ))

    assert {r.external_id for r in results} == {"101", "102"}
    assert all(r.status == "failed" for r in results)
    assert all("token" in r.error for r in results)
    assert called["ran"] is False  # never spawns an agent that would 401


@pytest.mark.asyncio
async def test_agent_spawn_failure_all_failed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake(**_k: Any) -> AgentOutcome:
        return AgentOutcome(ok=False, error="agent run timed out")

    monkeypatch.setattr(agent_runner, "_spawn_agent", fake)
    results = await mod.run_ticket_distill(TicketDistillInput(
        project_id="p", source_id="s",
        provider="redmine", mcp_token="tok",
        tickets=_tickets(),
    ))

    assert all(r.status == "failed" for r in results)
    assert all(r.error == "agent run timed out" for r in results)


@pytest.mark.asyncio
async def test_partial_results_missing_ticket_failed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store: dict[str, Any] = {}
    # Only ticket 101 reported → 102 must come back failed, never dropped.
    stdout = _stdout_with_results([
        {"external_id": "101", "status": "distilled", "entries_written": 1},
    ])
    monkeypatch.setattr(agent_runner, "_spawn_agent", _capture_run(store, stdout))

    results = await mod.run_ticket_distill(TicketDistillInput(
        project_id="p", source_id="s",
        provider="redmine", mcp_token="tok",
        tickets=_tickets(),
    ))
    by_id = {r.external_id: r for r in results}
    assert by_id["101"].status == "distilled"
    assert by_id["102"].status == "failed"
    assert "did not report" in by_id["102"].error
    # Config still cleaned up.
    assert not os.path.exists(store["mcp_config_path"])


@pytest.mark.asyncio
async def test_garbled_summary_all_failed(monkeypatch: pytest.MonkeyPatch) -> None:
    store: dict[str, Any] = {}

    async def fake(**kwargs: Any) -> AgentOutcome:
        store["mcp_config_path"] = kwargs["mcp_config_path"]
        return AgentOutcome(ok=True, stdout="no json summary here at all")

    monkeypatch.setattr(agent_runner, "_spawn_agent", fake)
    results = await mod.run_ticket_distill(TicketDistillInput(
        project_id="p", source_id="s",
        provider="redmine", mcp_token="tok",
        tickets=_tickets(),
    ))

    assert all(r.status == "failed" for r in results)
    assert not os.path.exists(store["mcp_config_path"])


@pytest.mark.asyncio
async def test_a_garbled_summary_is_restated_rather_than_costing_the_batch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The acceptance case: the work was done, only the envelope was malformed.

    Before this, one bad summary marked EVERY ticket in the batch `failed`, and they waited a
    full 900s sweep to be re-armed — with the identical prompt, which is a coin flip rather
    than a correction. Now the model is shown its own transcript and asked for the summary
    alone.
    """
    calls: list[dict[str, Any]] = []
    good = _stdout_with_results([
        {"external_id": "101", "status": "distilled", "title": "t", "entries_written": 2},
        {"external_id": "102", "status": "distilled", "title": "t", "entries_written": 1},
    ])

    async def fake(**kwargs: Any) -> AgentOutcome:
        calls.append(kwargs)
        if len(calls) == 1:
            return AgentOutcome(ok=True, stdout=_stream("I distilled both tickets."))
        return AgentOutcome(ok=True, stdout=good)

    monkeypatch.setattr(agent_runner, "_spawn_agent", fake)
    results = await mod.run_ticket_distill(TicketDistillInput(
        project_id="p", source_id="s",
        provider="redmine", mcp_token="tok",
        tickets=_tickets(),
    ))

    assert [r.status for r in results] == ["distilled", "distilled"]
    assert all(r.corrected is True for r in results), "the run-level metric did not reach the rows"
    assert all(r.attempts == 2 for r in results)


@pytest.mark.asyncio
async def test_the_restatement_cannot_write_knowledge_twice(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The property that makes correcting this job safe at all.

    The distill agent holds `store_knowledge` and friends. If the correction kept them, a
    malformed summary would cost the base a second copy of every note the first pass wrote.
    """
    calls: list[dict[str, Any]] = []

    async def fake(**kwargs: Any) -> AgentOutcome:
        calls.append(kwargs)
        if len(calls) == 1:
            return AgentOutcome(ok=True, stdout=_stream("did the work, forgot the summary"))
        return AgentOutcome(ok=True, stdout=_stdout_with_results([]))

    monkeypatch.setattr(agent_runner, "_spawn_agent", fake)
    await mod.run_ticket_distill(TicketDistillInput(
        project_id="p", source_id="s",
        provider="redmine", mcp_token="tok",
        tickets=_tickets(),
    ))

    assert len(calls) == 2, "the correction never ran"
    assert "store_knowledge" in calls[0]["allowed_tools"]
    assert calls[1]["allowed_tools"] == "", "the retry could distil the same tickets twice"
    assert calls[1]["mcp_config_path"] == ""
    assert "not repeat" in calls[1]["prompt"].lower()


@pytest.mark.asyncio
async def test_unknown_status_coerced_to_failed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stdout = _stdout_with_results([
        {"external_id": "101", "status": "banana"},
        {"external_id": "102", "status": "distilled"},
    ])

    async def fake(**_k: Any) -> AgentOutcome:
        return AgentOutcome(ok=True, stdout=stdout)

    monkeypatch.setattr(agent_runner, "_spawn_agent", fake)
    results = await mod.run_ticket_distill(TicketDistillInput(
        project_id="p", source_id="s",
        provider="redmine", mcp_token="tok",
        tickets=_tickets(),
    ))
    by_id = {r.external_id: r for r in results}
    assert by_id["101"].status == "failed"  # unknown vocab → failed
    assert by_id["102"].status == "distilled"


@pytest.mark.asyncio
async def test_no_tickets_returns_empty(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake(**_k: Any) -> AgentOutcome:
        msg = "should not run"
        raise AssertionError(msg)

    monkeypatch.setattr(agent_runner, "_spawn_agent", fake)
    results = await mod.run_ticket_distill(TicketDistillInput(
        project_id="p", source_id="s", provider="redmine", mcp_token="tok",
        tickets=[{"subject": "no id"}],
    ))
    assert results == []


@pytest.mark.asyncio
async def test_stage_ticket_attachments_downloads_readable(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    def fake_get(url: str, _token: str, _timeout: float) -> tuple[int, bytes]:
        if url.endswith("/tickets/101"):
            return 200, json.dumps({
                "attachments": [
                    {"filename": "shot.png"},   # image → staged
                    {"filename": "dump.csv"},   # text → staged
                    {"filename": "data.zip"},   # archive → skipped (Read can't)
                ],
            }).encode()
        if url.endswith("/attachments/shot.png"):
            return 200, b"PNGDATA"
        if url.endswith("/attachments/dump.csv"):
            return 200, b"a,b\n1,2\n"
        return 404, b""

    monkeypatch.setattr(mod, "_http_get", fake_get)
    staged = await mod._stage_ticket_attachments(
        str(tmp_path), "proj-1", ["101"], "tok",
    )
    # Both readable files staged, and the archive is REPORTED rather than dropped: a `.zip`
    # is unpacked now, so the third entry is the archive's outcome, not its absence.
    assert [(a.ticket_id, a.filename, a.ok) for a in staged][:2] == [
        ("101", "shot.png", True), ("101", "dump.csv", True),
    ]
    assert len(staged) == 3, f"the archive left no trace: {staged}"
    assert (tmp_path / "attachments" / "101" / "shot.png").read_bytes() == b"PNGDATA"
    assert (tmp_path / "attachments" / "101" / "dump.csv").exists()
    assert not (tmp_path / "attachments" / "101" / "data.zip").exists()


@pytest.mark.asyncio
async def test_stage_ticket_attachments_best_effort_on_failure(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    # A ticket whose detail fetch fails contributes nothing and never raises.
    monkeypatch.setattr(mod, "_http_get", lambda *_a, **_k: (500, b""))
    staged = await mod._stage_ticket_attachments(
        str(tmp_path), "proj-1", ["101", "102"], "tok",
    )
    # Best effort, and SAID: the pass reports one outcome per ticket it could not read, so
    # "this ticket has no attachments" and "nobody could find out" stay different answers.
    assert [(a.ticket_id, a.ok) for a in staged] == [("101", False), ("102", False)]
    assert all(a.reason for a in staged)


def test_prompt_lists_staged_attachments_when_present() -> None:
    prompt = mod.build_ticket_distill_prompt(
        "proj-1", "redmine",
        [{"external_id": "101", "subject": "Broken DAG"}],
        staged_attachments=[
            mod.StagedAttachment("101", "grid.png"),
            mod.StagedAttachment("101", "run.log"),
        ],
    )
    assert "attachments/101/grid.png" in prompt
    assert "attachments/101/run.log" in prompt
    assert "Attachments (local files" in prompt


def test_the_prompt_says_a_ticket_already_covered_counts_zero() -> None:
    """`entries_written` must count WRITES, and the third case has to be named.

    Measured on a live run, 2026-09-09: ticket #10784 was already curated, the agent
    correctly wrote nothing, said so in prose — and reported `entries_written: 1`
    pointing at the entry it had only read. The instruction covered "created" and
    "updated" and left the third case to the model's judgement, so the journal
    recorded a write nobody made and "wrote one" became indistinguishable from
    "found one already there".
    """
    prompt = mod.build_ticket_distill_prompt(
        "proj-1", "redmine", [{"external_id": "1", "subject": "s"}],
    )

    assert "entries_written" in prompt
    # The instruction must reach the zero case, not merely mention the field.
    assert "0" in prompt.split("entries_written", 1)[1][:600], (
        "the prompt never tells the agent what to report for a ticket that needed "
        "no write, so the count conflates a write with a read"
    )
    assert "store_knowledge" in prompt

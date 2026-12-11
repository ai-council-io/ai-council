"""A task's transcripts beside its stream: the spend counted request by request, and what Council put into the
session.

The records are built in the shape the client writes them (keys taken from a real transcript of this machine,
2026-10-30): one record per content block of a response, each carrying the request's whole `usage`. The client's
side of the comparison is the series' own `spend`, read by `cli_stream.parse_stream` off a result event — the
reader the series uses, not a total this test believes in. Whether the live format is the one read here is
checked by the pilot: B's traces must not be zero, A's must be.
"""

from __future__ import annotations

import io
import json
import tarfile
from pathlib import Path
from typing import Any

import pytest
from ai_council_eval import cli_stream
from ai_council_eval.dev_bench import transcripts

TREE = "-home-dev-keycloak"
OPUS, HAIKU = "claude-opus-5-5", "claude-haiku-5-5"


def _usage(inp: int, out: int, read: int, w5: int, w1: int, think: int) -> dict[str, Any]:
    return {"input_tokens": inp, "cache_creation_input_tokens": w5 + w1, "cache_read_input_tokens": read,
            "output_tokens": out, "output_tokens_details": {"thinking_tokens": think},
            "server_tool_use": {"web_search_requests": 0, "web_fetch_requests": 0}, "service_tier": "standard",
            "cache_creation": {"ephemeral_1h_input_tokens": w1, "ephemeral_5m_input_tokens": w5}}


def _request(model: str, n: int, usage: dict[str, Any], *, blocks: int = 1, session: str = "s-1",
             content: list[dict[str, Any]] | None = None) -> list[str]:
    """One request as the client writes it: a record per content block, each with the request's whole usage."""
    return [json.dumps({"type": "assistant", "sessionId": session, "isSidechain": False, "requestId": f"req_{n}",
                        "message": {"id": f"msg_{n}", "model": model, "role": "assistant",
                                    "content": content or [{"type": "text", "text": "x"}], "usage": usage}})
            for _ in range(blocks)]


def _tool_use(name: str, n: int) -> list[dict[str, Any]]:
    return [{"type": "tool_use", "id": f"toolu_{n}", "name": name, "input": {}}]


def _hook(kind: str, content: str, command: str = "") -> str:
    attachment = {"type": kind, "hookName": "PreToolUse:Read", "toolUseID": "toolu_9", "hookEvent": "PreToolUse",
                  "content": content}
    if command:
        attachment |= {"command": command, "stdout": content, "stderr": "", "exitCode": "0"}
    return json.dumps({"type": "attachment", "attachment": attachment})


def _client_spend(by_model: dict[str, dict[str, int]]) -> dict[str, Any]:
    """The series' spend for a session, read by the series' own reader off the client's result event."""
    names = {ours: theirs for theirs, ours in cli_stream.SPEND_KINDS.items()}
    event = {"type": "result", "subtype": "success", "is_error": False, "session_id": "s-1",
             "modelUsage": {m: {names[k]: n for k, n in kinds.items()} for m, kinds in by_model.items()}}
    spend = cli_stream.parse_stream([json.dumps(event)])["spend"]
    assert isinstance(spend, dict)
    return spend


def _archive(to: Path, files: dict[str, list[str]]) -> None:
    """The archive `fetch_transcripts` takes: `./-home-dev-keycloak/...` under the client's projects directory."""
    with tarfile.open(to, "w:gz") as tar:
        for name, lines in files.items():
            data = ("\n".join(lines) + "\n").encode()
            info = tarfile.TarInfo(f"./{TREE}/{name}")
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))


MAIN_1 = _usage(2, 168, 28_581, 0, 25_958, 32)
MAIN_2 = _usage(1, 40, 54_539, 0, 300, 0)
SUB = _usage(3, 90, 18_744, 19_847, 0, 10)
#: Client totals of MAIN_1 + MAIN_2 (opus) and SUB (haiku), per kind.
CLIENT = {OPUS: {"input_tokens": 3, "output_tokens": 208, "cache_read_input_tokens": 83_120,
                 "cache_creation_input_tokens": 26_258, "cache_creation_5m_input_tokens": 0,
                 "cache_creation_1h_input_tokens": 26_258, "thinking_tokens": 32},
          HAIKU: {"input_tokens": 3, "output_tokens": 90, "cache_read_input_tokens": 18_744,
                  "cache_creation_input_tokens": 19_847, "cache_creation_5m_input_tokens": 19_847,
                  "cache_creation_1h_input_tokens": 0, "thinking_tokens": 10}}


def _series(tmp_path: Path, files: dict[str, list[str]], client: dict[str, dict[str, int]],
            stream: list[str] | None = None) -> Path:
    series_dir = tmp_path / "s1"
    task = series_dir / "54014"
    task.mkdir(parents=True)
    (series_dir / "series.json").write_text(json.dumps({"id": "s1", "tasks": ["54014", "54280"],
                                                        "tree": "/home/dev/keycloak"}))
    spend = _client_spend(client)
    (task / "run.json").write_text(json.dumps({"ticket": "54014", "spend": spend,
                                               "calls": [{"n": 1, "session_id": "s-1", "spend": spend}]}))
    (task / "call-1.ndjson").write_text("\n".join(stream or []) + "\n")
    _archive(task / "transcripts-1.tgz", files)
    return series_dir


def _reconciled(series_dir: Path) -> dict[str, Any]:
    return transcripts.reconcile_task(series_dir, "54014")


class TestTheSpendRequestByRequest:
    def test_each_request_is_counted_once_with_the_subagents_and_matches_the_client(self, tmp_path: Path) -> None:
        files = {"s-1.jsonl": _request(OPUS, 1, MAIN_1, blocks=3) + _request(OPUS, 2, MAIN_2, blocks=2),
                 "s-1/subagents/agent-a1.jsonl": _request(HAIKU, 3, SUB, blocks=2, session="s-1"),
                 "s-1/subagents/agent-a1.meta.json": ['{"agentType": "Explore"}']}

        read = _reconciled(_series(tmp_path, files, CLIENT))

        assert read["transcripts"]["by_model"] == CLIENT
        assert read["subagent_files"] == 1
        assert all(n == 0 for kinds in read["difference"].values() for n in kinds.values()), read["difference"]

    def test_a_session_of_another_task_in_the_same_tree_is_not_counted(self, tmp_path: Path) -> None:
        files = {"s-1.jsonl": _request(OPUS, 1, MAIN_1) + _request(OPUS, 2, MAIN_2),
                 "s-1/subagents/agent-a1.jsonl": _request(HAIKU, 3, SUB),
                 "s-0.jsonl": _request(OPUS, 7, _usage(9, 9_000, 900_000, 0, 90_000, 0), session="s-0"),
                 "s-0/subagents/agent-b2.jsonl": _request(HAIKU, 8, SUB, session="s-0")}

        read = _reconciled(_series(tmp_path, files, CLIENT))

        assert read["transcripts"]["by_model"] == CLIENT and read["subagent_files"] == 1

    def test_what_the_client_counted_beyond_the_requests_is_named_as_the_difference(self, tmp_path: Path) -> None:
        compacted = {model: dict(kinds) for model, kinds in CLIENT.items()}
        compacted[OPUS]["input_tokens"] += 3_045
        compacted[OPUS]["output_tokens"] += 2_217
        files = {"s-1.jsonl": _request(OPUS, 1, MAIN_1) + _request(OPUS, 2, MAIN_2),
                 "s-1/subagents/agent-a1.jsonl": _request(HAIKU, 3, SUB)}

        read = _reconciled(_series(tmp_path, files, compacted))

        assert read["difference"][OPUS]["input_tokens"] == 3_045
        assert read["difference"][OPUS]["output_tokens"] == 2_217
        assert read["difference"][HAIKU] == dict.fromkeys(CLIENT[HAIKU], 0)

    def test_a_task_whose_archive_holds_no_file_of_its_session_is_not_measured_rather_than_zero(
        self, tmp_path: Path,
    ) -> None:
        read = _reconciled(_series(tmp_path, {"s-0.jsonl": _request(OPUS, 7, MAIN_1, session="s-0")}, CLIENT))

        assert str(read["transcripts"]).startswith("not measured")
        assert "difference" not in read and str(read["traces"]).startswith("not measured")


INIT_B = json.dumps({"type": "system", "subtype": "init", "session_id": "s-1", "model": OPUS,
                     "mcp_servers": [{"name": "ai-council", "status": "connected"}],
                     "tools": ["Read", "mcp__ai-council__brief_me_on"]})
INIT_A = json.dumps({"type": "system", "subtype": "init", "session_id": "s-1", "model": OPUS, "mcp_servers": [],
                     "tools": ["Read"]})


class TestTheTracesOfCouncil:
    def test_b_shows_council_s_server_its_calls_and_its_hooks(self, tmp_path: Path) -> None:
        context = "Knowledge: 2 entries apply here"
        files = {"s-1.jsonl": _request(OPUS, 1, MAIN_1, content=_tool_use("mcp__ai-council__brief_me_on", 1))
                 + [_hook("hook_success", "Project rules: …", "/home/dev/.claude/hooks/ai-council-conventions/x.sh"),
                    _hook("hook_additional_context", context)]
                 + _request(OPUS, 2, MAIN_2, content=_tool_use("Read", 2)),
                 "s-1/subagents/agent-a1.jsonl": _request(
                     HAIKU, 3, SUB, content=_tool_use("mcp__ai-council__list_knowledge", 3), blocks=2)}

        traces = _reconciled(_series(tmp_path, files, CLIENT, [INIT_B]))["traces"]

        assert traces["mcp_servers"] == ["ai-council: connected"]
        assert traces["mcp_calls"] == {"ai-council": {"brief_me_on": 1, "list_knowledge": 1}}
        assert (traces["hook_records"], traces["hook_chars"]) == (2, len("Project rules: …") + len(context))

    def test_a_shows_none(self, tmp_path: Path) -> None:
        files = {"s-1.jsonl": _request(OPUS, 1, MAIN_1, content=_tool_use("Read", 1)),
                 "s-1/subagents/agent-a1.jsonl": _request(HAIKU, 3, SUB, content=_tool_use("Grep", 3))}

        traces = _reconciled(_series(tmp_path, files, CLIENT, [INIT_A]))["traces"]

        assert (traces["mcp_servers"], traces["mcp_calls"], traces["hook_records"]) == ([], {}, 0)


class TestReconcilingASeries:
    def test_every_task_that_ran_gets_its_reading_and_a_task_that_did_not_is_named(self, tmp_path: Path) -> None:
        series_dir = _series(tmp_path, {"s-1.jsonl": _request(OPUS, 1, MAIN_1)}, CLIENT)

        summary = transcripts.reconcile_series(series_dir)

        assert summary["tasks"]["54280"] == "not run"
        written = json.loads((series_dir / "54014" / "reconcile.json").read_text())
        assert written["session_ids"] == ["s-1"] and summary["tasks"]["54014"]["subagent_files"] == 0


def test_the_requests_are_read_in_every_kind_the_client_s_spend_names() -> None:
    assert set(transcripts.USAGE_PATHS) == set(cli_stream.SPEND_KINDS.values())


@pytest.mark.parametrize("model", ["<synthetic>"])
def test_a_record_the_client_made_up_is_not_a_request(tmp_path: Path, model: str) -> None:
    files = {"s-1.jsonl": _request(OPUS, 1, MAIN_1) + _request(OPUS, 2, MAIN_2)
             + _request(model, 4, _usage(0, 0, 0, 0, 0, 0)),
             "s-1/subagents/agent-a1.jsonl": _request(HAIKU, 3, SUB)}

    read = _reconciled(_series(tmp_path, files, CLIENT))

    assert model not in read["transcripts"]["by_model"]

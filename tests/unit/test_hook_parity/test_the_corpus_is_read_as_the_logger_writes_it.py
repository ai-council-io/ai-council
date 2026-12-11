"""The corpus of the parity instrument (HK-2.3) is read from the hook log by the logger's own prefix.

Every input here has a known answer: the log is written by the test, line by line, in the shape the
hook program's logger (`council-hooks/src/log.rs`) writes — `[time] [hook:pid] KIND`.
A STEP line quoting an INPUT, a payload whose prompt quotes a whole log line, the same payload
logged by two hooks and with its keys in another order: each is a way a reader that matched a
substring, or keyed by text, would count wrong.
"""
from __future__ import annotations

import json
import os
import stat
import subprocess
from pathlib import Path

from tests.council_hooks_program import program
from tests.hook_invocation_gate import hook_isolation_env
from tests.hook_parity import corpus


def _line(at: str, hook: str, kind: str) -> str:
    return f"[{at}] [{hook}:4242] {kind}\n"


def _payload(**fields: object) -> dict[str, object]:
    return {"session_id": "s-1", **fields}


def _write_log(path: Path, lines: list[str]) -> Path:
    path.write_text("".join(lines), encoding="utf-8")
    return path


def test_each_distinct_payload_is_one_row_whoever_logged_it_and_in_whatever_key_order(tmp_path: Path) -> None:
    prompt = _payload(hook_event_name="UserPromptSubmit", prompt="hi")
    reordered = dict(reversed(list(prompt.items())))
    read = _payload(hook_event_name="PreToolUse", tool_name="Read", tool_input={"file_path": "a.py"})
    older = _write_log(tmp_path / "hooks.log.1", [
        _line("2026-11-16 10:00:00.100", "project-conventions", "START"),
        _line("2026-11-16 10:00:00.200", "project-conventions", f"INPUT: {json.dumps(prompt)}"),
    ])
    newer = _write_log(tmp_path / "hooks.log", [
        _line("2026-11-16 11:00:00.000", "doc-reminder", f"INPUT: {json.dumps(reordered)}"),
        _line("2026-11-16 11:00:01.000", "context", f"INPUT: {json.dumps(read)}"),
        _line("2026-11-16 11:00:01.000", "deliver-to-agent", f"INPUT: {json.dumps(read)}"),
    ])
    rows, skipped = corpus.read_logs([older, newer])
    assert [(row.event, row.tool, row.logged_by, row.first_seen) for row in rows] == [
        ("UserPromptSubmit", "", ("doc-reminder", "project-conventions"), "2026-11-16 10:00:00.200"),
        ("PreToolUse", "Read", ("context", "deliver-to-agent"), "2026-11-16 11:00:01.000"),
    ]
    assert (skipped.empty, skipped.not_json, skipped.not_object) == (0, 0, 0)


def test_only_an_input_line_is_read_and_what_is_not_a_payload_is_counted(tmp_path: Path) -> None:
    quoted = "[2026-11-16 09:00:00.000] [context:1] INPUT: {\"session_id\": \"ghost\"}"
    talks = _payload(hook_event_name="UserPromptSubmit", prompt=quoted)
    log = _write_log(tmp_path / "hooks.log", [
        _line("2026-11-16 12:00:00.000", "kb-gate", 'STEP: saw INPUT: {"session_id": "step"}'),
        _line("2026-11-16 12:00:00.001", "context", "INPUT: (empty)"),
        _line("2026-11-16 12:00:00.002", "context", "INPUT: not json at all"),
        _line("2026-11-16 12:00:00.003", "context", "INPUT: [1, 2]"),
        _line("2026-11-16 12:00:00.004", "project-conventions", f"INPUT: {json.dumps(talks)}"),
        '  a line of a multi-line STEP: [2026-11-16 09:00:00.000] [context:1] INPUT: {"session_id": "loose"}\n',
    ])
    rows, skipped = corpus.read_logs([log])
    assert [row.payload["session_id"] for row in rows] == ["s-1"], "only the real INPUT line is a row"
    assert rows[0].payload["prompt"] == quoted, "a payload quoting a log line is a field, not a line"
    assert (skipped.empty, skipped.not_json, skipped.not_object) == (1, 1, 1)


def test_the_logger_s_own_line_is_read_back(tmp_path: Path) -> None:
    """Positive control on the producer side: a line the REAL program's logger wrote is a row.

    `update-notice` logs its input whenever a notice waits, so the test leaves one in its own hooks root."""
    log = tmp_path / "logs" / "hooks.log"
    hooks_root = tmp_path / "hooks-root"
    hooks_root.mkdir()
    (hooks_root / ".ai-council-update-notice").write_text("Council was updated.\n", encoding="utf-8")
    payload = _payload(hook_event_name="UserPromptSubmit", prompt="hi")
    env = {**hook_isolation_env(), "PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(tmp_path / "home"),
           "AI_COUNCIL_HOOKS_ROOT": str(hooks_root), "AI_COUNCIL_HOOK_LOG_FILE": str(log)}
    subprocess.run(  # noqa: S603 — the hook program built from this tree, run as the installer registers it
        [str(program()), "--agent", "claude-code", "update-notice"],
        input=json.dumps(payload), text=True, capture_output=True, check=True, env=env,
    )
    rows, _ = corpus.read_logs([log])
    assert [(row.payload, row.logged_by) for row in rows] == [(payload, ("update-notice",))]


def test_a_payload_with_a_transcript_of_claude_code_is_told_from_a_synthetic_one(tmp_path: Path) -> None:
    transcript = tmp_path / ".claude" / "projects" / "-repo" / "s-1.jsonl"
    transcript.parent.mkdir(parents=True)
    transcript.write_text("{}\n", encoding="utf-8")
    assert corpus.origin_of(_payload(transcript_path=str(transcript))) == corpus.CLAUDE_CODE
    assert corpus.origin_of(_payload(transcript_path=str(tmp_path / "t.jsonl"))) == corpus.SYNTHETIC
    gone = tmp_path / ".claude" / "projects" / "-repo" / "gone.jsonl"
    assert corpus.origin_of(_payload(transcript_path=str(gone))) == corpus.SYNTHETIC
    assert corpus.origin_of(_payload()) == corpus.SYNTHETIC


def test_the_corpus_accumulates_across_readings_and_is_kept_from_other_users(tmp_path: Path) -> None:
    first = _payload(hook_event_name="SessionStart", source="startup")
    second = _payload(hook_event_name="SessionEnd", reason="exit")
    out = tmp_path / "cache" / "corpus.jsonl"
    rows, _ = corpus.read_logs([_write_log(tmp_path / "a.log", [
        _line("2026-11-16 08:00:00.000", "telemetry", f"INPUT: {json.dumps(first)}"),
    ])])
    corpus.write(rows, out)
    assert stat.S_IMODE(out.stat().st_mode) == 0o600, "the corpus holds prompts and file bodies"
    later, _ = corpus.read_logs([_write_log(tmp_path / "b.log", [
        _line("2026-11-17 08:00:00.000", "telemetry", f"INPUT: {json.dumps(first)}"),
        _line("2026-11-17 08:00:01.000", "telemetry", f"INPUT: {json.dumps(second)}"),
    ])])
    merged = corpus.merge(corpus.read(out), later)
    assert [(row.event, row.first_seen) for row in merged] == [
        ("SessionStart", "2026-11-16 08:00:00.000"), ("SessionEnd", "2026-11-17 08:00:01.000"),
    ]
    assert corpus.tally(merged) == {("SessionStart", ""): 1, ("SessionEnd", ""): 1}

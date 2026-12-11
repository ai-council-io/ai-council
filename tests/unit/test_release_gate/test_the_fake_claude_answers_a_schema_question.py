"""The fake `claude` answers a `--json-schema` run with the object a gate gave it, as the real CLI does.

A host job that asks for an object — the knowledge reviewer among them — runs `claude -p` with the
prompt as TEXT on stdin and reads the answer from the last `result` event's `structured_output`
(`agent_runner.schema_answer`, ADR-138). A gate that drives a review through the real worker needs
the fake to answer that way: the object is the gate's (`FAKE_CLAUDE_ANSWER`), the prompt the worker
built is recorded so the gate can see the job reached the model, and without an object the run
answers none — the worker then names the missing answer instead of reading an empty review.

Each case runs the real fake with the argv the real runner builds (`build_agent_argv`), and reads
its stdout with the real reader.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

from agent_job_worker.agent_runner import build_agent_argv, schema_answer

FAKE_CLAUDE = Path(__file__).resolve().parents[3] / "scripts" / "internal" / "fake-claude" / "claude"
PROMPT = "## Task 1 — code task\n<entry>\nThe open tree mark-7 lives here.\n</entry>\n"
ANSWER = {
    "verdicts": [{
        "task": "1", "outcome": "reviewed", "reason": "", "kind": "code_description", "still_holds": "no",
        "divergence": "direct_contradiction", "relation": "", "what": "mark-7 is gone",
        "grounds": [{"source": "entry", "ref": "", "quote": "The open tree mark-7 lives here."}],
        "checked_symbols": [],
    }],
    "search_failures": [],
}


def _ask(tmp_path: Path, *, answer: Path | None) -> tuple[subprocess.CompletedProcess[str], Path]:
    transcript = tmp_path / "transcript.jsonl"
    env = {key: value for key, value in os.environ.items() if not key.startswith("FAKE_CLAUDE_")}
    env["FAKE_CLAUDE_TRANSCRIPT"] = str(transcript)
    if answer is not None:
        env["FAKE_CLAUDE_ANSWER"] = str(answer)
    argv = build_agent_argv(
        claude_binary=str(FAKE_CLAUDE), model="fake-model", allowed_tools="Read,Grep,Glob",
        json_schema=json.dumps({"type": "object"}),
    )
    done = subprocess.run(
        argv, cwd=tmp_path, env=env, input=PROMPT, capture_output=True, text=True, check=False, timeout=30,
    )
    return done, transcript


def _recorded(transcript: Path) -> list[dict[str, object]]:
    return [json.loads(line) for line in transcript.read_text().splitlines() if line.strip()]


def test_a_schema_run_answers_with_the_object_it_was_given_and_records_the_prompt(tmp_path: Path) -> None:
    answer = tmp_path / "answer.json"
    answer.write_text(json.dumps(ANSWER))

    done, transcript = _ask(tmp_path, answer=answer)

    assert done.returncode == 0, done.stderr
    read = schema_answer(done.stdout, array_key="verdicts")
    assert read.problem == "", read.problem
    assert read.value == ANSWER
    assert {"kind": "prompt", "content": PROMPT} in _recorded(transcript)


def test_without_an_object_a_schema_run_answers_none(tmp_path: Path) -> None:
    done, transcript = _ask(tmp_path, answer=None)

    assert done.returncode == 0, done.stderr
    assert '"type": "result"' in done.stdout, "control: the run ended as a run"
    read = schema_answer(done.stdout, array_key="verdicts")
    assert read.value is None
    assert "never answered through the structured output" in read.problem
    assert {"kind": "prompt", "content": PROMPT} in _recorded(transcript)


def test_an_object_that_cannot_be_read_is_refused_by_name(tmp_path: Path) -> None:
    done, _ = _ask(tmp_path, answer=tmp_path / "missing.json")

    assert done.returncode != 0
    assert "FAKE_CLAUDE_ANSWER" in done.stderr

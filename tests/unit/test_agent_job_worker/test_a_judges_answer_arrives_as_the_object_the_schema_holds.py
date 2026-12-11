"""A reviewer's answer — and a second-pass judge's — is the object the schema holds.

The class this closes, measured on the live stand before the fix: the model does the
review CORRECTLY and reports it in prose (`knowledge/decision/9f9aad32…`) — four of
six first attempts under this project's rulebook — and the run pays a correction for
it or fails. `claude -p --json-schema` hands back a schema-valid object in
`result.structured_output` whatever the model writes around it.

Measured on claude 2.1.280 in the reviewer's own posture (default permission mode,
`--allowedTools Read,Grep,Glob`, `--setting-sources ""`, `--strict-mcp-config`), with
a prompt that asked for prose first::

    tools used               Read, StructuredOutput
    assistant text           two paragraphs of prose, no JSON
    result.structured_output {"findings": [{…schema-valid…}]}
    permission_denials       []

So the fake below prints exactly that shape. It is a real executable, and the
activity runs through the real `_spawn_agent`: the argv the CLI would receive, the
stream it would print and the validator that reads it are all the production ones —
only the model is scripted. A fake that returned already-parsed messages would skip
the one layer this change lives in.

**The trap the old validator would have walked into**, and the reason the object is
read from the result event rather than from the text: the prose carries no JSON at
all, so a validator searching the assistant TEXT for `{"findings": …}` reports "no
JSON object" on a perfect answer.
"""

from __future__ import annotations

import json
import os
import stat
import sys
from pathlib import Path
from typing import Any

import pytest
from agent_job_worker.activities import review, second_pass
from ai_council_shared.agent_job_contract import (
    REVIEW_EXAMINED_FIELDS,
    REVIEW_EXAMINED_KEY,
    JudgedFinding,
    ReviewGroupInput,
    ReviewUnitInput,
    ReviewVerdict,
    SecondPassInput,
    review_output_schema,
    second_pass_output_schema,
    unwrap_review_answer,
)

_FAKE = r'''#!{python}
import json, os, sys
sys.stdin.read()
with open(os.environ["FAKE_CLAUDE_ARGV"], "a") as f:
    f.write(json.dumps(sys.argv[1:]) + "\n")
scenario = os.environ["FAKE_CLAUDE_SCENARIO"]
if scenario == "unknown_option":
    # Verbatim shape of claude 2.1.280 refusing an option it does not know.
    sys.stderr.write("error: unknown option '--json-schema'\n")
    sys.exit(1)
def emit(event):
    print(json.dumps(event), flush=True)
emit({{"type": "system", "subtype": "init"}})
obj = json.loads(os.environ.get("FAKE_CLAUDE_OBJECT", "null"))
if scenario in ("prose_and_object", "refusal_and_empty", "no_object"):
    text = os.environ["FAKE_CLAUDE_TEXT"]
    emit({{"type": "assistant", "message": {{"content": [{{"type": "text", "text": text}}]}}}})
if scenario != "no_object":
    emit({{"type": "assistant", "message": {{"content": [
        {{"type": "tool_use", "name": "StructuredOutput", "input": obj}}]}}}})
result = {{"type": "result", "subtype": "success", "is_error": False,
          "result": json.dumps(obj) if scenario != "no_object" else "done"}}
if scenario != "no_object":
    result["structured_output"] = obj
emit(result)
'''

_FINDING = {
    "file": "api/gateway.py",
    "quote": "ch = Channel(host=\"x\", port=1)",
    "comment": "builds a gRPC channel directly instead of through create_stub",
    "severity": "high",
    "category": "architecture",
}


@pytest.fixture
def fake_claude(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    script = tmp_path / "claude"
    script.write_text(_FAKE.format(python=sys.executable))
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    argv_log = tmp_path / "argv.jsonl"
    monkeypatch.setenv("FAKE_CLAUDE_ARGV", str(argv_log))
    monkeypatch.setattr(review.settings, "claude_binary", str(script))
    monkeypatch.setattr(second_pass.settings, "claude_binary", str(script))
    return argv_log


def _scenario(
    monkeypatch: pytest.MonkeyPatch, name: str, *, obj: Any = None, text: str = "",  # noqa: ANN401
) -> None:
    monkeypatch.setenv("FAKE_CLAUDE_SCENARIO", name)
    monkeypatch.setenv("FAKE_CLAUDE_OBJECT", json.dumps(obj))
    monkeypatch.setenv("FAKE_CLAUDE_TEXT", text)


def _schema_sent(argv_log: Path) -> list[dict[str, Any]]:
    schemas = []
    for line in argv_log.read_text().splitlines():
        argv = json.loads(line)
        assert "--json-schema" in argv, f"the CLI was not given a schema: {argv}"
        schemas.append(json.loads(argv[argv.index("--json-schema") + 1]))
    return schemas


#: Every answer below declares the one file `_group()` sends — since 2026-09-23 an
#: object that vouches for no file is not an answer (`REVIEW_EXAMINED_KEY`).
_EXAMINED = {REVIEW_EXAMINED_KEY: [{
    REVIEW_EXAMINED_FIELDS["file_path"]: "api/gateway.py",
    REVIEW_EXAMINED_FIELDS["verdict"]: ReviewVerdict.REVIEWED.value,
}]}


def _group() -> ReviewGroupInput:
    return ReviewGroupInput(
        anchor="api",
        units=[ReviewUnitInput(
            path="api/gateway.py", operation="modified",
            hunks='@@ -1 +1 @@\n+ch = Channel(host="x", port=1)',
        )],
        rules=["gRPC channels only via shared helpers"],
        model="claude-opus-5",
        language="en",
    )


class TestTheReviewer:
    @pytest.mark.asyncio
    async def test_a_prose_answer_with_its_object_is_the_object(
        self, fake_claude: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """THE case: correct review, reported in prose. The object is the answer."""
        answer = {"findings": [_FINDING], **_EXAMINED}
        _scenario(
            monkeypatch, "prose_and_object",
            obj=answer,
            text="This diff builds a raw Channel, bypassing the shared helper. "
                 "That matters because the helper carries the deadline.",
        )

        reply = await review.run_review_group(_group())

        # Inside the v9 envelope (ADR-166), the object itself.
        assert json.loads(unwrap_review_answer(reply)[0]) == answer
        assert _schema_sent(fake_claude) == [review_output_schema()], (
            "the CLI was held to a schema other than the one derived from the contract"
        )

    @pytest.mark.asyncio
    async def test_an_object_with_no_prose_at_all_is_an_answer(
        self, fake_claude: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """"The model returned no text" is the old validator's first refusal — and
        a model that answers ONLY through the structured tool has returned no text.
        That is a complete answer here, not an empty one."""
        _scenario(monkeypatch, "object_only", obj={"findings": [], **_EXAMINED})

        reply = await review.run_review_group(_group())

        assert json.loads(unwrap_review_answer(reply)[0]) == {"findings": [], **_EXAMINED}

    @pytest.mark.asyncio
    async def test_an_object_that_vouches_for_no_file_fails_the_group_by_name(
        self, fake_claude: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The measured hole, end to end through the real runner: `{"findings": []}`
        and not one word, from a reviewer that had nothing it could judge. It used to
        be accepted and stored as a clean review. Now the file it never declared earns
        exactly one correction, and a second silence fails the group naming the file."""
        _scenario(monkeypatch, "object_only", obj={"findings": [], REVIEW_EXAMINED_KEY: []})

        with pytest.raises(review.ReviewGroupError) as raised:
            await review.run_review_group(_group())

        assert "api/gateway.py" in str(raised.value)
        assert len(fake_claude.read_text().splitlines()) == 2, (
            "an undeclared file earns exactly one correction"
        )

    @pytest.mark.asyncio
    async def test_a_refusal_carrying_an_empty_object_is_not_a_clean_review(
        self, fake_claude: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The schema makes a declining model emit `{"findings": []}` — the shape of
        the strongest claim this system makes. Its words are what say it declined."""
        _scenario(
            monkeypatch, "refusal_and_empty",
            obj={"findings": []},
            text="I'm sorry, but I can't help with reviewing this change.",
        )

        with pytest.raises(review.ReviewGroupError, match="refused"):
            await review.run_review_group(_group())

    @pytest.mark.asyncio
    async def test_a_run_that_delivered_no_object_is_named(
        self, fake_claude: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _scenario(
            monkeypatch, "no_object", text="Here is my review: the channel is wrong.",
        )

        with pytest.raises(review.ReviewGroupError) as raised:
            await review.run_review_group(_group())

        assert "structured" in str(raised.value)
        assert len(fake_claude.read_text().splitlines()) == 2, (
            "a missing object earns exactly one correction"
        )

    @pytest.mark.asyncio
    async def test_a_cli_too_old_for_the_schema_flag_is_named_as_such(
        self, fake_claude: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """This change adds a flag to the reviewer's argv, so the one host it can
        break is a host whose CLI predates it. Measured on 2.1.280 with an option
        it does not know: exit 1, nothing on stdout, the refusal on stderr. The
        group's failure must say THAT — not that the model answered without the
        structured object, about a model that never ran."""
        _scenario(monkeypatch, "unknown_option")

        with pytest.raises(review.ReviewGroupError) as raised:
            await review.run_review_group(_group())

        assert "unknown option '--json-schema'" in str(raised.value)
        assert "structured" not in str(raised.value), (
            "the cause is the CLI's refusal, not the model's answer"
        )
        assert len(fake_claude.read_text().splitlines()) == 1, (
            "a CLI that refuses its argv refuses a correction the same way"
        )


class TestTheSecondPass:
    def _job(self) -> SecondPassInput:
        return SecondPassInput(
            findings=[JudgedFinding(
                number=1, location="api/gateway.py:1", comment="raw channel",
                reasoning="bypasses the helper",
            )],
            hunks='--- api/gateway.py ---\n+ch = Channel(host="x", port=1)',
        )

    @pytest.mark.asyncio
    async def test_the_verdict_is_the_object_the_schema_holds(
        self, fake_claude: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _scenario(
            monkeypatch, "prose_and_object",
            obj={"refuted": []},
            text="None of these comments is contradicted by the diff.",
        )

        reply = await second_pass.run_second_pass(self._job())

        assert json.loads(reply) == {"refuted": []}
        assert _schema_sent(fake_claude) == [second_pass_output_schema()]

    @pytest.mark.asyncio
    async def test_a_refusing_judge_is_not_an_empty_verdict(
        self, fake_claude: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """An empty refutation list AUTHORISES publishing unconfirmed — so a judge
        that declined must never read as one that found nothing to refute."""
        _scenario(
            monkeypatch, "refusal_and_empty",
            obj={"refuted": []},
            text="I'm sorry, but I can't help with that.",
        )

        with pytest.raises(second_pass.SecondPassError, match="refused"):
            await second_pass.run_second_pass(self._job())


def test_the_fake_is_a_real_executable() -> None:
    """The control for everything above: these tests spawn a process. A fake that
    could not run would fail every case by spawn error, not by assertion."""
    assert os.access(sys.executable, os.X_OK)

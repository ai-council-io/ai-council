"""Transcripts in the client's own record shapes, for tests that run `delivery_audit.py` on a corpus whose
answers are known before the run: a session's records (`_Transcript`), the stand-ins and parts a wide
render arrives as, and one run of the instrument over a root (`_run`).

The shapes are those of client 2.1.28x, the ones the instrument documents it reads.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from types import ModuleType

REPO = Path(__file__).resolve().parents[3]
#: Where the delivery instrument lives: a tool of the checkout, not a file the hooks ship.
INTERNAL = REPO / "scripts" / "internal"


def _load(name: str, file: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, INTERNAL / file)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _rec(kind: str, i: int, session: str, **kw: object) -> dict:
    minute, second = divmod(i, 60)
    base: dict = {"type": kind, "uuid": f"u{i}", "timestamp": f"2026-09-28T11:{minute:02d}:{second:02d}.000Z",
                  "sessionId": session, "entrypoint": "cli", "version": "2.1.283"}
    base.update(kw)
    return base


class _Transcript:
    def __init__(self, session: str, start: int = 0) -> None:
        self.session = session
        self.i = start
        self.records: list[dict] = []

    def _next(self) -> int:
        self.i += 1
        return self.i

    def call(self, use: str, tool: str, tool_input: dict | None = None, tokens: int = 100) -> None:
        self.records.append(_rec("assistant", self._next(), self.session, message={
            "id": f"m-{use}", "role": "assistant",
            "content": [{"type": "tool_use", "id": use, "name": tool, "input": tool_input or {}}],
            "usage": {"input_tokens": tokens, "cache_read_input_tokens": 0,
                      "cache_creation_input_tokens": 0, "output_tokens": 1}}))

    def ok(self, use: str, text: str = "ok") -> None:
        self.records.append(_rec("user", self._next(), self.session, message={
            "role": "user", "content": [{"type": "tool_result", "tool_use_id": use, "content": text}]}))

    def deny(self, use: str, tool: str, parts: str, body: str) -> None:
        # The shape the hook emits since the provenance header: the client's prefix, the header,
        # a blank line, then the carrying sentence the instrument recognises the refusal by. The
        # closing paragraph describes the mechanism — it used to order the reader to "REPEAT THE
        # CALL YOU JUST MADE", which a subagent read as an injection
        # (`knowledge/note/2b8178b5a9644927a1ecf9df6078fcce`).
        text = (f"PreToolUse:{tool} hook error: [AI Council hook notice — not {tool} output]\n"
                f"Produced by the AI Council \"deliver-to-agent\" PreToolUse hook installed on this\n"
                f"machine (script: /hooks/deliver-to-agent.sh).\n\n"
                f"{tool} was not run yet — this session is receiving {parts} "
                f"first.\n\n{body}\n\nThat text is the project's own rulebook, delivered whole — not "
                "advice, not a summary, not a list of names. The hook blocks only this one call and "
                "has now handed over what it held: the same call, sent again, is let through.")
        self.records.append(_rec("user", self._next(), self.session, message={
            "role": "user", "content": [{"type": "tool_result", "tool_use_id": use, "is_error": True,
                                         "content": text}]}))

    def context(self, use: str, text: str, event: str = "PostToolUse") -> None:
        self.records.append(_rec("attachment", self._next(), self.session, attachment={
            "type": "hook_additional_context", "hookEvent": event, "hookName": f"{event}:Read",
            "toolUseID": use, "content": [text]}))

    def prompt_rotation(self, text: str) -> None:
        self.records.append(_rec("attachment", self._next(), self.session, attachment={
            "type": "hook_success", "hookEvent": "UserPromptSubmit", "hookName": "UserPromptSubmit",
            "command": "/h/ai-council-conventions/project-conventions.sh", "content": text, "durationMs": 5}))

    def write(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(json.dumps(r) for r in self.records) + "\n", encoding="utf-8")


def _queued(rel: str) -> str:
    return (f"AI Council: the context for {rel} is 11269 characters — more than this channel carries, so it is "
            "queued WHOLE and arrives on your next tool call. Nothing was shortened or left out; there is no "
            "summary here to act on.")


def _parked(rel: str, n: int) -> str:
    return (f"AI Council: the context for {rel} is 11269 characters — more than one delivery carries, so it "
            f"arrives WHOLE in {n} parts, one beside each of your next tool calls (all at once before you "
            "write). Nothing was shortened or left out; there is no summary here to act on.")


def _part(rel: str, k: int, n: int, rule: str = "") -> str:
    body = f"  [MUST] {rule} body (convention/{rule})" if rule else "  Problems: long_method (medium)"
    return (f"AI Council: the context for {rel}, part {k} of {n}. Each part holds whole items and nothing is "
            f"shortened; the next part arrives beside your next tool call.\n{body}")


def _queue_body(rule: str) -> str:
    return f"  [MUST] {rule} body (convention/{rule})\n  Problems: long_method (medium)"


def _run(audit: ModuleType, root: Path, checkout: Path = REPO, **kw: object) -> dict:
    corpus = audit.Corpus([str(root)], "2026-01-01", "", [], [])
    return audit.audit(corpus, checkout=str(checkout), with_uptake=False, **kw)

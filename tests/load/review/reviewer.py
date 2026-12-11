"""A stand-in for the Anthropic Messages API that answers the review road the way a reviewer does.

    uv run python -m tests.load.review serve-reviewer --port-file <file>

The review load run (ADR-169) drives a real review on the stand end to end with the host worker's
real `claude -p` pointed here through ``ANTHROPIC_BASE_URL``. What a model DECIDES is not under
test there; what crosses every wall is. So each answer is one the product reads exactly as it
reads a real reviewer's:

* a REVIEW call — the CLI's structured-output tool, its schema asking for ``findings`` and
  ``examined`` — is answered with that tool call: every listed file declared reviewed, and
  `MAX_FINDINGS` findings, each quoting an added line of its own file's diff verbatim so the
  placement places it, sized so the worker's envelope weighs ten times the heaviest answer ever
  measured (`REVIEW_REPLY_BYTES` x `HEADROOM`) — the load the answer's walls are built for;
* a SECOND-PASS call — the schema asking for ``refuted`` — refutes nothing;
* both name, as the answering model, the model the request asked for (ADR-166).

**What it does NOT do.** Answer anything else: another host job that runs while the worker points
here is refused with an API error naming this stand-in, so no job stores an invented answer. It
judges nothing — every finding is a placeholder on a real line. And it records no header and no
body: a credential arrives in a header, and a stand-in that wrote them down would be one leak away
from filing the machine's sign-in into a scratch directory.
"""

from __future__ import annotations

import json
import re
import threading
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from ai_council_shared.agent_job_contract import (
    REVIEW_EXAMINED_FIELDS,
    REVIEW_EXAMINED_KEY,
    REVIEW_FINDING_FIELDS,
    REVIEW_FINDINGS_KEY,
    SECOND_PASS_REFUTED_KEY,
    ReviewVerdict,
    review_answer_wire_bytes,
    wrap_review_answer,
)
from review_service.domain.reply import MAX_FINDINGS

from tests.scale_profile import HEADROOM, REVIEW_REPLY_BYTES

#: What one review answer should weigh on the wire once the worker has wrapped it.
TARGET_ANSWER_BYTES = REVIEW_REPLY_BYTES * HEADROOM

_CALL_ID = "toolu_review_load_answer"
_FILES = re.compile(r"^Files:\n((?:  - .+\n?)+)", re.MULTILINE)
_DIFF_FILE = re.compile(r"^--- (.+) ---$", re.MULTILINE)
_SEVERITIES = ("high", "medium", "low")
_TITLE = "Обработчик обращается к репозиторию напрямую"
_COMMENT = (
    "Обработчик строит запрос к хранилищу сам, минуя порт репозитория; "
    "так слой сервиса узнаёт о схеме данных, и её смена ломает его без предупреждения. "
)


@dataclass(frozen=True)
class ToolCall:
    """Answer with one call of the request's structured-output tool."""

    tool: str
    value: dict[str, Any]
    model: str
    call_id: str = _CALL_ID


@dataclass(frozen=True)
class EndTurn:
    """The structured answer was given; close the turn."""

    model: str


@dataclass(frozen=True)
class Refusal:
    """Not a call this stand-in answers."""

    message: str


def _text(message: dict[str, Any]) -> str:
    content = message.get("content")
    if isinstance(content, str):
        return content
    return "\n".join(
        block.get("text", "") for block in content or []
        if isinstance(block, dict) and block.get("type") == "text"
    )


def _answered(messages: list[dict[str, Any]]) -> bool:
    for message in messages:
        content = message.get("content")
        if message.get("role") != "user" or not isinstance(content, list):
            continue
        if any(
            isinstance(block, dict) and block.get("type") == "tool_result"
            and block.get("tool_use_id") == _CALL_ID
            for block in content
        ):
            return True
    return False


def _structured_tool(tools: list[dict[str, Any]]) -> tuple[str, str] | None:
    """(tool name, what it asks for) — "review", "second_pass" or "" for a schema not ours."""
    for tool in tools:
        wanted = set((tool.get("input_schema") or {}).get("properties") or {})
        if {REVIEW_FINDINGS_KEY, REVIEW_EXAMINED_KEY} <= wanted:
            return tool["name"], "review"
        if SECOND_PASS_REFUTED_KEY in wanted:
            return tool["name"], "second_pass"
    return None


def _files_and_added(prompt: str) -> tuple[list[str], dict[str, list[str]]]:
    listed = _FILES.search(prompt)
    paths = [
        line.removeprefix("  - ").rsplit(" (", 1)[0]
        for line in (listed.group(1).splitlines() if listed else [])
    ]
    diff = prompt.split("\n\nDiff:\n", 1)[1] if "\n\nDiff:\n" in prompt else ""
    parts = _DIFF_FILE.split(diff)
    added: dict[str, list[str]] = {}
    for path, block in zip(parts[1::2], parts[2::2], strict=False):
        added[path] = [
            line[1:] for line in block.splitlines()
            if line.startswith("+") and not line.startswith("+++") and line[1:].strip()
        ]
    return paths, added


def _review(prompt: str, model: str) -> dict[str, Any]:
    paths, added = _files_and_added(prompt)
    wanted = [p for p in paths if added.get(p)]
    findings: list[dict[str, Any]] = []
    for n in range(MAX_FINDINGS if wanted else 0):
        path = wanted[n % len(wanted)]
        lines = added[path]
        findings.append({
            REVIEW_FINDING_FIELDS["title"]: _TITLE,
            REVIEW_FINDING_FIELDS["file_path"]: path,
            REVIEW_FINDING_FIELDS["fragment"]: lines[(n // len(wanted)) % len(lines)],
            REVIEW_FINDING_FIELDS["comment"]: "",
            REVIEW_FINDING_FIELDS["category"]: "architecture",
            REVIEW_FINDING_FIELDS["severity"]: _SEVERITIES[n % len(_SEVERITIES)],
            REVIEW_FINDING_FIELDS["suggestion"]: "Вынести запрос за порт репозитория.",
            REVIEW_FINDING_FIELDS["reasoning"]: "The load run's placeholder: no code was judged.",
        })
    value: dict[str, Any] = {
        REVIEW_FINDINGS_KEY: findings,
        REVIEW_EXAMINED_KEY: [
            {REVIEW_EXAMINED_FIELDS["file_path"]: p,
             REVIEW_EXAMINED_FIELDS["verdict"]: ReviewVerdict.REVIEWED.value}
            for p in paths
        ],
    }
    if findings:
        _fill_to_target(value, model)
    return value


def _weight(value: dict[str, Any], model: str) -> int:
    reply = json.dumps(value, ensure_ascii=False)
    return review_answer_wire_bytes(wrap_review_answer(reply, [model], rules_read=0))


def _fill_to_target(value: dict[str, Any], model: str) -> None:
    """Grow the comments until the wrapped answer weighs `TARGET_ANSWER_BYTES`.

    Weighed with the worker's own measure rather than estimated: a Cyrillic letter is escaped
    twice on the way (the envelope, then Temporal's JSON), and a guessed factor would miss.
    """
    findings = value[REVIEW_FINDINGS_KEY]
    key = REVIEW_FINDING_FIELDS["comment"]
    empty = _weight(value, model)
    probe = 200
    for finding in findings:
        finding[key] = _COMMENT * (probe // len(_COMMENT) + 1)
        finding[key] = finding[key][:probe]
    per_char = (_weight(value, model) - empty) / (probe * len(findings))
    chars = max(0, int((TARGET_ANSWER_BYTES - empty) / per_char / len(findings)))
    for finding in findings:
        finding[key] = (_COMMENT * (chars // len(_COMMENT) + 1))[:chars]


def answer(body: dict[str, Any]) -> ToolCall | EndTurn | Refusal:
    """What this stand-in answers to one Messages API request."""
    model = str(body.get("model") or "")
    messages = body.get("messages") or []
    structured = _structured_tool(body.get("tools") or [])
    if structured is None:
        return Refusal(
            "the review load stand-in answers review and second-pass calls only; this request "
            "asked for neither, so no answer was invented for it"
        )
    tool, kind = structured
    if _answered(messages):
        return EndTurn(model=model)
    if kind == "second_pass":
        return ToolCall(tool=tool, value={SECOND_PASS_REFUTED_KEY: []}, model=model)
    prompt = next((_text(m) for m in messages if m.get("role") == "user"), "")
    return ToolCall(tool=tool, value=_review(prompt, model), model=model)


def _stream(model: str, blocks: list[dict[str, Any]], stop_reason: str) -> bytes:
    message = {"id": "msg_review_load", "type": "message", "role": "assistant", "model": model,
               "content": [], "stop_reason": None, "stop_sequence": None,
               "usage": {"input_tokens": 1, "output_tokens": 1}}
    events: list[tuple[str, dict[str, Any]]] = [
        ("message_start", {"type": "message_start", "message": message}),
    ]
    for index, block in enumerate(blocks):
        if block["type"] == "text":
            start: dict[str, Any] = {"type": "text", "text": ""}
            delta: dict[str, Any] = {"type": "text_delta", "text": block["text"]}
        else:
            start = {"type": "tool_use", "id": block["id"], "name": block["name"], "input": {}}
            delta = {"type": "input_json_delta",
                     "partial_json": json.dumps(block["input"], ensure_ascii=False)}
        events += [
            ("content_block_start",
             {"type": "content_block_start", "index": index, "content_block": start}),
            ("content_block_delta", {"type": "content_block_delta", "index": index, "delta": delta}),
            ("content_block_stop", {"type": "content_block_stop", "index": index}),
        ]
    events += [
        ("message_delta", {"type": "message_delta",
                           "delta": {"stop_reason": stop_reason, "stop_sequence": None},
                           "usage": {"output_tokens": 1}}),
        ("message_stop", {"type": "message_stop"}),
    ]
    return b"".join(
        f"event: {name}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n".encode()
        for name, data in events
    )


@dataclass
class Tally:
    """What the stand-in answered, for the run's report."""

    reviews: int = 0
    second_passes: int = 0
    ended: int = 0
    refused: int = 0
    lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def line(self) -> str:
        return (f"reviews={self.reviews} second_passes={self.second_passes} "
                f"turns_ended={self.ended} refused={self.refused}")


def _handler(tally: Tally) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:  # noqa: A002 - the base's name
            return

        def _send(self, status: int, content_type: str, data: bytes) -> None:
            self.send_response(status)
            self.send_header("content-type", content_type)
            self.send_header("content-length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_POST(self) -> None:
            raw = self.rfile.read(int(self.headers.get("content-length") or 0))
            if "count_tokens" in self.path:
                self._send(200, "application/json", b'{"input_tokens": 1}')
                return
            try:
                body = json.loads(raw)
            except ValueError:
                body = {}
            reply = answer(body if isinstance(body, dict) else {})
            with tally.lock:
                if isinstance(reply, Refusal):
                    tally.refused += 1
                elif isinstance(reply, EndTurn):
                    tally.ended += 1
                elif SECOND_PASS_REFUTED_KEY in reply.value:
                    tally.second_passes += 1
                else:
                    tally.reviews += 1
            if isinstance(reply, Refusal):
                self._send(400, "application/json", json.dumps({
                    "type": "error",
                    "error": {"type": "invalid_request_error", "message": reply.message},
                }).encode())
                return
            if isinstance(reply, EndTurn):
                blocks: list[dict[str, Any]] = [{"type": "text", "text": "Done."}]
                stop, model = "end_turn", reply.model
            else:
                blocks = [{"type": "tool_use", "id": reply.call_id, "name": reply.tool,
                           "input": reply.value}]
                stop, model = "tool_use", reply.model
            self._send(200, "text/event-stream", _stream(model, blocks, stop))

        def do_GET(self) -> None:
            self._send(404, "application/json", b"{}")

    return Handler


def serve(port_file: Path, *, tally_file: Path | None = None) -> None:
    """Listen on 127.0.0.1, write the port to *port_file*, and answer until killed."""
    tally = Tally()
    server = ThreadingHTTPServer(("127.0.0.1", 0), _handler(tally))
    port_file.write_text(str(server.server_address[1]), encoding="utf-8")

    def report() -> None:
        while True:
            threading.Event().wait(10)
            if tally_file is not None:
                tally_file.write_text(tally.line() + "\n", encoding="utf-8")

    threading.Thread(target=report, daemon=True).start()
    server.serve_forever()

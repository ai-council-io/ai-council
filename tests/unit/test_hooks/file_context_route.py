"""The file-context route as mcp-server answers it, for the stand-ins of hook tests (HK-1.2).

The Read and edit hook does not render what it delivers about a file: the context hook
(`council-hooks context`) POSTs the reader's window to `<AI_COUNCIL_MCP_URL>/hooks/file-context?<its
context-for-path query>` and keeps what comes back. A stand-in that answered with a text of its own
would test the author's belief about the renderer, so every stand-in here answers with the REAL
renderer of mcp-server, run on the `context-for-path` answer the stand-in serves
(`a-fixture-standing-in-for-another-component-s-output-is-checked-against-that-output`).

Two shapes, one answer: `answer()` for a stand-in HTTP server, `curl_arm()` for a stand-in `curl`
script (the arm runs this file as a program on the body the hook posted). `rendered()` is the same
render for a test that drives the renderer directly, with the hook's files laid out as the hook
lays them out. The person's limits come as in `rules_route.served_limits`.
"""

from __future__ import annotations

import dataclasses
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import uuid
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlsplit

from mcp_server.hook_delivery import file_context
from mcp_server.hook_delivery.file_context import (
    FileContextRender,
    FileContextRequest,
    PersonLimits,
    ReaderWindow,
    ReportAddress,
    render_file_context,
    request_from_wire,
    under_limits,
)
from mcp_server.hook_delivery.person_limits import NO_LIMITS, DeliveryLimits, account_from_wire

try:
    from tests.unit.test_hooks.rules_route import served_limits
except ModuleNotFoundError:  # run as a program by a stand-in curl: only this directory is on the path
    from rules_route import served_limits  # type: ignore[no-redef]

ROUTE = "/mcp/hooks/file-context"


def is_file_context_route(path: str) -> bool:
    return urlsplit(path).path.endswith(ROUTE)


def render_answer(
    ctx: object, body: object, query: str, limits: DeliveryLimits = NO_LIMITS,
) -> dict[str, object]:
    """What the route answers to ``body`` on ``query`` when the gateway serves ``ctx`` and the
    person's ``limits``.

    The report names the session the query names and the project the body names, as the route
    does once it has resolved the project (the hooks send its id).
    """
    project, request = request_from_wire(body)
    spent = account_from_wire(body if isinstance(body, dict) else {}).spent
    session = dict(parse_qsl(query, keep_blank_values=True)).get("session_id", "")
    served = ctx if isinstance(ctx, dict) else {}
    return under_limits(request, limits, spent).answer(served, ReportAddress(session_id=session, project_id=project))


@dataclasses.dataclass(frozen=True)
class Laid:
    """A render as the hook lays it out: the text, and the four files it commits or parks with it."""

    text: str
    conventions: str
    knowledge: str
    receipt: str
    report: dict[str, Any] | None


def laid_out(render: FileContextRender) -> Laid:
    """The files the context hook writes from this render (`council-hooks/src/ledger.rs`), as their
    contents."""
    if not render.text:
        return Laid(text="", conventions="", knowledge="", receipt="", report=None)
    return Laid(
        text=render.text,
        conventions="".join(f"{key} pending\n" for key in render.convention_keys),
        knowledge="".join(f"{fqn} {key}\n" if key else f"{fqn}\n" for fqn, key in render.shown),
        receipt=render.receipt,
        report=render.report,
    )


def rendered(ctx: dict[str, Any], request: FileContextRequest | None = None) -> Laid:
    """The renderer driven directly, its accounts laid out as the hook keeps them."""
    return laid_out(render_file_context(ctx, request or FileContextRequest()))


def window_of(window_dir: Path) -> ReaderWindow:
    """What the context hook sends mcp-server for the reader window kept in ``window_dir`` — built by
    the hook itself, not restated here.

    The directory's files are laid out as the window of a session of their own, under a state root
    of their own, and the real hook (`council-hooks context`) reads a file in a project it knows
    without the network, against a stand-in render route that keeps the body it was sent."""
    from tests.council_hooks_program import program  # noqa: PLC0415 — not on the path when run as a program
    from tests.unit.test_hooks.context_program import RenderRoute, render  # noqa: PLC0415
    from tests.unit.test_hooks.program_place import place  # noqa: PLC0415

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        tree = root / "reader"
        tree.mkdir()
        (tree / "x.py").write_text("x = 1\n", encoding="utf-8")
        session = f"window-of-{uuid.uuid4().hex}"
        env = {
            **os.environ, "HOME": str(root), "AI_COUNCIL_STATE_ROOT": str(root / "state"),
            "AI_COUNCIL_HOOKS_ROOT": str(root / "hooks-root"), "AI_COUNCIL_HOOK_LOG_FILE": str(root / "hooks.log"),
            "CLAUDE_PROJECT_DIR": str(tree), "AI_COUNCIL_PROJECT_NAME": tree.name, "AI_COUNCIL_TOKEN": "tok",
            "AI_COUNCIL_RETRIES": "0", "AI_COUNCIL_TELEMETRY_ENABLED": "false",
        }
        shutil.copytree(window_dir, place("window", session, "", env=env), dirs_exist_ok=True)
        place("project-resolution", str(tree), tree.name, env=env).write_text("p", encoding="utf-8")
        route = RenderRoute(render(""))
        try:
            subprocess.run(  # noqa: S603 — the program built from this tree
                [str(program()), "--agent", "claude-code", "context"],
                input=json.dumps({
                    "hook_event_name": "PreToolUse", "session_id": session, "cwd": str(tree),
                    "tool_name": "Read", "tool_input": {"file_path": str(tree / "x.py")},
                }),
                capture_output=True, text=True, check=False, timeout=60,
                env={**env, "AI_COUNCIL_URL": route.url, "AI_COUNCIL_MCP_URL": f"{route.url}/mcp"},
            )
        finally:
            route.close()
        sent = [body for path, body in zip(route.asked, route.bodies, strict=True) if is_file_context_route(path)]
    assert len(sent) == 1, f"the context hook asked the render route {len(sent)} times for one read"
    _, request = request_from_wire(json.loads(sent[0]))
    assert request.window is not None, "the hook named no window for a window directory"
    return request.window


class Channel:
    """The server's render on one channel, read the way the renderer's own tests read it: the
    channel's ceilings, the tier split priced against what was already spent, the quote's price.
    ``total`` defaults to the channel (a channel the hook names is the whole render's ceiling too)."""

    CLIP_MARK = file_context.CLIP_MARK
    QUOTE_CHARS = file_context.QUOTE_CHARS
    NAMED_MARK = file_context.NAMED_MARK

    def __init__(
        self, budget: int, *, total: int | None = None, knowledge: int | None = None, inline: int | None = None,
    ) -> None:
        default = FileContextRequest()
        self.request = FileContextRequest(
            budget=budget, total=budget if total is None else total, inline=inline,
            knowledge_budget=default.knowledge_budget if knowledge is None else knowledge,
        )
        self.HOOK_DELIVERY_BUDGET_CHARS = self.request.budget
        self.HOOK_TOTAL_BUDGET_CHARS = self.request.total
        self.HOOK_KNOWLEDGE_BUDGET_CHARS = self.request.knowledge_budget

    @staticmethod
    def _quote(body: str) -> str:
        return file_context._quote(body)  # noqa: SLF001

    def _by_tier(self, entries: list[dict[str, Any]], spent: int) -> tuple[list[Any], list[Any], list[Any]]:
        budget = min(self.request.knowledge_budget, self.request.budget - spent)
        return file_context._by_tier(entries, budget)  # noqa: SLF001

    def text(self, ctx: dict[str, Any], **request: Any) -> str:  # noqa: ANN401
        """The render's text with the line end the hook's printed text had, or "" for nothing."""
        out = render_file_context(ctx, dataclasses.replace(self.request, **request)).text
        return out + "\n" if out else ""


class HookRender:
    """The server's render as the context hook asks for it — the wide channel unless named, the inline
    ceiling beside it when named — for a reader whose window lives in ``window``; ``pending``, when
    given, receives the shown-ledger the hook writes from the answer."""

    def __init__(
        self, window: Path, pending: Path | None = None, *, budget: int = 180_000, inline: int | None = None,
    ) -> None:
        self.window, self.pending, self.budget, self.inline = window, pending, budget, inline
        #: The person's limits, as the context hook reads them from Profile → Context delivery.
        self.limits = PersonLimits()
        self.HOOK_KNOWLEDGE_BUDGET_CHARS = FileContextRequest().knowledge_budget

    def laid(self, ctx: dict[str, Any]) -> Laid:
        request = FileContextRequest(budget=self.budget, total=self.budget, inline=self.inline,
                                     limits=self.limits, window=window_of(self.window))
        laid = rendered(ctx, request)
        if self.pending is not None and laid.knowledge:
            self.pending.write_text(laid.knowledge, encoding="utf-8")
        return laid

    def text(self, ctx: dict[str, Any]) -> str:
        return self.laid(ctx).text


def answer(handler: BaseHTTPRequestHandler, ctx: object, limits: DeliveryLimits = NO_LIMITS) -> dict[str, object]:
    """Answer one POST of the route from ``ctx``; returns the body the hook sent."""
    length = int(handler.headers.get("content-length") or 0)
    sent = json.loads(handler.rfile.read(length) or b"{}")
    payload = json.dumps(render_answer(ctx, sent, urlsplit(handler.path).query, limits)).encode()
    handler.send_response(200)
    handler.send_header("Content-Type", "application/json")
    handler.send_header("Content-Length", str(len(payload)))
    handler.end_headers()
    handler.wfile.write(payload)
    return sent


def curl_arm(
    context: Path, *, bodies: Path | None = None, then: str = "code=200", limits: Path | None = None,
) -> str:
    """A `case "$url" in` arm for a stand-in curl: the route, answered from the ``context`` file
    (a `context-for-path` answer; an empty file is the gateway's empty answer) for the person's
    limits the gateway answers from ``limits`` (`rules_route.served_limits`; none: no limits).

    The stand-in must set ``url`` and ``body`` (``rules_route.CURL_ARGS`` does) and copy ``src`` to
    its ``-o`` file. The answer is written beside the context file; ``then`` runs after it. With
    ``bodies``, each posted body is appended there as one JSON line.
    """
    out = context.with_name(context.name + ".answer.json")
    program = f"{shlex.quote(sys.executable)} {shlex.quote(__file__)} {shlex.quote(str(context))}"
    keep = f'{{ cat "$body"; echo; }} >> {shlex.quote(str(bodies))}; ' if bodies else ""
    person = shlex.quote(str(limits) if limits else "")
    return (f'  *hooks/file-context*) {keep}{program} "$body" "$url" {shlex.quote(str(out))} {person}; '
            f'src={shlex.quote(str(out))}; {then} ;;\n')


def _main(context: str, body: str, url: str, out: str, limits: str = "") -> None:
    served = Path(context).read_text(encoding="utf-8")
    ctx = json.loads(served) if served.strip() else {}
    sent = json.loads(Path(body).read_text(encoding="utf-8"))
    person = served_limits(Path(limits) if limits else None)
    Path(out).write_text(json.dumps(render_answer(ctx, sent, urlsplit(url).query, person)), encoding="utf-8")


if __name__ == "__main__":
    _main(*sys.argv[1:6])

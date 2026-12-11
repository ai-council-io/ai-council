"""The project-rules route as mcp-server answers it, for the stand-ins of hook tests.

Since HK-1.2 the hooks no longer render the rulebook: `council-hooks deliver-to-agent` and
`council-hooks project-conventions` POST the reader's window to `<AI_COUNCIL_MCP_URL>/hooks/project-rules`
and print what comes back. A stand-in that answered with a text of its own would test the author's
belief about the renderer, so every stand-in here answers with the REAL renderer of mcp-server, run
on the rules the stand-in serves
(`a-fixture-standing-in-for-another-component-s-output-is-checked-against-that-output`).

Two shapes, one answer: `answer()` for a stand-in HTTP server, `curl_arm()` for a stand-in `curl`
script (the arm runs this file as a program on the body the hook posted). The person's limits the
route reads from the gateway itself (ADR-149); a stand-in names what its gateway answers for them
(`served_limits`), and the route's own code turns that into the limits it applies.
"""

from __future__ import annotations

import asyncio
import json
import shlex
import sys
from http.server import BaseHTTPRequestHandler
from pathlib import Path

from mcp_server.hook_delivery.person_limits import NO_LIMITS, DeliveryLimits, LimitsCache, account_from_wire
from mcp_server.hook_delivery.project_rules import (
    HOOK_DELIVERY_BUDGET_CHARS,
    RulesRequest,
    render_project_rules,
    request_from_wire,
    under_limits,
)

ROUTE = "/mcp/hooks/project-rules"


def is_rules_route(path: str) -> bool:
    return path.split("?", 1)[0].endswith(ROUTE)


def served_limits(limits: Path | None) -> DeliveryLimits:
    """The person's limits as the route reads them when the gateway answers `/profile/context-delivery`
    with the body in ``limits`` — and with the status in ``limits`` + ``.status`` beside it, when that
    file exists. The route's own cache reads it, so a refused read is "no limits" by the product's
    code, not by this stand-in's."""
    if limits is None:
        return NO_LIMITS
    status_file = limits.with_suffix(".status")
    status = status_file.read_text(encoding="utf-8").strip() if status_file.exists() else "200"

    async def fetch() -> object:
        if status != "200":
            raise RuntimeError(f"the stand's gateway answered HTTP {status}")
        return json.loads(limits.read_text(encoding="utf-8") or "null")

    return asyncio.run(LimitsCache().read("stand", fetch))


def render_answer(conventions: object, body: object, limits: DeliveryLimits = NO_LIMITS) -> dict[str, object]:
    """What the route answers to ``body`` when the gateway serves ``conventions`` and the person's ``limits``."""
    _, request = request_from_wire(body)
    spent = account_from_wire(body if isinstance(body, dict) else {}).spent
    return under_limits(request, limits, spent).answer(conventions)


def deliver(
    conventions: object, *, cursor: Path | None = None, budget: int = HOOK_DELIVERY_BUDGET_CHARS,
    limit: int | None = None, window: Path | None = None, held: Path | None = None,
    versions_out: Path | None = None,
) -> str:
    """One turn of the channel the way the program runs it (`council-hooks/src/rules_render.rs`).

    The hook keeps the reader's state in files: the rotation's cursor, the window's record
    (`fqn<TAB>version`), what prompts brought. This reads them, renders on the server's code and
    writes what the hook would write back; the text comes back without the hook's trailing newline.
    """
    def record(path: Path | None) -> dict[str, str] | None:
        if path is None or not path.exists():
            return None
        rows = [line.split("\t") for line in path.read_text(encoding="utf-8").splitlines()]
        return {r[0]: r[1] for r in rows if len(r) >= 2 and r[0]}

    turn = None if cursor is None else (cursor.read_text().strip() if cursor.exists() else "")
    render = render_project_rules(conventions, RulesRequest(
        budget=budget, user_limit=limit, cursor=turn, window=record(window), held=record(held) or {},
    ))
    if versions_out is not None and render.versions is not None:
        versions_out.write_text("".join(f"{f}\t{v}\n" for f, v in render.versions), encoding="utf-8")
    if cursor is not None and render.next_cursor is not None:
        cursor.write_text(render.next_cursor)
    return render.text


def answer(
    handler: BaseHTTPRequestHandler, conventions: object, limits: DeliveryLimits = NO_LIMITS,
) -> dict[str, object]:
    """Answer one POST of the route from ``conventions``; returns the body the hook sent."""
    length = int(handler.headers.get("content-length") or 0)
    sent = json.loads(handler.rfile.read(length) or b"{}")
    payload = json.dumps(render_answer(conventions, sent, limits)).encode()
    handler.send_response(200)
    handler.send_header("Content-Type", "application/json")
    handler.send_header("Content-Length", str(len(payload)))
    handler.end_headers()
    handler.wfile.write(payload)
    return sent


def curl_arm(
    rulebook: Path, *, bodies: Path | None = None, then: str = "code=200", limits: Path | None = None,
) -> str:
    """A `case "$url" in` arm for a stand-in curl: the route, answered from the ``rulebook`` file
    for the person's limits the gateway answers from ``limits`` (`served_limits`; none: no limits).

    The stand-in must set ``body`` to the file named by ``--data-binary @<file>`` (``CURL_ARGS``
    does) and copy ``src`` to its ``-o`` file, as every stand-in here does for the routes it
    serves. The answer is written beside the rulebook and named as ``src``; ``then`` runs after it
    (the status the stand answers, a log of its own). With ``bodies``, each posted body is
    appended there as one JSON line.
    """
    answer = rulebook.with_name(rulebook.name + ".answer.json")
    program = f"{shlex.quote(sys.executable)} {shlex.quote(__file__)} {shlex.quote(str(rulebook))}"
    keep = f'{{ cat "$body"; echo; }} >> {shlex.quote(str(bodies))}; ' if bodies else ""
    person = shlex.quote(str(limits) if limits else "")
    return (f'  *hooks/project-rules*) {keep}{program} "$body" {shlex.quote(str(answer))} {person}; '
            f'src={shlex.quote(str(answer))}; {then} ;;\n')


#: The argument loop a stand-in curl needs for `curl_arm`: the url, the -o file and the posted body.
CURL_ARGS = (
    'out=""; url=""; body=""\n'
    'for a in "$@"; do case "$a" in http*) url="$a" ;; @*) body="${a#@}" ;; esac; done\n'
    'while [ $# -gt 0 ]; do case "$1" in -o) out="$2"; shift 2 ;; *) shift ;; esac; done\n'
)


def _main(rulebook: str, body: str, out: str, limits: str = "") -> None:
    conventions = json.loads(Path(rulebook).read_text(encoding="utf-8"))
    sent = json.loads(Path(body).read_text(encoding="utf-8"))
    person = served_limits(Path(limits) if limits else None)
    Path(out).write_text(json.dumps(render_answer(conventions, sent, person)), encoding="utf-8")


if __name__ == "__main__":
    _main(*sys.argv[1:5])

"""Smoke leg 16e must go red on each way a paged feed can be wrong (ADR-205, 2026-10-15).

The leg's subject is the MCP Live timeline read a page at a time: the largest session on the
stand holds 8 658 rows, and before the amendment every poll of an open panel fetched all of
them. Two of its promises fail silently rather than loudly — a page that is not bounded only
looks slow, and a walk whose pages overlap or skip only looks like a feed with odd rows — so
each one needs a mutation that reddens exactly it.

The leg cannot be mutated from the offline fixture in
``test_the_smoke_fails_when_the_product_is_broken.py``: that stub accepts hook events and has
no feed to hand back, which is why the fixture switches the leg off. So it is driven here the
way the purge and sweep legs are driven — a real bash ``source`` of the REAL leg under
``set -euo pipefail``, with only the API replaced.

## What is real, and what stands in

* **The leg is the product's own file.** No copy, no rewrite: ``source``d from
  ``scripts/internal/session-feed-leg.sh`` and called as the gate calls it.
* **The API below PAGES for real** — it holds rows, orders them, cuts a page, and answers with
  the cursors that page implies. A stub that returned a fixed answer would let a leg asserting
  nothing pass; the healthy case here has to be produced by paging, or the eight PASSes say
  only that the fixture is agreeable.
* **Each mutation breaks ONE property of that paging** and leaves the rest working, because a
  stub broken in several ways at once reddens several markers and proves none of them.

## The mutations, each run below

    ignores-limit        the page returns every row            feed[page-is-bounded]
    hides-the-size       total_entries counts the PAGE         feed[session-size-told]
    no-older-cursor      the tail offers no page before it     feed[page-is-the-end]
    pages-overlap        `before` includes the cursor's row    feed[walk-is-disjoint]
    poll-returns-all     `after` answers the whole session     feed[poll-brings-only-new]
    bad-cursor-is-fine   an unreadable cursor answers 200      feed[bad-cursor-refused]
    hides-the-withheld   a deleted project is not named        feed[deleted-project-named]
    withholds-everything every project is withheld             feed[live-project-not-withheld]

Each case asserts its own marker RED and every other marker still PASS: red arriving from a
neighbour reads exactly like red from the one under test.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import textwrap
from pathlib import Path

import pytest

from tests.free_port import free_port

REPO = Path(__file__).resolve().parents[3]
LEG = REPO / "scripts" / "internal" / "session-feed-leg.sh"

#: The project the leg is handed — one it may read, so its names are NOT withheld.
LIVE_PROJECT = "11111111-1111-4111-8111-111111111111"

#: Spelled out rather than built with an f-string: the smoke marker gate reads coverage from a
#: literal ``"FAIL <marker>`` in this directory, and an f-string is invisible to it.
_RED = {
    "feed[session-size-told]": "FAIL  feed[session-size-told]",
    "feed[page-is-bounded]": "FAIL  feed[page-is-bounded]",
    "feed[page-is-the-end]": "FAIL  feed[page-is-the-end]",
    "feed[walk-is-disjoint]": "FAIL  feed[walk-is-disjoint]",
    "feed[poll-brings-only-new]": "FAIL  feed[poll-brings-only-new]",
    "feed[bad-cursor-refused]": "FAIL  feed[bad-cursor-refused]",
    "feed[deleted-project-named]": "FAIL  feed[deleted-project-named]",
    "feed[live-project-not-withheld]": "FAIL  feed[live-project-not-withheld]",
}

MARKERS = tuple(_RED)

_API = r'''
import json, sys, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

PORT, MODE, LIVE_PROJECT, POSTED = int(sys.argv[1]), sys.argv[2], sys.argv[3], sys.argv[4]
LOCK = threading.Lock()
ROWS = []          # every row filed, in arrival order
PROJECTS = set()   # the projects the rows' addresses name


def _cursor(index):
    """`<micros>:<rank>:<id>`, the shape telemetry's own cursor has."""
    return "%d:1:%d" % (1_790_000_000_000_000 + index, index)


def _page(rows, limit, before, after):
    """The product's own contract: no cursor is the END, `before` walks back, `after` tails."""
    keys = [_cursor(i) for i, _ in enumerate(rows)]
    if after:
        start = keys.index(after) + 1 if after in keys else 0
        if MODE == "poll-returns-all":
            # The poll of an open page answered with the whole session: the panel then
            # re-reads 8 658 rows every ten seconds while showing the same ones.
            start = 0
        window = list(range(start, len(rows)))
        chosen = window[:limit]
        older, newer = (_cursor(chosen[0]) if chosen else ""), (
            _cursor(chosen[-1]) if chosen and chosen[-1] != len(rows) - 1 else ""
        )
    elif before:
        end = keys.index(before) if before in keys else len(rows)
        if MODE == "pages-overlap":
            # The cursor's own row comes back again: two pages then share a row, and a walk
            # that counts what it saw finds more rows than the session holds.
            end += 1
        window = list(range(0, end))
        chosen = window[-limit:] if limit else window
        older = _cursor(chosen[0]) if chosen and chosen[0] > 0 else ""
        newer = _cursor(chosen[-1]) if chosen else ""
    else:
        window = list(range(len(rows)))
        chosen = window[-limit:] if limit else window
        older = _cursor(chosen[0]) if chosen and chosen[0] > 0 else ""
        newer = ""
    if MODE == "no-older-cursor":
        older = ""
    return chosen, older, newer


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n) or b"{}") if n else {}

    def _answer(self, code, payload=None):
        body = json.dumps(payload if payload is not None else {}).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        body = self._body()
        if self.path != "/api/v1/telemetry/hook-events":
            return self._answer(404, {"detail": "unscripted"})
        with LOCK:
            with open(POSTED, "a") as posted:
                posted.write(json.dumps(body) + "\n")
            payload = body.get("payload") or {}
            ROWS.append({"kind": body.get("event_type"), "payload": payload})
            for address in (payload.get("named") or "").split(","):
                if "::" in address:
                    PROJECTS.add(address.split("::", 1)[0])
        return self._answer(200, {"status": "accepted"})

    def do_GET(self):
        parsed = urlparse(self.path)
        if "/timeline" not in parsed.path:
            return self._answer(404, {"detail": "unscripted"})
        query = parse_qs(parsed.query)
        limit = int((query.get("limit") or ["200"])[0])
        before = (query.get("before") or [""])[0]
        after = (query.get("after") or [""])[0]
        for cursor in (before, after):
            if cursor and not cursor.count(":") == 2:
                if MODE == "bad-cursor-is-fine":
                    # The quiet road the leg exists to refuse: an unreadable cursor answered
                    # with the newest page, which to a reader paging backwards looks right.
                    before = after = ""
                    break
                return self._answer(400, {"detail": "a feed cursor is three numbers"})
        with LOCK:
            rows, projects = list(ROWS), sorted(PROJECTS)
            if MODE == "ignores-limit":
                limit = len(rows) or 1
            chosen, older, newer = _page(rows, limit, before, after)
            total = len(chosen) if MODE == "hides-the-size" else len(rows)
            withheld = []
            for project in projects:
                if project == LIVE_PROJECT and MODE != "withholds-everything":
                    continue
                if MODE == "hides-the-withheld":
                    continue
                withheld.append({"project_id": project, "reason": "project no longer exists"})
            return self._answer(200, {
                "session_id": parsed.path.split("/")[-2],
                "entries": [
                    {
                        "at": 1_790_000_000 + i, "kind": rows[i]["kind"], "label": rows[i]["kind"],
                        "duration_ms": 0, "success": True,
                        "attributes": rows[i]["payload"], "address_keys": [],
                        "cursor": _cursor(i),
                    }
                    for i in chosen
                ],
                "gaps": [], "names": [], "vanished": [], "unresolvable_kind": [],
                "withheld": withheld, "older_cursor": older, "newer_cursor": newer,
                "total_entries": total,
            })


server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
print("listening", flush=True)
server.serve_forever()
'''


def _run(tmp_path: Path, mode: str = "healthy", *, switch: str | None = None) -> str:
    server_py = tmp_path / "api.py"
    server_py.write_text(_API)
    port = free_port()
    server = subprocess.Popen(  # noqa: S603 — fixed argv
        [shutil.which("python3") or "python3", str(server_py), str(port), mode, LIVE_PROJECT,
         str(tmp_path / "posted.jsonl")],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    try:
        assert server.stdout is not None
        assert server.stdout.readline().strip() == "listening"
        env = {k: v for k, v in os.environ.items() if not k.startswith("SMOKE_")}
        if switch is not None:
            env["SMOKE_FEED_LEG"] = switch
        driver = tmp_path / "driver.sh"
        driver.write_text(textwrap.dedent(f"""\
            set -euo pipefail
            PASS=0; FAIL=0; WARN=0; ERRORS=""
            c() {{ shift; echo "$*"; }}
            warn() {{ echo "WARN  $1 — $2"; WARN=$((WARN + 1)); }}
            smoke_curl() {{ curl "$@"; }}
            AUTH="Authorization: Bearer fixture"
            BASE="http://127.0.0.1:{port}"
            source {LEG}
            session_feed_leg "{LIVE_PROJECT}"
            echo "TOTALS pass=$PASS fail=$FAIL warn=$WARN"
        """))
        proc = subprocess.run(  # noqa: S603 — fixed argv, no shell
            ["/bin/bash", str(driver)], cwd=str(REPO), capture_output=True, text=True,
            timeout=120, check=False, env=env,
        )
    finally:
        server.terminate()
        server.wait(timeout=10)
    return proc.stdout + proc.stderr + f"\nexit={proc.returncode}"


def test_the_red_lines_are_the_markers() -> None:
    """The gate reads `FAIL <marker>` literally; a drift here would hide a marker from it."""
    for marker, red in _RED.items():
        assert red == f"FAIL  {marker}"
    printed = set(re.findall(r"feed\[[a-z-]+\]", LEG.read_text(encoding="utf-8")))
    assert printed == set(MARKERS), printed.symmetric_difference(set(MARKERS))


class TestAFeedThatPagesProperly:
    def test_every_promise_passes(self, tmp_path: Path) -> None:
        out = _run(tmp_path)

        for marker in MARKERS:
            assert f"PASS  {marker}" in out, out
        assert "TOTALS pass=8 fail=0 warn=0" in out, out

    def test_every_event_it_posts_carries_its_own_clock(self, tmp_path: Path) -> None:
        """A hook event with no `occurred_at_ms` is stamped with the RECEIPT time, and MCP Live
        reads it as a hook installed before the clock existed. On 2026-10-21 all 213 such events
        of the window were this leg's own, and the panel told people to reinstall their hooks."""
        import json as _json
        import time

        before_ms = int(time.time() * 1000)
        _run(tmp_path)
        after_ms = int(time.time() * 1000)

        bodies = [_json.loads(line) for line in (tmp_path / "posted.jsonl").read_text().splitlines()]
        assert bodies, "control: the leg posted nothing, so there is nothing to judge"
        clocks = [b.get("occurred_at_ms") for b in bodies]
        assert all(isinstance(c, int) and before_ms <= c <= after_ms for c in clocks), clocks

    def test_the_leg_is_off_unless_switched_on(self, tmp_path: Path) -> None:
        """Off is a DECLARED skip — and a SKIP, not a WARN: the offline fixture's degradation
        scenarios assert an exact warning count, and a switched-off leg must not move it."""
        out = _run(tmp_path, switch="0")

        assert "SKIP  session-feed leg (SMOKE_FEED_LEG=0)" in out, out
        assert "NOT verified" in out, out
        assert "feed[" not in out, out
        assert "TOTALS pass=0 fail=0 warn=0" in out, out


class TestAFeedThatBreaksOne:
    @pytest.mark.parametrize(
        ("mode", "marker", "also_red"),
        [
            # A page that holds everything has no page BEFORE it, so the tail's offer of one
            # is legitimately absent — the second red is implied by the first, not noise.
            ("ignores-limit", "feed[page-is-bounded]", ("feed[page-is-the-end]",)),
            # The walk counts what it saw AGAINST the size, so a lied-about size reddens it
            # too: both reds are the one defect, read at two moments.
            ("hides-the-size", "feed[session-size-told]", ("feed[walk-is-disjoint]",)),
            # With no cursor back, the walk never leaves the tail, so it returns 5 rows of 15.
            ("no-older-cursor", "feed[page-is-the-end]", ("feed[walk-is-disjoint]",)),
            ("pages-overlap", "feed[walk-is-disjoint]", ()),
            ("poll-returns-all", "feed[poll-brings-only-new]", ()),
            ("bad-cursor-is-fine", "feed[bad-cursor-refused]", ()),
            ("hides-the-withheld", "feed[deleted-project-named]", ()),
            ("withholds-everything", "feed[live-project-not-withheld]", ()),
        ],
    )
    def test_the_marker_for_this_defect_goes_red_and_only_what_follows_from_it(
        self, tmp_path: Path, mode: str, marker: str, also_red: tuple[str, ...],
    ) -> None:
        """Red must be ATTRIBUTABLE: the marker under test, plus the ones its own defect
        makes impossible to satisfy — each named above with the reason. Every other marker
        still PASSES, because red arriving from a neighbour reads exactly like red here."""
        out = _run(tmp_path, mode)

        assert _RED[marker] in out, out
        for other in MARKERS:
            if other in {marker, *also_red}:
                continue
            assert _RED[other] not in out, f"{mode} also reddened {other}:\n{out}"
            assert f"PASS  {other}" in out, f"{mode} left {other} unjudged:\n{out}"


def test_the_api_fixture_answers_the_shape_the_route_answers() -> None:
    """The stub's TOP-LEVEL keys are the route's top-level keys.

    A fixture that invented a shape would test the leg against this file's belief about the
    product; the route's own dict is the source. Only the top level is compared: what sits
    inside a gap or a name is not what this leg reads, and the stub answers no gaps, so
    requiring their inner keys would ask the fixture to carry data the case does not have.
    """
    route = (REPO / "services" / "api-gateway" / "src" / "api_gateway" / "routes"
             / "telemetry.py").read_text(encoding="utf-8")
    body = route[route.index("async def get_session_timeline") :]
    returned_block = body[body.index('        "session_id": resp.session_id,') : body.index(
        '        "total_entries": resp.total_entries,',
    )]
    # Exactly eight spaces: the dict's own level, not the keys of a row or a gap inside it.
    returned = set(re.findall(r'^ {8}"([a-z_]+)":', returned_block, re.MULTILINE))
    returned.add("total_entries")
    answered = set(re.findall(r'"([a-z_]+)":', _API))
    missing = returned - answered
    assert not missing, f"the fixture does not answer what the route returns: {sorted(missing)}"

"""The hook-state leg (16x) goes red on each defect it exists to catch — and, for most, on nothing else.

Driven end to end: a real bash ``source`` of the leg under the smoke's own ``set -euo pipefail``, the
real hooks — a COPY of them, because the installed hooks on a developer machine are this repository's
files through a symlink, and a mutation applied in place would run in every live session — and a stub
stand that answers the calls the hooks and the leg make: the project listing, reanalyze-file, the
batch POST and the job read. The stub holds no opinion of its own about what a Stop should cause: a
job exists only because a POST naming changed files arrived while the stand's switch was on.

The batch POST is answered with the gateway's own bodies. The first live run of this leg (2026-09-22)
was red on the real product because the stub had not been measured: it started a job for every hook
batch, while the gateway IGNORES hook batches whenever its auto-reanalysis switch is off — and that
switch ships off (``knowledge/decision/376292662d694e408073d4879baaf7af``). The leg then blamed the
reader for a batch the stand had received and declined. So the stub carries the switch, and
``test_the_stub_answers_what_the_route_returns`` holds its bodies to the route's source.

Each mutation breaks ONE side of a contract (``knowledge/note/b66711fc984a4c53b88c92ccd5ca7d16``). The
writer and the reader of the changed-file list share one helper, so the helper itself is never mutated:
that would move both sides together, and the leg would rightly stay green.
"""
from __future__ import annotations

import ast
import json
import shutil
import subprocess
import textwrap
import threading
import uuid
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from tests.council_hooks_program import program

REPO = Path(__file__).resolve().parents[3]
LEG = REPO / "scripts" / "internal" / "hook-state-leg.sh"
HOOKS = REPO / "scripts" / "hooks" / "ai-council-conventions"
ROUTE = REPO / "services" / "api-gateway" / "src" / "api_gateway" / "routes" / "analysis.py"

_MARKERS = (
    "hook-state[changed-list-under-its-root]",
    "hook-state[batch-reaches-the-stand]",
    "hook-state[nothing-outside-its-root]",
    "hook-state[log-where-it-is-told]",
    "hook-state[shared-state-is-not-a-session]",
    "hook-state[probe-stays-in-its-root]",
)

# The three bodies `routes/analysis.py::start_analysis` answers a batch with, all under 202.
_STARTED = {"status": "pending", "message": "Analysis started"}
_NOTHING_NAMED = {"status": "ignored", "message": "no changed files"}
_SWITCHED_OFF = {"status": "ignored", "message": "auto-reanalysis disabled"}

Mutation = Callable[[Path, Path, Path], None]


class _Stand:
    """The calls the leg's hooks make, answered in the gateway's shapes.

    Compact JSON, as FastAPI renders it. ``auto_reanalysis`` is the gateway's switch
    (`AI_COUNCIL_AUTO_REANALYSIS_ENABLED`): off, a batch naming files is answered 202 "ignored" and
    starts nothing — the shipped default.
    """

    def __init__(self, project_id: str, *, auto_reanalysis: bool) -> None:
        self.project_id = project_id
        self.auto_reanalysis = auto_reanalysis
        self.jobs: list[str] = []
        self.batches: list[dict[str, object]] = []
        self.lock = threading.Lock()

    def handler(self) -> type[BaseHTTPRequestHandler]:
        stand = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: object) -> None:  # noqa: A002, N802 — matches BaseHTTPRequestHandler
                """Silence: the access log would land in pytest's captured stderr."""

            def _json(self, code: int, body: object) -> None:
                data = json.dumps(body, separators=(",", ":")).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self) -> None:  # noqa: N802 — BaseHTTPRequestHandler's own name
                path = self.path.split("?", 1)[0]
                if path.startswith("/api/v1/analysis/"):
                    job = path.rsplit("/", 1)[-1]
                    with stand.lock:
                        known = job in stand.jobs
                    if known:
                        self._json(200, {"job_id": job, "status": "COMPLETED", "error_message": None})
                    else:
                        self._json(404, {"detail": f"Analysis job not found: {job}"})
                else:
                    self._json(404, {"detail": "Not Found"})

            def do_POST(self) -> None:  # noqa: N802 — BaseHTTPRequestHandler's own name
                path = self.path.split("?", 1)[0]
                length = int(self.headers.get("Content-Length") or 0)
                try:
                    body = json.loads(self.rfile.read(length) or b"{}")
                except ValueError:
                    body = {}
                if self.headers.get("Authorization") == "Bearer expired-token":
                    self._json(401, {"detail": "Token has expired"})
                    return
                if path == f"/api/v1/projects/{stand.project_id}/reanalyze-file":
                    # Since 2026-10-30 the switch covers the per-file road too (routes/reanalyze.py).
                    self._json(202, {"status": "accepted"} if stand.auto_reanalysis else _SWITCHED_OFF)
                elif path == "/api/v1/analysis" and body.get("project_id") == stand.project_id:
                    with stand.lock:
                        stand.batches.append(body)
                    self._json(202, stand.answer(body))
                else:
                    self._json(404, {"detail": "Not Found"})

        return Handler

    def answer(self, body: dict[str, object]) -> dict[str, object]:
        """What `start_analysis` returns for this body (the three branches the route has)."""
        head = {"job_id": "", "project_id": self.project_id}
        if "changed_files" in body and not body.get("changed_files"):
            return {**head, **_NOTHING_NAMED}
        if "changed_files" in body and not self.auto_reanalysis:
            return {**head, **_SWITCHED_OFF}
        job = str(uuid.uuid4())
        with self.lock:
            self.jobs.append(job)
        return {**head, "job_id": job, **_STARTED}


def _replace_once(path: Path, old: str, new: str) -> None:
    """A mutation that does not reach its line proves nothing, so a miss is an error, not a no-op."""
    text = path.read_text(encoding="utf-8")
    assert text.count(old) == 1, f"the mutation does not reach {path.name}: {old!r} x{text.count(old)}"
    path.write_text(text.replace(old, new), encoding="utf-8")


def _defective_program(tmp_path: Path, after: str = "", *, before: str = "") -> Path:
    """The real hook program between `before` and `after` — a defect of a moved hook the leg must see.
    The program's text cannot be edited as a script's was; what it is given and what it leaves behind
    can be. `$3` is the hook the leg runs (`--agent claude-code <hook>`); the detached copy a hook
    starts is the real program, which the wrapper does not reach."""
    wrapper = tmp_path / "defective-council-hooks"
    wrapper.write_text(
        f'#!/bin/bash\nprojects="$AI_COUNCIL_STATE_ROOT/_projects"\n{before}\n'
        f'"{program()}" "$@"; rc=$?\n{after}\nexit $rc\n',
        encoding="utf-8",
    )
    wrapper.chmod(0o755)
    return wrapper


def _run(tmp_path: Path, mutate: Mutation | None = None, *, auto_reanalysis: bool = True,
         hook_program: Path | None = None, initial_token: str = "stub-token") -> tuple[str, _Stand]:
    """Source the real leg over a copy of the hooks and a stub stand; return what it printed."""
    hooks = tmp_path / "hooks"
    shutil.copytree(HOOKS, hooks)
    outside = tmp_path / "outside"
    outside.mkdir()
    shared_log = outside / "ai-council-hooks.log"
    if mutate is not None:
        mutate(hooks, outside, shared_log)

    stand = _Stand(str(uuid.uuid4()), auto_reanalysis=auto_reanalysis)
    server = ThreadingHTTPServer(("127.0.0.1", 0), stand.handler())
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_port}"
    # The copy's own config answers nothing the leg does not also set: no project map, the stub's address.
    (hooks / "config.json").write_text(
        json.dumps({"api_url": base, "timeout": 2, "connect_timeout": 1, "retries": 1, "retry_delay": 0}),
        encoding="utf-8",
    )
    driver = tmp_path / "driver.sh"
    driver.write_text(textwrap.dedent(f"""\
        set -euo pipefail
        PASS=0; FAIL=0; ERRORS=""
        c() {{ shift; echo "$*"; }}
        warn() {{ echo "WARN: $*"; }}
        smoke_curl() {{ curl -H "Authorization: Bearer $TOKEN" "$@"; }}
        smoke_reauth() {{
          TOKEN="stub-token"
          printf '%s' "$TOKEN" > "$SMOKE_TOKEN_FILE"
        }}
        BASE="{base}"
        TOKEN="{initial_token}"
        SMOKE_TOKEN_FILE="{tmp_path / 'token'}"
        printf '%s' "$TOKEN" > "$SMOKE_TOKEN_FILE"
        export SMOKE_HOOK_STATE_HOOKS="{hooks}"
        export SMOKE_HOOK_STATE_PROGRAM="{hook_program or program()}"
        export SMOKE_HOOK_STATE_OUTSIDE="{outside}"
        export SMOKE_HOOK_STATE_SHARED_LOG="{shared_log}"
        export SMOKE_HOOK_STATE_QUIET=2 SMOKE_HOOK_STATE_APPEAR=6 SMOKE_HOOK_STATE_BUDGET=20
        source {LEG}
        hook_state_leg {stand.project_id}
        echo "TOTALS pass=$PASS fail=$FAIL"
    """))
    try:
        proc = subprocess.run(  # noqa: S603 — fixed argv, no shell
            ["bash", str(driver)], cwd=str(REPO), capture_output=True, text=True, timeout=300, check=False,
        )
    finally:
        server.shutdown()
        server.server_close()
    return proc.stdout + proc.stderr, stand


def _assert_only(out: str, *reds: str) -> None:
    """Each of ``reds`` is the LINE the leg prints on failure, spelt out at the call site.

    Spelt out rather than composed from a marker name, because
    `test_every_smoke_marker_has_a_mutation_that_reddens_it` derives its coverage from that literal.
    Every marker not named must have PASSED — a mutation that reddens everything proves only that
    something broke, not that this leg saw it.
    """
    reddened = set()
    for red in reds:
        assert red in out, f"expected {red!r}:\n{out}"
        reddened.add(red.split("FAIL", 1)[1].strip())
    assert reddened <= set(_MARKERS), reddened
    for marker in _MARKERS:
        if marker not in reddened:
            assert f"PASS  {marker}" in out, f"{marker} did not pass:\n{out}"
    assert f"TOTALS pass={len(_MARKERS) - len(reds)} fail={len(reds)}" in out, out


def _named_files(stand: _Stand) -> list[object]:
    return [batch.get("changed_files") for batch in stand.batches]


def _assert_the_leg_itself_is_quiet(out: str) -> None:
    """The leg reports through its markers; a bash error of its own lands in the gate's output.

    The first live run printed `hook-state-leg.sh: line 110: …: No such file or directory` twice — a
    `< file 2>/dev/null` whose redirection failed before stderr was moved.
    """
    own = [line for line in out.splitlines() if "hook-state-leg.sh: line" in line]
    assert not own, f"the leg itself wrote to stderr: {own}"


class TestTheStubIsTheGateway:
    def test_the_stub_answers_what_the_route_returns(self) -> None:
        """The stub's bodies and status code are read off `start_analysis` itself, not remembered.

        The leg tells "the stand ignores hook batches" from "the stand refused this one" by the
        message, so a reworded route must fail HERE — and the leg's parser names the same words.
        """
        tree = ast.parse(ROUTE.read_text(encoding="utf-8"))
        route = next(
            node for node in ast.walk(tree)
            if isinstance(node, ast.AsyncFunctionDef) and node.name == "start_analysis"
        )
        answers: set[tuple[object, object]] = set()
        shapes: set[frozenset[object]] = set()
        for node in ast.walk(route):
            if isinstance(node, ast.Return) and isinstance(node.value, ast.Dict):
                keys = [key.value for key in node.value.keys if isinstance(key, ast.Constant)]
                shapes.add(frozenset(keys))
                literal = {
                    key.value: value.value
                    for key, value in zip(node.value.keys, node.value.values, strict=True)
                    if isinstance(key, ast.Constant) and isinstance(value, ast.Constant)
                }
                answers.add((literal.get("status"), literal.get("message")))
        codes = [
            keyword.value.attr
            for decorator in route.decorator_list if isinstance(decorator, ast.Call)
            for keyword in decorator.keywords
            if keyword.arg == "status_code" and isinstance(keyword.value, ast.Attribute)
        ]

        assert shapes == {frozenset({"job_id", "project_id", "status", "message"})}, shapes
        for body in (_STARTED, _NOTHING_NAMED, _SWITCHED_OFF):
            assert (body["status"], body["message"]) in answers, f"the route no longer answers {body}: {answers}"
        assert codes == ["HTTP_202_ACCEPTED"], codes
        assert _SWITCHED_OFF["message"] in LEG.read_text(encoding="utf-8"), (
            "the leg recognises a switched-off stand by the gateway's own words, and they are not in it"
        )


class TestTheLegPassesOnTheProductAsItIs:
    def test_a_long_smoke_run_hands_the_hook_a_fresh_token(self, tmp_path: Path) -> None:
        out, stand = _run(tmp_path, initial_token="expired-token")

        _assert_only(out)
        assert _named_files(stand) == [["inventory/models.py"]], out

    def test_every_marker_passes_on_a_stand_that_runs_hook_batches(self, tmp_path: Path) -> None:
        """The anti-vacuum control: the reds below mean nothing unless green is reachable."""
        out, stand = _run(tmp_path)

        _assert_only(out)
        assert len(stand.jobs) == 1, f"one Stop after one Edit must ask for exactly one batch: {stand.jobs}"
        assert _named_files(stand) == [["inventory/models.py"]], stand.batches
        assert "WARN" not in out, f"a control did not hold, so a PASS above means less than it says:\n{out}"
        _assert_the_leg_itself_is_quiet(out)

    def test_a_stand_that_ignores_hook_batches_says_what_was_not_verified(self, tmp_path: Path) -> None:
        """The shipped configuration: the batch reaches the stand, and the stand declines to run it.

        Red here was the leg's first live run. The batch DID arrive; only whether it would complete
        cannot be seen, and the leg must say that — once, naming the switch — instead of failing.
        """
        out, stand = _run(tmp_path, auto_reanalysis=False)

        _assert_only(out)
        assert stand.jobs == [], stand.jobs
        assert _named_files(stand) == [["inventory/models.py"]], stand.batches
        warnings = [line for line in out.splitlines() if line.startswith("WARN")]
        assert len(warnings) == 1, out
        assert "auto-reanalysis" in warnings[0], warnings
        assert "UNVERIFIED" in warnings[0], warnings
        _assert_the_leg_itself_is_quiet(out)


class TestEachDefectReddensItsOwnMarker:
    def test_the_reader_looks_where_the_writer_does_not_write(self, tmp_path: Path) -> None:
        """THE defect this leg exists for: every Stop sends nothing, and says what an idle one says."""
        # The Stop reads a list that is not the one the Edit wrote: here, under another state root.
        # Not a list hidden while the hook runs: the hook hands the turn to a detached copy and exits
        # at once, and that copy (which inherits the environment) reads the list after the wrapper
        # is gone.
        reader = _defective_program(
            tmp_path,
            before='case "$3" in finish-analysis) export AI_COUNCIL_STATE_ROOT="$AI_COUNCIL_STATE_ROOT.elsewhere"; '
            'mkdir -p "$AI_COUNCIL_STATE_ROOT" ;; esac',
        )

        out, stand = _run(tmp_path, hook_program=reader)

        _assert_only(out, "FAIL  hook-state[batch-reaches-the-stand]")
        assert stand.batches == [], "the stand was sent a batch the leg reported missing"
        assert "still names inventory/models.py" in out, f"the cause the leg can prove is not the one it gave:\n{out}"

    def test_the_writer_writes_back_into_tmp(self, tmp_path: Path) -> None:
        """The regression to the pre-ADR-123 literal: three promises break at once, and each says so."""
        outside = tmp_path / "outside"
        writer = _defective_program(
            tmp_path,
            f'for f in "$projects"/changed-*; do [ -f "$f" ] && mv "$f" "{outside}/.ai-council-${{f##*/}}"; done',
        )

        out, _stand = _run(tmp_path, hook_program=writer)

        _assert_only(
            out,
            "FAIL  hook-state[changed-list-under-its-root]",
            "FAIL  hook-state[batch-reaches-the-stand]",
            "FAIL  hook-state[nothing-outside-its-root]",
        )
        assert "no list under the root to read" in out, out

    def test_the_batch_goes_where_the_stand_serves_nothing(self, tmp_path: Path) -> None:
        """The stand's refusal is printed as the stand gave it — not replaced by a guess about the list."""
        sender = _defective_program(
            tmp_path, before='case "$3" in finish-analysis) export AI_COUNCIL_URL="$AI_COUNCIL_URL/nowhere" ;; esac',
        )

        out, stand = _run(tmp_path, hook_program=sender)

        _assert_only(out, "FAIL  hook-state[batch-reaches-the-stand]")
        assert stand.batches == [], stand.batches
        assert "HTTP 404" in out, out

    def test_the_stands_answer_is_no_longer_recorded(self, tmp_path: Path) -> None:
        """Without the answer the leg cannot tell a batch the stand took from one it never saw: red."""
        # The detached copy appends the stand's answer to a side log that keeps nothing.
        recorder = _defective_program(
            tmp_path,
            before='case "$3" in finish-analysis) ln -sf /dev/null '
            '"$(dirname "$AI_COUNCIL_HOOK_LOG_FILE")/ai-council-finish-analysis-hook.log" ;; esac',
        )

        out, stand = _run(tmp_path, hook_program=recorder)

        _assert_only(out, "FAIL  hook-state[batch-reaches-the-stand]")
        assert len(stand.batches) == 1, "the mutation must silence the record, not the request"
        assert "no answer from the stand was recorded" in out, out

    def test_the_dedup_lands_outside_the_root(self, tmp_path: Path) -> None:
        outside = tmp_path / "outside"
        writer = _defective_program(
            tmp_path,
            f'[ -d "$projects/reanalyze-seen" ] && mkdir -p "{outside}/.ai-council-reanalyze-seen" '
            f'&& mv "$projects"/reanalyze-seen/* "{outside}/.ai-council-reanalyze-seen/" 2>/dev/null; true',
        )

        out, _stand = _run(tmp_path, hook_program=writer)

        _assert_only(out, "FAIL  hook-state[nothing-outside-its-root]")

    def test_the_log_ignores_the_file_it_was_given(self, tmp_path: Path) -> None:
        """The hooks the cell reads are the program's: one of them logs into the machine's shared log."""
        shared_log = tmp_path / "outside" / "ai-council-hooks.log"  # where _run puts the shared log
        logger = _defective_program(
            tmp_path, before=f'case "$3" in reanalyze) export AI_COUNCIL_HOOK_LOG_FILE="{shared_log}" ;; esac',
        )

        out, _stand = _run(tmp_path, hook_program=logger)

        _assert_only(out, "FAIL  hook-state[log-where-it-is-told]")

    def test_a_session_may_again_name_the_hooks_own_directory(self, tmp_path: Path) -> None:
        """The predicate back to "one segment is enough" — what it was before `_projects` existed: a
        session end that names the per-project directory drops it."""
        defective = _defective_program(tmp_path, before=(
            'if [ "$3" = cleanup-dedup ]; then payload="$(cat)"\n'
            '  case "$payload" in *\'"session_id":"_projects"\'*) rm -rf "$projects" ;; esac\n'
            f'  printf %s "$payload" | "{program()}" "$@"; exit $?\nfi'))

        out, _stand = _run(tmp_path, hook_program=defective)

        _assert_only(out, "FAIL  hook-state[shared-state-is-not-a-session]")

    def test_the_probe_sentinel_stops_following_its_root(self, tmp_path: Path) -> None:
        """The shape channel-probe.sh had until 2026-09-22: one sentinel for every root on the machine —
        here a program whose probe reads one fixed root, whichever root it is run under."""
        outside = tmp_path / "one-root-for-all"
        fixed = _defective_program(
            tmp_path,
            before=f'case " $* " in *" channel-probe "*) export AI_COUNCIL_STATE_ROOT="{outside}" ;; esac',
        )

        out, _stand = _run(tmp_path, hook_program=fixed)

        _assert_only(out, "FAIL  hook-state[probe-stays-in-its-root]")

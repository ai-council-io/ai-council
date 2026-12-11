"""Run the delivery benchmark: one fresh fixture, one headless `claude -p`, one checked record per run.

Every run starts from a fresh copy of the fixture and writes one line to `runs.ndjson` when it ends,
so the runner can stop at any point and resume by skipping the run ids the file holds.

## The two arms

- `A` — the hooks of this machine deliver the planted context, as they ship. The working copy is
  named after the stand project, which is how the hooks find it.
- `control` — the same task with no Council at all: the working copy's name resolves to no
  project, so no hook delivers anything. It measures whether a task needs its key fact.

Plans recorded before 2026-10-12 also hold arm `B` — the portions of ADR-178 item 1, which a run
forced on. Item 1 was decided A and its arm B removed from the hooks, so `B` can no longer be run;
its records stay, and `compare` still reads them.

## What every arm runs WITHOUT, and why

- No MCP server (`--strict-mcp-config` and an empty config): the key facts then reach the agent by
  ONE road — the rendered file context the arms differ in. With the knowledge base reachable, an
  agent that looked the fact up would take it by a road both arms share, and the comparison would
  measure the lookup.
- No KB gate, no recall, no hook-triggered analysis (`AI_COUNCIL_KB_GATE_ENABLED`,
  `AI_COUNCIL_RECALL_ENABLED`, `AI_COUNCIL_REANALYZE_ENABLED` = false): the gate would refuse every
  read of an agent that has no knowledge tools, recall is a second road for the same entries, and a
  run must not grow the fixture project's graph for the next one.

## What it does NOT do

- Choose the model. The CLI's default on this machine runs, and each record names it (`executor`,
  read from the stream's own `init`), so runs of different models are never pooled unnoticed.
- Keep going through a usage limit: a run that ended on one is not a measurement, so it is not
  recorded; the runner waits and runs it again.
"""

from __future__ import annotations

import contextlib
import dataclasses
import hashlib
import importlib.util
import os
import shutil
import signal
import subprocess
import tarfile
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from types import ModuleType

from ai_council_eval.cli_stream import parse_stream
from ai_council_eval.delivery_bench import fixture, records, tasks

ARMS = ("A", "control")
CONTROL_DIR = "nocouncil-billing"
ALLOWED_TOOLS = "Read,Edit,Write,Grep,Glob,Bash(python3 -m pytest:*),Bash(python3:*),Bash(ls:*)"
REPO = Path(__file__).resolve().parents[5]
HOOKS = REPO / "scripts" / "hooks" / "ai-council-conventions"
#: The hooks' delivery instrument, a tool of the checkout (it does not ship with the hooks).
AUDIT = REPO / "scripts" / "internal" / "delivery_audit.py"
#: The hook program a moved hook runs on (`council-hooks <subcommand>`, HK-2/HK-3): the one named by
#: AI_COUNCIL_HOOK_PROGRAM, else this machine's install beside its hooks.
PROGRAM = Path(os.environ.get("AI_COUNCIL_HOOK_PROGRAM")
               or Path.home() / ".claude" / "hooks" / "ai-council-bin" / "council-hooks")
#: The context hook's name in the installer's table since HK-3.2.
CONTEXT_HOOK = "council-hooks context"
#: The delivery hook's name there since HK-3.2.
DELIVERY_HOOK = "council-hooks deliver-to-agent"


def hook_command(name: str) -> list[str]:
    """The command for one hook by its name in the installer's table: the program for a hook on it,
    `bash <script>` of the package for the rest."""
    program, _, subcommand = name.partition(" ")
    if program == PROGRAM.name and subcommand:
        return [str(PROGRAM), "--agent", "claude-code", subcommand]
    return ["bash", str(HOOKS / name)]


@dataclass(frozen=True)
class RunSpec:
    plan: str
    task: str
    arm: str
    repeat: int

    @property
    def run_id(self) -> str:
        return f"{self.plan}-{self.task}-{self.arm}-{self.repeat:02d}"


def plan(name: str, task_names: list[str], arms: list[str], repeats: int) -> list[RunSpec]:
    """Every combination, in an order fixed by a hash of the run id: arms and tasks interleave over
    the hours a plan takes, so the time of day never lines up with an arm."""
    specs = [RunSpec(name, t, a, r) for t in task_names for a in arms for r in range(1, repeats + 1)]
    for spec in specs:
        if spec.task not in tasks.TASKS or spec.arm not in ARMS:
            raise ValueError(f"unknown task or arm in {spec.run_id}")
    return sorted(specs, key=lambda s: hashlib.sha256(s.run_id.encode()).hexdigest())


def pending(specs: list[RunSpec], runs_path: Path) -> list[RunSpec]:
    done = {r.run_id for r in records.read_runs(runs_path)}
    return [s for s in specs if s.run_id not in done]


#: Where runs WORK — outside this repository, because the client reads every CLAUDE.md from the working
#: directory up to the root, and this repository's (47 KB of Council instructions) would be a second
#: road for guidance in every arm. The records stay in `.benchmarks/delivery/`.
WORK_ROOT = Path.home() / ".local" / "share" / "ai-council" / "delivery-bench"


def workdir(work_root: Path, spec: RunSpec) -> Path:
    """Where the run works: `<work root>/runs/<run id>/<name>`, the name deciding whether hooks see a project."""
    return work_root / "runs" / spec.run_id / (CONTROL_DIR if spec.arm == "control" else tasks.PROJECT)


def command(claude: str) -> list[str]:
    """The prompt goes on stdin: `--allowedTools` takes several values and would swallow it."""
    return [claude, "-p", "--output-format", "stream-json", "--verbose", "--strict-mcp-config",
            "--mcp-config", '{"mcpServers": {}}', f"--allowedTools={ALLOWED_TOOLS}"]


def environment(spec: RunSpec, base: dict[str, str]) -> dict[str, str]:
    env = dict(base)
    env.pop("CLAUDE_PROJECT_DIR", None)
    env.update({"AI_COUNCIL_KB_GATE_ENABLED": "false", "AI_COUNCIL_RECALL_ENABLED": "false",
                "AI_COUNCIL_REANALYZE_ENABLED": "false"})
    return env


def _audit_module() -> ModuleType:
    spec = importlib.util.spec_from_file_location("delivery_audit_for_bench", AUDIT)
    if spec is None or spec.loader is None:
        raise ImportError(str(AUDIT))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def audit_run(session_id: str, roots: list[str] | None = None) -> dict[str, object]:
    """The delivery figures of one run's own transcript, read by the hooks' delivery instrument
    (`delivery_audit.py`)."""
    audit = _audit_module()
    corpus = audit.Corpus(roots or audit.default_roots(), "1970-01-01", "", [session_id], [])
    paths = [p for p in corpus.paths if os.path.basename(p) == f"{session_id}.jsonl"]
    if not paths:
        return {"error": f"no transcript named {session_id}.jsonl under {roots or audit.default_roots()}"}
    reader = audit.Reader(paths[0], audit.kb_tools(str(REPO)))
    reader.scan(corpus, frozenset())
    reader.carried()
    reader.before_work()
    c = reader.pop.c
    fates = reader.wide_fates(audit.PORTION_HOOK_TOOLS,
                              audit.hook_matcher(str(REPO), "PreToolUse", DELIVERY_HOOK))
    reissue = ("queue", "portion", "rulebook", "gate")
    channels = ("rulebook", "queue", "inline", "portion", "rotation")
    return {
        "requests": c["requests"], "input_tokens": c["input_tokens"],
        "refusals": sum(c[f"reissue.{k}.requests"] for k in reissue),
        "reissue_requests": c["reissue.queue.requests"] + c["reissue.portion.requests"],
        "reissue_input_tokens": c["reissue.queue.input_tokens"] + c["reissue.portion.input_tokens"],
        "reissue_output_tokens": c["reissue.queue.output_tokens"] + c["reissue.portion.output_tokens"],
        "renders_queued": c["queue.standins"], "renders_parked": c["portion.standins"],
        "portions_delivered": sum(len(w["delivered"]) for w in fates if w["treated"] == "portions"),
        "fates": sorted(w["fate"] for w in fates),
        "first_writes": c["before_work.first_writes"], "rules_before": c["before_work.rules_before"],
        # What the hooks put in front of the agent, and how much of its rules the window already held:
        # the duplication stage 5 found in arm B (ADR-178) shows here first.
        "delivered_chars": sum(c[f"{ch}.chars"] for ch in channels),
        "rule_repeat_chars": sum(c[f"{ch}.rule_chars_repeat"] for ch in channels),
    }


def _hook_files(hooks: Path) -> list[Path]:
    """The hook package as a run meets it: every file but the installation's configuration
    (`config.json`, which holds its address and token), caches and dot-files — the latter being
    the half-written `.name.new` of an atomic replace."""
    return sorted(
        p for p in hooks.rglob("*")
        if p.is_file() and p.name != "config.json"
        and not any(part == "__pycache__" or part.startswith(".") for part in p.relative_to(hooks).parts)
    )


def hooks_digest(hooks: Path = HOOKS) -> str:
    """The version of the hooks a run is delivered through. Derived from the whole package, not a list
    of the files that matter: a list is kept by memory, and the file nobody listed is the one that
    changes. A change to any hook therefore splits versions — the reader diffs the two archives
    (`archive_hooks`) to see what moved."""
    h = hashlib.sha256()
    for path in _hook_files(hooks):
        h.update(str(path.relative_to(hooks)).encode())
        h.update(b"\0")
        h.update(path.read_bytes())
        h.update(b"\0")
    return h.hexdigest()[:16]


def archive_hooks(root: Path, hooks: Path = HOOKS) -> str:
    """Keep this version of the hooks once, as `<root>/hooks/<version>.tar.gz`, and name it."""
    version = hooks_digest(hooks)
    kept = root / "hooks" / f"{version}.tar.gz"
    if not kept.exists():
        kept.parent.mkdir(parents=True, exist_ok=True)
        # A partial of this writer's own: parallel runs ask at once, and with one shared name the first
        # `replace` took the file from under the others (measured 2026-09-30, two of three threads
        # died). Whoever replaces last replaces the same bytes.
        partial = kept.with_name(f".{kept.name}.{os.getpid()}.{threading.get_ident()}.partial")
        try:
            with tarfile.open(partial, "w:gz") as tar:
                for path in _hook_files(hooks):
                    tar.add(path, arcname=str(path.relative_to(hooks)))
            partial.replace(kept)
        finally:
            partial.unlink(missing_ok=True)
    return version


def _kill(proc: subprocess.Popen[str]) -> None:
    """Stop a run that outlived its time: its whole process group — the CLI, its hooks and its tools —
    SIGTERM first, then SIGKILL. The subtree matters for the reason `ai_council_shared.subprocess_reap`
    exists; that helper is not importable here, because the harness has no dependencies."""
    with contextlib.suppress(ProcessLookupError):
        os.killpg(proc.pid, signal.SIGTERM)
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(proc.pid, signal.SIGKILL)
        proc.wait(timeout=10)


def run_one(spec: RunSpec, work_root: Path = WORK_ROOT, claude: str = "claude", timeout_s: float = 1200.0,
            base_env: dict[str, str] | None = None, hooks: str = "") -> tuple[records.AgentRun | None, str]:
    """One run, checked and audited; (None, why) when it ended on the account's limit. `hooks` names
    the version of the hooks it is delivered through (`archive_hooks`)."""
    task = tasks.TASKS[spec.task]
    work = workdir(work_root, spec)
    if work.parent.exists():
        shutil.rmtree(work.parent)
    fixture.materialize(work)
    started = datetime.now(timezone.utc)  # noqa: UP017 — the harness runs where the hooks run
    log = work.parent / "stream.jsonl"
    with log.open("w", encoding="utf-8") as out:
        proc = subprocess.Popen(  # noqa: S603 — the CLI this machine has, with our own arguments
            command(claude), cwd=work, stdin=subprocess.PIPE, stdout=out, stderr=subprocess.STDOUT,
            text=True, env=environment(spec, base_env if base_env is not None else dict(os.environ)),
            start_new_session=True,
        )
        assert proc.stdin is not None
        proc.stdin.write(task.prompt)
        proc.stdin.close()
        timed_out = False
        try:
            proc.wait(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            timed_out = True
            _kill(proc)
    duration = (datetime.now(timezone.utc) - started).total_seconds()  # noqa: UP017
    stream = parse_stream(log.read_text(encoding="utf-8", errors="replace").splitlines())
    if stream["limit"]:
        return None, str(stream["limit"])
    checks = tasks.run_check(task, work) if not timed_out else {}
    session = str(stream["session_id"])
    figures: dict[str, object]
    try:
        figures = audit_run(session) if session else {"error": "the stream named no session"}
    except Exception as exc:  # noqa: BLE001 — the run happened; its record must still be written
        figures = {"error": f"{type(exc).__name__}: {exc}"}
    # The run's own token totals, from the client's last event: every agent, by model and kind
    # (`cli_stream`). Rows before 2026-10-28 carry the main agent's `stream_usage` instead (`compare`).
    figures["stream_spend"] = stream["spend"]
    figures["num_turns"] = stream["num_turns"]
    figures["result"] = stream["result"]
    error = "" if session else "the run produced no session (see stream.jsonl)"
    return records.AgentRun(
        run_id=spec.run_id, plan=spec.plan, task=spec.task, arm=spec.arm, repeat=spec.repeat,
        executor=str(stream["model"]), client=str(stream["client"]), fixture=fixture.digest(),
        started_at=started.isoformat(timespec="seconds"), duration_s=round(duration, 1),
        exit_code=proc.returncode if proc.returncode is not None else -1, timed_out=timed_out,
        session_id=session, checks=checks, audit=figures, error=error, hooks=hooks,
    ), ""


def run_plan(specs: list[RunSpec], root: Path, claude: str = "claude", timeout_s: float = 1200.0,
             limit_wait_s: float = 900.0, max_waits: int = 16, work_root: Path = WORK_ROOT,
             hooks: Path = HOOKS) -> None:
    runs_path = root / "runs.ndjson"
    waits = 0
    for spec in pending(specs, runs_path):
        while True:
            before = archive_hooks(root, hooks)
            run, why = run_one(spec, work_root, claude, timeout_s, hooks=before)
            after = archive_hooks(root, hooks)
            if run is not None and after != before:
                # The hooks changed while the run went on: it was delivered through neither version whole.
                run = dataclasses.replace(run, hooks=f"{before}->{after}")
            if run is not None:
                records.append_run(runs_path, run)
                print(f"{spec.run_id}: {run.checks} in {run.duration_s:.0f}s", flush=True)
                break
            waits += 1
            if waits > max_waits:
                raise SystemExit(f"stopped: the account's limit held through {max_waits} waits ({why})")
            print(f"{spec.run_id}: account limit ({why[:120]}); waiting {limit_wait_s:.0f}s", flush=True)
            time.sleep(limit_wait_s)

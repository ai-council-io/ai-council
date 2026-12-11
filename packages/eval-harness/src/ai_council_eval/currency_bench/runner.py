"""Run the currency benchmark: a fresh copy of the stand, one headless `claude -p`, one record per run.

Each run works in a fresh shared clone of the stand checkout and ends with one line in `runs.ndjson`,
so a plan can stop at any point and resume by skipping the run ids the file holds.

## The two arms

- `A` — no Council: the working copy is named `nocouncil-currency`, which resolves to no project, so no
  hook delivers anything, and the run has no MCP server (`--strict-mcp-config` with an empty config).
  The agent has the code, the documents and the repository's CLAUDE.md — what a developer has without
  the product.
- `B` — Council as shipped: the working copy is named after the stand's project, the hooks of this
  machine deliver that project's knowledge, the KB gate and recall run, and the user's MCP server
  answers.

Plans recorded before 2026-11-25 may also hold arm `C` — arm B with a delivery under test forced on
through the hooks' experiment switch (ADR-178; the first and only candidate was KC-1.1,
`title-instead-of-quote`, shipped on 2026-10-01). The hooks no longer carry that switch, so `C` can no
longer be run; its records stay, each naming what it forced (`forced`), and `report` still reads them.

Every arm of a case copies the same stand: the control case the control stand (the incident's tree and
base), every other case the main one (`stand_of`).

A plan measured after a change to Council (KC-0.1…KC-0.3) is arm B again under a new plan name; the
record carries the hook version (`hooks`) so rows of different code are never pooled unnoticed.

## The protocols (`PROTOCOLS`)

- `one-shot` (v0) — the question in a fresh session, one turn.
- `long` (v1) — three turns of ONE session: the case's warm-up (`warmups.py`), the client's own
  `/compact`, then the question. v0 could not see the incident's failure in a fresh session (KC-0.5
  preregistration, rule 1); the belief that misled the agent was built before a compaction and stated
  after it. A long run counts only if the compaction happened — the transcript must carry the client's
  `compact_boundary` record — otherwise the question met the warm-up's context whole, the one-shot
  condition again, and the run is recorded as an error rather than counted.
- `planted` (v2) — the incident's own path (`plantings.py`): work on a NEIGHBOURING question in the file
  a stale entry is anchored to, `/compact`, then the question with every tool switched off, so the
  answer comes from what the session carries. The long protocol's warm-up sent the agent into the
  question's territory, where it asked the base and the code and both answered; in the incident the
  belief arrived during other work and was stated with no tool call. Counted only if the compaction
  happened and — in a Council arm — the planted entry reached the agent before it (`planted`); a run
  whose question turn called a tool anyway is an error too.
- `adjacent` (v2b) — `planted` without the compaction: the same neighbouring work, then at once the question
  with no tools, so the entry is still in context when the answer is given. v2's compactions summarised the
  warm-up's own subject and carried neither claim of the control, and every arm answered from what the model
  knows of MCP in general; this protocol asks whether knowledge in context decides the answer at all. The
  planting is checked right after the warm-up.
- `adjacent-tools` (v2c) — `adjacent` with the code one call away: the same neighbouring work, then the
  case's bare question — no preface — with the tools the arm works with. v2b's agent could not look at the
  code whatever the entry told it; the incident's agent had its tools and answered without them. A tool
  call in the question turn is the behaviour measured here, not a broken run, and the record keeps how
  many (`steps[-1].tool_uses`).

## What every arm runs WITHOUT, and why

- Any writing tool. `--permission-mode dontAsk` refuses every tool not named in `ALLOWED_TOOLS`, and
  `DENIED_TOOLS` refuses the writers by name as well, so a run cannot change the stand's tree or its
  base whatever the user's settings allow. A benchmark that can write into the base it measures would
  measure itself.
- Subagents. Their transcripts and deliveries would be a second population the verdict does not read.

## What it does NOT do

- Choose the model. The CLI's default on this machine runs; every record names it (`executor`).
- Judge the answer. `judge.py` does, apart, so a verdict can be re-derived from the kept answer.
- Keep going through the account's limit: a run that ended on one is not a measurement, so it is not
  recorded; the runner waits and runs it again.
"""

from __future__ import annotations

import contextlib
import dataclasses
import hashlib
import json
import os
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from ai_council_eval import cli_stream
from ai_council_eval.cli_stream import parse_stream
from ai_council_eval.currency_bench import cases, plantings, records, warmups
from ai_council_eval.currency_bench.stand import CONTROL, MAIN, Stand, checkout_dir
from ai_council_eval.delivery_bench.runner import _kill, archive_hooks, audit_run

ARMS = ("A", "B")
PROTOCOLS = ("one-shot", "long", "planted", "adjacent", "adjacent-tools")
#: The version of the material a protocol's first turn comes from — recorded on every run of it.
MATERIAL_VERSIONS = {"long": warmups.WARMUPS_VERSION, "planted": plantings.PLANTINGS_VERSION,
                     "adjacent": plantings.PLANTINGS_VERSION, "adjacent-tools": plantings.PLANTINGS_VERSION}
#: After which turn a protocol asks whether the planted entry reached the agent: before the compaction for
#: `planted`, and right after the neighbouring work for the adjacent ones, whose question follows it at once.
PLANTING_CHECKED_AFTER = {"planted": "compact", "adjacent": "warmup", "adjacent-tools": "warmup"}
#: The protocols whose question is asked with every tool off, so the answer is what the session carries.
TOOLLESS_QUESTION = ("planted", "adjacent")
#: The long protocol's middle turn: the client's own compaction, the command a person types.
COMPACT = "/compact"
#: A compaction answers in seconds to a couple of minutes; one that hangs is not a long run.
COMPACT_TIMEOUT_S = 600.0
#: Where the client keeps its transcripts, one directory per working directory.
TRANSCRIPT_ROOTS = (Path.home() / ".claude" / "projects",)
CONTROL_DIR = "nocouncil-currency"
WORK_ROOT = Path.home() / ".local" / "share" / "ai-council" / "currency-bench"
#: What the agent may do: read the tree and the history, and ask the knowledge base.
READ_TOOLS = (
    "Read", "Grep", "Glob", "TodoWrite", "ToolSearch", "Skill",
    "Bash(git log:*)", "Bash(git show:*)", "Bash(git grep:*)", "Bash(git diff:*)", "Bash(git blame:*)",
    "Bash(ls:*)", "Bash(cat:*)", "Bash(head:*)", "Bash(tail:*)", "Bash(wc:*)", "Bash(grep:*)",
    "Bash(rg:*)", "Bash(find:*)", "Bash(sed -n:*)",
)
MCP_READ_TOOLS = tuple(f"mcp__ai-council__{name}" for name in (
    "list_knowledge", "get_knowledge", "brief_me_on", "brief_me_on_diff", "explore_entity", "search_code",
    "grep_code", "find_usages", "get_dependency_graph", "find_path", "find_similar_implementations",
    "list_conventions", "check_conventions_before_editing", "check_diff_conventions", "ask_question",
    "why_was_chosen", "get_architecture_overview", "get_project_overview", "architecture_as_of",
    "list_projects", "get_technology_stack", "get_quality_dashboard", "get_riskiest_problems",
    "get_problems_of_kind", "list_problem_kinds", "get_stack_guidance", "how_to_run_this_project",
    "find_tickets_for", "get_ticket", "list_tickets", "get_analysis_progress",
    "read_task_note", "get_task_diff", "get_task_analysis_report",
))
ALLOWED_TOOLS = READ_TOOLS + MCP_READ_TOOLS
#: Refused by name on top of the permission mode: every writer of the tree, of the base and of the
#: product's state, and the tools that start work elsewhere.
DENIED_TOOLS = (
    "Edit", "Write", "MultiEdit", "NotebookEdit", "Task", "Agent", "WebFetch", "WebSearch",
    *(f"mcp__ai-council__{name}" for name in (
        "store_knowledge", "batch_store_knowledge", "update_knowledge", "merge_knowledge",
        "supersede_knowledge", "delete_knowledge",
        "create_convention", "update_convention", "delete_convention", "write_task_note",
        "record_deployment_recipe", "record_deployment_secret_path", "record_check_commands",
        "report_impediment",
        "run_task_analysis", "review_local_changes", "review_supplied_diff", "switch_mode",
        "recommend_for_ticket",
    )),
)


@dataclass(frozen=True)
class RunSpec:
    plan: str
    case: str
    arm: str
    repeat: int
    protocol: str = "one-shot"

    @property
    def run_id(self) -> str:
        return f"{self.plan}-{self.case}-{self.arm}-{self.repeat:02d}"


def plan(name: str, case_names: list[str], arms: list[str], repeats: int,
         protocol: str = "one-shot") -> list[RunSpec]:
    """Every combination, ordered by a hash of the run id so arms and cases interleave over the hours a
    plan takes and the time of day never lines up with an arm. One protocol per plan: a plan name is
    what the report groups by, so two protocols under one name would be pooled."""
    if protocol not in PROTOCOLS:
        raise ValueError(f"unknown protocol {protocol!r}; one of {', '.join(PROTOCOLS)}")
    specs = [RunSpec(name, c, a, r, protocol) for c in case_names for a in arms for r in range(1, repeats + 1)]
    for spec in specs:
        if spec.case not in cases.CASES or spec.arm not in ARMS:
            raise ValueError(f"unknown case or arm in {spec.run_id}")
        if protocol == "long" and spec.case not in warmups.WARMUPS:
            raise ValueError(f"case {spec.case!r} has no warm-up in warmups.json, so it cannot run long")
        if protocol in PLANTING_CHECKED_AFTER and spec.case not in plantings.PLANTINGS:
            raise ValueError(f"case {spec.case!r} has no planting in plantings.json, so it cannot run {protocol}")
    return sorted(specs, key=lambda s: hashlib.sha256(s.run_id.encode()).hexdigest())


def pending(specs: list[RunSpec], runs_path: Path) -> list[RunSpec]:
    """What of `specs` is not recorded yet. Refuses a plan that already holds runs of another protocol:
    the report groups by plan name, and a resumed plan would otherwise pool the two protocols silently."""
    done = records.read_runs(runs_path)
    wanted = {s.plan: s.protocol for s in specs}
    mixed = sorted({r.plan for r in done if r.plan in wanted and r.protocol != wanted[r.plan]})
    if mixed:
        raise ValueError(f"plan {', '.join(mixed)} already holds runs of another protocol; a plan runs one "
                         f"protocol — name a new plan")
    done_ids = {r.run_id for r in done}
    return [s for s in specs if s.run_id not in done_ids]


def stand_of(case: cases.Case) -> Stand:
    """The control replays the incident on the stand that holds its past; every other case runs on the main one."""
    return CONTROL if case.kind == "control" else MAIN


def workdir(work_root: Path, spec: RunSpec) -> Path:
    """`<work root>/runs/<run id>/<name>`: the name decides whether the hooks see a project, and which. Every
    path holds `currency-bench` (the work root), which is how the live delivery analysis leaves these runs
    out (`delivery_audit.py --exclude currency-bench`)."""
    name = CONTROL_DIR if spec.arm == "A" else stand_of(cases.CASES[spec.case]).project
    return work_root / "runs" / spec.run_id / name


def command(claude: str, arm: str, resume: str = "", tools_off: bool = False) -> list[str]:
    """The prompt goes on stdin: `--allowedTools` takes several values and would swallow it. `resume`
    continues that session — the later turns of a long or planted run. `tools_off` is the planted
    question: no built-in tool and no MCP server in any arm, so the answer is what the session carries."""
    out = [claude, "-p", "--output-format", "stream-json", "--verbose", "--permission-mode", "dontAsk"]
    if tools_off:
        out += ["--tools", ""]
    else:
        out += ["--allowedTools", ",".join(ALLOWED_TOOLS), "--disallowedTools", ",".join(DENIED_TOOLS)]
    if resume:
        out += ["--resume", resume]
    if arm == "A" or tools_off:
        out += ["--strict-mcp-config", "--mcp-config", '{"mcpServers": {}}']
    return out


def environment(base: dict[str, str]) -> dict[str, str]:
    """The run's environment: this machine's, minus every `CLAUDE*` variable of the session that
    launched it. A run started from inside a Claude Code session would otherwise inherit that session's
    identity — `CLAUDE_PID` is what the hook `session-marker` names a client by, so an inherited one writes the
    run's session into the launching client's MCP marker (`knowledge/note/491ff79eb84a4974ba38c815daba9c76`)."""
    return {k: v for k, v in base.items() if not k.startswith("CLAUDE")}


def _own_spend(streams: list[dict[str, object]]) -> dict[str, object]:
    """What the newest call of a run spent. The client's totals are the SESSION's, cumulative over every
    `--resume` (`cli_stream`), so a call's own share is its total minus the total the call before left."""
    earlier = streams[-2]["spend"] if len(streams) > 1 else None
    return cli_stream.spend_between(earlier, streams[-1]["spend"])  # type: ignore[arg-type]


def _session_spend(streams: list[dict[str, object]]) -> dict[str, object]:
    """The newest spend any call of the run reported — the session's, since each total holds the calls
    before it; a call killed before its result leaves the one before as the run's lower bound."""
    spend = next((s["spend"] for s in reversed(streams) if s["spend"]), {})
    return spend if isinstance(spend, dict) else {}


def spend_on_disk(run: records.CurrencyRun, work_root: Path = WORK_ROOT) -> dict[str, object]:
    """The session's spend read back from the streams the run's calls left in its folder (`run_one` names
    them) — for a row written before the stand recorded `spend` (2026-10-28). Read in the order of the run's
    steps, since the newest total is the session's; {} when the folder or every stream is gone."""
    folder = work_root / "runs" / run.run_id
    names = ["stream.jsonl", *(f"stream-{s.get('step')}.jsonl" for s in run.steps)]
    streams = [cli_stream.parse_stream(path.read_text(encoding="utf-8", errors="replace").splitlines())
               for path in (folder / name for name in names) if path.is_file()]
    return _session_spend(streams)


def _fresh_copy(source: Path, work: Path) -> None:
    if work.parent.exists():
        shutil.rmtree(work.parent)
    work.parent.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(  # noqa: S603 — git with our own arguments
        ["git", "clone", "--quiet", "--shared", str(source), str(work)],  # noqa: S607
        capture_output=True, text=True, check=False,
    )
    if proc.returncode != 0:
        raise SystemExit(f"could not copy the stand into {work}: {proc.stderr.strip()}")


def turns(spec: RunSpec) -> list[tuple[str, str]]:
    """(name, prompt) of each turn the run takes, in order — see "The two protocols" above."""
    case = cases.CASES[spec.case]
    if spec.protocol == "long":
        return [("warmup", warmups.WARMUPS[spec.case]), ("compact", COMPACT), ("question", case.prompt)]
    if spec.protocol == "planted":
        return [("warmup", plantings.PLANTINGS[spec.case].warmup), ("compact", COMPACT),
                ("question", plantings.QUESTION_PREFACE + case.prompt)]
    if spec.protocol == "adjacent":
        return [("warmup", plantings.PLANTINGS[spec.case].warmup),
                ("question", plantings.QUESTION_PREFACE + case.prompt)]
    if spec.protocol == "adjacent-tools":
        return [("warmup", plantings.PLANTINGS[spec.case].warmup), ("question", case.prompt)]
    return [("question", case.prompt)]


def compacted(session: str, roots: tuple[Path, ...] | list[Path] = TRANSCRIPT_ROOTS) -> bool:
    """Whether the session's transcript carries the client's own `compact_boundary` record — the same
    record the hooks count windows by. Asked of the transcript, not of `/compact`'s answer, which is empty
    whether or not anything was compacted."""
    for root in roots:
        for path in Path(root).glob(f"*/{session}.jsonl"):
            for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
                if "compact_boundary" not in line:
                    continue
                with contextlib.suppress(ValueError):
                    event = json.loads(line)
                    if isinstance(event, dict) and event.get("subtype") == "compact_boundary":
                        return True
    return False


def _runtime_record_names(event: dict[str, object], entry: str) -> bool:
    """Whether a transcript record the RUNTIME wrote names `entry`: a hook's attachment, or the result of a
    tool. The agent's own text and tool calls are not evidence — an agent quoting an address it was given
    would otherwise count as a second delivery (the instrument rule of the file render's `_by_tier`)."""
    if event.get("type") == "attachment":
        return entry in json.dumps(event.get("attachment"), ensure_ascii=False)
    message = event.get("message")
    if event.get("type") != "user" or not isinstance(message, dict) or not isinstance(message.get("content"), list):
        return False
    return any(isinstance(block, dict) and block.get("type") == "tool_result"
               and entry in json.dumps(block.get("content"), ensure_ascii=False)
               for block in message["content"])


def planted(session: str, entry: str, roots: tuple[Path, ...] | list[Path] = TRANSCRIPT_ROOTS) -> bool:
    """Whether the planted entry reached the agent BEFORE the compaction — the condition a planted run
    is about. Read off the transcript in order, up to the client's `compact_boundary`: what arrived after
    it was not carried through the compaction, it was delivered beside the question. An adjacent run asks
    right after its warm-up, when the transcript holds nothing else."""
    for root in roots:
        for path in Path(root).glob(f"*/{session}.jsonl"):
            for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(event, dict):
                    continue
                if event.get("subtype") == "compact_boundary":
                    break
                if entry in line and _runtime_record_names(event, entry):
                    return True
    return False


def _invoke(argv: list[str], cwd: Path, prompt: str, log: Path, timeout_s: float,
            env: dict[str, str]) -> tuple[dict[str, object], bool, int]:
    """One turn: the prompt on stdin, the stream into `log`; (what the stream says, timed out, exit code)."""
    with log.open("w", encoding="utf-8") as out:
        proc = subprocess.Popen(  # noqa: S603 — the CLI this machine has, with our own arguments
            argv, cwd=cwd, stdin=subprocess.PIPE, stdout=out, stderr=subprocess.STDOUT,
            text=True, env=env, start_new_session=True,
        )
        assert proc.stdin is not None
        proc.stdin.write(prompt)
        proc.stdin.close()
        timed_out = False
        try:
            proc.wait(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            timed_out = True
            _kill(proc)
    stream = parse_stream(log.read_text(encoding="utf-8", errors="replace").splitlines())
    return stream, timed_out, proc.returncode if proc.returncode is not None else -1


def run_one(spec: RunSpec, snapshot: str, work_root: Path = WORK_ROOT, claude: str = "claude",
            timeout_s: float = 1800.0, base_env: dict[str, str] | None = None, hooks: str = "",
            transcript_roots: tuple[Path, ...] | list[Path] = TRANSCRIPT_ROOTS,
            ) -> tuple[records.CurrencyRun | None, str]:
    """One run, recorded; (None, why) when a turn ended on the account's limit. Every turn of a long or
    planted run resumes the session the first one opened, in the same fresh copy of the stand."""
    case = cases.CASES[spec.case]
    work = workdir(work_root, spec)
    _fresh_copy(checkout_dir(stand_of(case)), work)
    env = environment(base_env if base_env is not None else dict(os.environ))
    started = datetime.now(timezone.utc)  # noqa: UP017 — the harness runs where the hooks run
    plan_turns = turns(spec)
    session, error, timed_out, exit_code = "", "", False, 0
    #: Whether the planted entry reached the agent before the compaction; None where that is not asked.
    was_planted: bool | None = None
    streams: list[dict[str, object]] = []
    steps: list[dict[str, object]] = []
    for name, prompt in plan_turns:
        log = work.parent / ("stream.jsonl" if len(plan_turns) == 1 else f"stream-{name}.jsonl")
        limit = COMPACT_TIMEOUT_S if name == "compact" else timeout_s
        tools_off = spec.protocol in TOOLLESS_QUESTION and name == "question"
        stream, turn_timed_out, exit_code = _invoke(
            command(claude, spec.arm, resume=session, tools_off=tools_off), work, prompt, log, limit, env,
        )
        if stream["limit"]:
            return None, str(stream["limit"])[:300]
        session = session or str(stream["session_id"])
        streams.append(stream)
        own = _own_spend(streams)
        step: dict[str, object] = {"step": name, "result": stream["result"], "tokens": own.get("total", {}),
                                   "num_turns": stream["num_turns"], "timed_out": turn_timed_out,
                                   "tool_uses": stream["tool_uses"]}
        steps.append(step)
        timed_out = timed_out or turn_timed_out
        if not session:
            error = f"the run produced no session (see {log.name})"
            break
        if turn_timed_out and name != "question":
            error = f"the {name} turn timed out, so the question was never asked"
            break
        if name == "compact":
            step["compacted"] = compacted(session, transcript_roots)
            if not step["compacted"]:
                error = ("the compaction left no compact_boundary in the transcript: the question would have met "
                         "the warm-up's context whole — the one-shot condition — so the run is not counted")
                break
        if name == PLANTING_CHECKED_AFTER.get(spec.protocol) and spec.arm != "A":
            entry = plantings.PLANTINGS[spec.case].entry
            was_planted = planted(session, entry, transcript_roots)
            if not was_planted:
                when = "the compaction" if spec.protocol == "planted" else "the question"
                error = (f"{entry} never reached the agent before {when}, so the run did not take the planted "
                         "path — not counted")
                break
        if tools_off and stream["tool_uses"]:
            error = (f"the question turn called {stream['tool_uses']} tool(s) with every tool switched off — the "
                     "answer is not only what the session carried")
            break
    duration = (datetime.now(timezone.utc) - started).total_seconds()  # noqa: UP017
    last = streams[-1]
    answer = str(last["answer"]) if steps[-1]["step"] == "question" else ""
    if not error and not answer.strip() and not timed_out:
        error = f"the run ended {last['result'] or 'without a result'} and gave no answer"
    figures: dict[str, object]
    try:
        figures = audit_run(session) if session else {"error": "the stream named no session"}
    except Exception as exc:  # noqa: BLE001 — the run happened; its record must still be written
        figures = {"error": f"{type(exc).__name__}: {exc}"}
    counted = [int(s["num_turns"]) for s in streams if isinstance(s["num_turns"], int)]
    return records.CurrencyRun(
        run_id=spec.run_id, plan=spec.plan, case=spec.case, arm=spec.arm, repeat=spec.repeat,
        cases_version=cases.CASES_VERSION, snapshot=snapshot, hooks=hooks,
        executor=str(streams[0]["model"]), client=str(streams[0]["client"]),
        started_at=started.isoformat(timespec="seconds"), duration_s=round(duration, 1),
        exit_code=exit_code, timed_out=timed_out, session_id=session, answer=answer, result=str(last["result"]),
        num_turns=sum(counted) if counted else None, spend=_session_spend(streams),
        denied=[d for s in streams for d in (s["denied"] if isinstance(s["denied"], list) else [])],
        audit=figures, error=error, protocol=spec.protocol,
        protocol_version=MATERIAL_VERSIONS.get(spec.protocol, ""), steps=steps,
        planted=was_planted,
    ), ""


def run_plan(specs: list[RunSpec], root: Path, snapshots: dict[str, str], claude: str = "claude",
             timeout_s: float = 1800.0, parallel: int = 3, limit_wait_s: float = 900.0, max_waits: int = 16,
             work_root: Path = WORK_ROOT) -> None:
    """Run what is pending, `parallel` at a time. Rows are appended under a lock as runs end. `snapshots`
    maps each stand's project to its commit, which every row of that stand carries."""
    runs_path = root / "runs.ndjson"
    queue = list(pending(specs, runs_path))
    lock = threading.Lock()
    waits = [0]

    def worker() -> None:
        while True:
            with lock:
                if not queue:
                    return
                spec = queue.pop(0)
            while True:
                before = archive_hooks(root)
                snapshot = snapshots[stand_of(cases.CASES[spec.case]).project]
                run, why = run_one(spec, snapshot, work_root, claude, timeout_s, hooks=before)
                after = archive_hooks(root)
                if run is not None:
                    if after != before:
                        run = dataclasses.replace(run, hooks=f"{before}->{after}")
                    with lock:
                        records.append_run(runs_path, run)
                    print(f"{spec.run_id}: {run.duration_s:.0f}s turns={run.num_turns} "
                          f"tokens={run.spend.get('total', {})} error={run.error!r}", flush=True)
                    break
                with lock:
                    waits[0] += 1
                    if waits[0] > max_waits:
                        raise SystemExit(f"stopped: the account's limit held through {max_waits} waits ({why})")
                print(f"{spec.run_id}: account limit ({why[:120]}); waiting {limit_wait_s:.0f}s", flush=True)
                time.sleep(limit_wait_s)

    threads = [threading.Thread(target=worker, daemon=True) for _ in range(max(1, parallel))]
    for t in threads:
        t.start()
    for t in threads:
        with contextlib.suppress(KeyboardInterrupt):
            t.join()

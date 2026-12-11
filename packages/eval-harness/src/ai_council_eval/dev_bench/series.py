"""The series runner of the keycloak measurement (plan `knowledge/decision/b25eac15b5624adaaa0afabaaffae2d9`).

A series is one line of development in one VM: task 1, then task 2 on its accepted result, then task 3. A starts
from the reference snapshot, B from its copy's snapshot (`b-<copy>`: Council's hooks and MCP on a bench copy with
a tree of its own). Each task:

1. `run` — the agent (`claude -p`, one model and effort for both variants) is given the task's ticket inside one
   wrapper (`tasks/wrapper.md` of the kit), as a service in the VM; the host follows it and takes the stream and
   the transcripts back.
2. `rework` (at most two) — the same agent, `--resume`, given a text from a file. `continue` — after a call the
   account's limit or the VM stopped, or whose subagents the client stopped before they reported, `--resume`
   with `continue`.
3. `accept` — what the agent left is committed in the VM, bundled (`make-reference-vm.sh accepted`), and in B
   moved into the copy and analysed by Council (`accepted.advance`). Only then may the next task start. What the
   agent keeps outside git — the client's memory (`~/.claude/projects/<tree>/`, `~/.claude/CLAUDE.md`) and the
   tree's `.claude/` — is saved beside the bundle (`agent-state.tgz`).

`extend` adds a task to a series already started; the series records that it was added later.

A series may continue another (`start --from SERIES/TASK`, `StartPoint`) — a repeat of the tasks after TASK, to
measure how far runs of one agent on one task spread. It starts where the other stood after it accepted TASK: that
task's bundle and the agent's state, kept beside the series in `start/` with their sha256, and in B a copy whose
tree holds that result and whose graph describes it. It runs the tasks that came after TASK there, in that order,
and puts every one of them in place from the snapshot (`position_every_task`), as every task of the measured series
was: a repeat finds what the measured task found, not the build output its predecessor left.

The agent's memory goes from task to task in BOTH variants: in A the client's own memory is all it carries
between tasks (in B, Council's base as well), and losing it would favour B. A series runs in one VM without a
break, and `series.json` says where the VM was left (`vm_left`). When anything restored the VM since — an
evaluation, a hand restore — the next task gets it back first: the series' snapshot, the tree at the result before
it, the agent's state from that task (`positioned` in its record). Build output (`~/.m2`, `target/`) is not brought
back: it is rebuilt, which costs time, and costs both variants alike. A task accepted before its state was saved
gives the next one only the client's project directory, from its transcripts.

The spend of a task is the client's own `modelUsage` off the LAST result of its session (`cli_stream`): every
agent, subagents included, and cumulative over `--resume` — never a sum of calls. Each call also carries its own
share (`spend_between`).

A call is on record, `pending`, from the moment the VM took it, and is completed when it ends. It lasts hours and
the host command following it may not; the VM goes on regardless. `follow` records such a call when it ends, and
nothing else moves the task meanwhile — the VM itself refuses to start a call over one still running or over a
stream already written.

Everything keycloak about it — the VM, the base, the tree, the snapshot, the tickets and the wrapper — is the
kit's data (`~/projects/keycloak-bench-vm/tasks/`), not this module's.

What it refuses: a task before the one before it is accepted; a second `run` of a task; a third rework; any step
but `follow` while a call is pending; acceptance after a call that stopped, or of a task that changed nothing; in
B, a task while the copy's tree is not at the
result before it, or while Council has not analysed that result; a series continuing another from a task not
accepted there, from a series of the other variant, or with tasks that did not come next there. What it does not
do: judge the result (hidden tests run after the series, `evaluate`), review it, or write the rework text.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any, Protocol

from ai_council_eval.cli_stream import parse_stream, spend_between
from ai_council_eval.dev_bench import own_tree
from ai_council_eval.dev_bench.own_tree import OwnTree
from ai_council_eval.dev_bench.project_copy import Polling

#: Owner decision 2026-10-28: one model and effort for both variants.
MODEL = "claude-opus-5-5"
EFFORT = "xhigh"
#: The task protocol: at most two reworks by the same agent.
MAX_REWORKS = 2
REWORK, CONTINUE = "rework", "continue"
CONTINUE_TEXT = "continue"
#: How often the host asks the VM whether a call has ended.
CALL_POLL_S = 30.0
#: The two archives the agent's state outside git comes back from: the one `accept` saves, and — for a task
#: accepted before that — the client's project directory in the transcripts of its last call.
AGENT_STATE, TRANSCRIPTS = "agent-state", "transcripts"
#: Where a series that continues another keeps the result it starts from.
START_DIR = "start"
TRANSCRIPTS_ONLY = ("only the client's project directory (memory/ and sessions) came back, from the transcripts: "
                    "~/.claude/CLAUDE.md and the tree's .claude/ were not saved when this task's predecessor was "
                    "accepted")

#: Called in B with the bundle and the commit; answers `accepted.AdvanceReport` as a dict with `known`.
Advance = Callable[[Path, str], Awaitable[dict[str, Any]]]


class SeriesRefusedError(Exception):
    """The step is not allowed in the series' present state; nothing was changed."""


class SeriesStoppedError(Exception):
    """A step ran and did not end as a step must; the record says what happened and how to go on."""


@dataclass(frozen=True)
class Material:
    """A file a task gives the agent beside the tree — the text of a standard the task implements, which an agent
    with no network cannot read anywhere else. It goes to an absolute path in the VM outside the working tree:
    inside it, it would become part of the agent's change."""

    source: Path
    vm_path: str

    def sha256(self) -> str:
        return hashlib.sha256(self.source.read_bytes()).hexdigest()

    def problems(self, tree: str) -> list[str]:
        """Why the kit cannot give this material, or none."""
        name = self.source.name
        if not self.source.is_file():
            return [f"no material {name}"]
        where = PurePosixPath(self.vm_path)
        if not where.is_absolute():
            return [f"material {name} has no absolute path in the VM ({self.vm_path})"]
        if where.is_relative_to(PurePosixPath(tree)):
            return [f"material {name} lands in the working tree {tree}"]
        return []


@dataclass(frozen=True)
class Kit:
    """The experiment's data: `tasks/kit.json`, `tasks/wrapper.md`, `tasks/<ticket>/{task.json,ticket.md}`.

    A task that is a list of issues names a wrapper of its own in `task.json` → `wrapper` (`wrapper-list.md`):
    the one wrapper puts a single `#<ticket>` under "Implement the GitHub issue below", which a list is not.
    A task may give the agent files beside the tree, `task.json` → `materials` (`{file in the task: path in the
    VM}`); every call of the task finds them there (`Material`).
    """

    root: Path
    vm: str
    base: str
    reference_snapshot: str
    tree: str

    @classmethod
    def load(cls, root: Path) -> Kit:
        data = json.loads((root / "tasks" / "kit.json").read_text(encoding="utf-8"))
        return cls(root, data["vm"], data["base"], data["reference_snapshot"], data["tree"])

    def lacking(self, tickets: list[str]) -> list[str]:
        """Each ticket the kit cannot give a prompt for, with what it lacks."""
        return [f"{ticket} ({', '.join(problems)})" for ticket in tickets if (problems := self._problems(ticket))]

    def _problems(self, ticket: str) -> list[str]:
        task = self.root / "tasks" / ticket
        if absent := [f"no {name}" for name in ("task.json", "ticket.md") if not (task / name).is_file()]:
            return absent
        problems = [] if (self.root / "tasks" / self._wrapper_of(ticket)).is_file() else [
            f"no {self._wrapper_of(ticket)}"]
        for material in self.materials(ticket):
            problems += material.problems(self.tree)
        return problems

    def materials(self, ticket: str) -> list[Material]:
        """The files the task gives the agent beside the tree, in the order `task.json` names them."""
        task = json.loads((self.root / "tasks" / ticket / "task.json").read_text(encoding="utf-8"))
        return [Material(self.root / "tasks" / ticket / name, str(vm_path))
                for name, vm_path in (task.get("materials") or {}).items()]

    def _wrapper_of(self, ticket: str) -> str:
        """The wrapper a task names — a list of issues has its own, `wrapper-list.md` — or the one, `wrapper.md`."""
        task = json.loads((self.root / "tasks" / ticket / "task.json").read_text(encoding="utf-8"))
        return str(task.get("wrapper") or "wrapper.md")

    def prompt(self, ticket: str) -> str:
        """The wrapper with the ticket in it; the body goes in last, so nothing in it is read as a marker."""
        task = json.loads((self.root / "tasks" / ticket / "task.json").read_text(encoding="utf-8"))
        body = (self.root / "tasks" / ticket / "ticket.md").read_text(encoding="utf-8").strip()
        wrapper = (self.root / "tasks" / self._wrapper_of(ticket)).read_text(encoding="utf-8")
        return wrapper.replace("{{ticket}}", ticket).replace("{{title}}", task["title"]).replace("{{body}}", body)


@dataclass(frozen=True)
class StartPoint:
    """The result a series continues instead of the base: the accepted `task` of the series in `series_dir`."""

    series_dir: Path
    task: str

    @classmethod
    def parse(cls, root: Path, value: str) -> StartPoint:
        """`SERIES/TASK`: a series under `root` and one of its tasks."""
        name, _, task = value.partition("/")
        if not name or not task or "/" in task:
            msg = f"a series continues SERIES/TASK, a series under {root} and one of its tasks; not {value!r}"
            raise SeriesRefusedError(msg)
        return cls(root / name, task)


@dataclass(frozen=True)
class SeriesSpec:
    series_id: str
    variant: str
    kit: Kit
    tasks: list[str]
    claude_bin: str
    max_call_s: int
    #: The owner's long-lived token (`claude setup-token`), or None when the owner logs in inside the VM.
    token_file: Path | None = None
    #: The accepted result of another series this one continues, or None: it starts from the base.
    start: StartPoint | None = None


def token_file_refusal(path: Path) -> str:
    """Why the token in `path` must not be handed to the VM, or ''. The token itself is never read out here."""
    if not path.is_file():
        return (f"{path} does not exist: make it with `claude setup-token` (procedure "
                "knowledge/note/27f77f13e45943ea8a953d8d30da12e3), or start with --login and log in inside the VM")
    if (mode := path.stat().st_mode & 0o777) & 0o077:
        return f"{path} is readable by others (mode {mode:o}); `chmod 600` it first"
    if not path.read_text(encoding="utf-8").strip():
        return f"{path} is empty"
    return ""


@dataclass(frozen=True)
class CopyAtStart:
    """B's bench copy as the series starts: its own tree and its fingerprint (`dev_bench digest`)."""

    project_id: str
    tree: OwnTree
    digest: dict[str, Any]


@dataclass(frozen=True)
class Prepared:
    """What the VM is, read after its snapshot was restored and checked."""

    manifest: dict[str, Any]
    claude_version: str
    b: dict[str, Any]
    check: str


@dataclass(frozen=True)
class AgentCall:
    series_id: str
    ticket: str
    n: int
    prompt: Path
    resume: str
    claude_bin: str
    model: str
    effort: str
    max_s: int
    tree: str

    @property
    def unit(self) -> str:
        return f"kc-bench-{self.ticket}-{self.n}"


@dataclass(frozen=True)
class CallEnd:
    """How the VM's service of a call ended: systemd's `Result` and the main process's status."""

    result: str
    status: int

    @property
    def ok(self) -> bool:
        return self.result == "success" and self.status == 0


@dataclass(frozen=True)
class Resume:
    """How a task's session goes on: a rework given a text, or `continue` after a stop."""

    kind: str
    text: Path | None = None


@dataclass
class Step:
    """The task a call belongs to: its series, its directory and its record."""

    series: dict[str, Any]
    task_dir: Path
    record: dict[str, Any]


class Machine(Protocol):
    #: The Council stand the VM's hooks and MCP reach: `{"images": {container: image}}` for each running
    #: `ai-council-*` container, or `{"unread": why}` — never a raise, since a call is not held for it.
    async def stand(self) -> dict[str, Any]: ...
    async def prepare(self, snapshot: str, council: bool) -> Prepared: ...
    async def load_bundle(self, bundle: Path) -> None: ...
    async def position(self, commit: str) -> None: ...
    async def save_agent_state(self, to: Path) -> None: ...
    async def restore_agent_state(self, archive: Path, kind: str) -> None: ...
    async def put_material(self, source: Path, vm_path: str) -> None: ...
    async def start_call(self, call: AgentCall) -> None: ...
    async def call_end(self, call: AgentCall) -> CallEnd | None: ...
    async def fetch_stream(self, call: AgentCall, to: Path) -> None: ...
    async def fetch_transcripts(self, to: Path) -> None: ...
    async def commit(self, message: str) -> str: ...
    async def bundle(self, to: Path) -> str: ...
    async def diff(self, older: str, newer: str) -> str: ...


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _write(path: Path, data: dict[str, Any]) -> None:
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def load_series(series_dir: Path) -> dict[str, Any]:
    path = series_dir / "series.json"
    if not path.is_file():
        msg = f"{series_dir} holds no series (no series.json); start it with `series start`"
        raise SeriesRefusedError(msg)
    return json.loads(path.read_text(encoding="utf-8"))


def _load_run(task_dir: Path) -> dict[str, Any] | None:
    path = task_dir / "run.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None


def _left(series_dir: Path, series: dict[str, Any], task: str | None, commit: str | None) -> None:
    """Where the VM is: the task whose work it holds, and the commit that work was accepted at (None until then)."""
    series["vm_left"] = {"task": task, "commit": commit, "at": _now()}
    _write(series_dir / "series.json", series)


def forget_vm(series_dir: Path) -> None:
    """The VM is about to be restored (an evaluation): it holds no task's work any more."""
    series = load_series(series_dir)
    series["vm_left"] = None
    _write(series_dir / "series.json", series)


def _vm_holds(series: dict[str, Any], ticket: str) -> None:
    """Refuse a step on a task whose working tree the VM no longer holds."""
    if (series.get("vm_left") or {}).get("task") != ticket:
        msg = (f"the VM was restored after {ticket} ran (an evaluation or a hand restore): its working tree is "
               "gone, and a rework or an acceptance needs it")
        raise SeriesRefusedError(msg)


def extend_series(series_dir: Path, ticket: str) -> dict[str, Any]:
    """Add a task to a series already started; the series records that it came later."""
    series = load_series(series_dir)
    if ticket in series["tasks"]:
        msg = f"{ticket} is already a task of the series {series['id']}"
        raise SeriesRefusedError(msg)
    kit = Kit.load(Path(series["kit"]))
    if lacking := kit.lacking([ticket]):
        msg = f"the kit {kit.root} holds no task for {', '.join(lacking)}"
        raise SeriesRefusedError(msg)
    _refuse_out_of_order(series, ticket)
    for task in series["tasks"]:
        if (record := _load_run(series_dir / task)) is not None:
            _not_in_flight(record)
    series["tasks"].append(ticket)
    series.setdefault("extended", []).append({"task": ticket, "at": _now()})
    _write(series_dir / "series.json", series)
    return series


def _refuse_out_of_order(series: dict[str, Any], ticket: str) -> None:
    """A series that continues another adds only the task that came next there."""
    if not (start := series.get("start")):
        return
    parent = load_series(Path(start["series_dir"]))
    after = parent["tasks"][parent["tasks"].index(start["task"]) + 1:]
    following = after[len(series["tasks"]):len(series["tasks"]) + 1]
    if [ticket] != following:
        msg = (f"the series {parent['id']} goes on with {', '.join(following) or 'nothing'} after "
               f"{series['tasks'][-1]}; a series continuing it adds that, not {ticket}")
        raise SeriesRefusedError(msg)


def copy_tree_of(series: dict[str, Any]) -> OwnTree | None:
    copy = series.get("copy")
    if not copy:
        return None
    return OwnTree(copy["tree"]["name"], copy["tree"]["token"], Path(copy["tree"]["path"]))


async def _copy_stands_at(tree: OwnTree, commit: str) -> None:
    """B only: Council's copy holds `commit` in its tree and has analysed it."""
    head, _ = await own_tree.clean_head(tree.path)
    if head != commit:
        msg = f"the copy's tree {tree.path} is at {head}, not at {commit}, the result the task builds on"
        raise SeriesRefusedError(msg)
    if (analysed := own_tree.analysed(tree)) != commit:
        msg = (f"Council has analysed {analysed}, not {commit}: the result before this task is not known to it; "
               "accept the task before this one again")
        raise SeriesRefusedError(msg)


def _snapshot(spec: SeriesSpec, copy: CopyAtStart | None) -> str:
    if spec.variant == "a":
        return spec.kit.reference_snapshot
    if spec.variant != "b":
        msg = f"variant {spec.variant!r} is neither a nor b"
        raise SeriesRefusedError(msg)
    if copy is None:
        msg = "variant b measures Council on a bench copy; name the copy (--copy) and Council's addresses"
        raise SeriesRefusedError(msg)
    return f"b-{copy.project_id[:8]}"


def _refuse_to_start(series_dir: Path, spec: SeriesSpec) -> None:
    if series_dir.exists():
        msg = f"the series {spec.series_id} is already started ({series_dir})"
        raise SeriesRefusedError(msg)
    if lacking := spec.kit.lacking(spec.tasks):
        msg = f"the kit {spec.kit.root} holds no task for {', '.join(lacking)}"
        raise SeriesRefusedError(msg)
    if spec.token_file is not None and (why := token_file_refusal(spec.token_file)):
        raise SeriesRefusedError(why)


def _start_record(spec: SeriesSpec) -> tuple[StartPoint, dict[str, Any]] | None:
    """The result a series continues, refused unless the other series accepted it, is of the same variant, and
    went on with the tasks this series runs, in that order."""
    if (start := spec.start) is None:
        return None
    parent = load_series(start.series_dir)
    record = _load_run(start.series_dir / start.task)
    if record is None or "accepted" not in record:
        msg = f"{start.task} is not accepted in the series {parent['id']}; a series continues an accepted result"
        raise SeriesRefusedError(msg)
    if parent["variant"] != spec.variant:
        msg = f"the series {parent['id']} is variant {parent['variant']}; a series of {spec.variant} cannot continue it"
        raise SeriesRefusedError(msg)
    after = parent["tasks"][parent["tasks"].index(start.task) + 1:]
    if not spec.tasks or spec.tasks != after[:len(spec.tasks)]:
        msg = (f"after {start.task} the series {parent['id']} goes on with {', '.join(after) or 'nothing'}; a series "
               f"continuing it runs those tasks in that order, not {', '.join(spec.tasks)}")
        raise SeriesRefusedError(msg)
    return start, {"series": parent["id"], "series_dir": str(start.series_dir), "task": start.task,
                   "commit": record["accepted"]["commit"]}


def _keep_start(series_dir: Path, start: StartPoint, record: dict[str, Any]) -> dict[str, Any]:
    """Keep the result a series continues beside it — the bundle and the agent's state — with their sha256: the
    other series' files may be moved or replaced, the start of this one may not."""
    kept = series_dir / START_DIR
    kept.mkdir()
    archive, kind = _agent_state_of(start.series_dir, start.task)
    for name, source in (("bundle", start.series_dir / start.task / "accepted.bundle"), ("agent_state", archive)):
        shutil.copy2(source, kept / source.name)
        record[name] = f"{START_DIR}/{source.name}"
        record[f"{name}_sha256"] = hashlib.sha256((kept / source.name).read_bytes()).hexdigest()
    return record | {"agent_state_kind": kind}


def _series_record(spec: SeriesSpec, snapshot: str, prepared: Prepared, copy: CopyAtStart | None) -> dict[str, Any]:
    return {
        "id": spec.series_id, "variant": spec.variant, "kit": str(spec.kit.root), "vm": spec.kit.vm,
        "base": spec.kit.base, "tree": spec.kit.tree, "snapshot": snapshot, "tasks": spec.tasks,
        "model": MODEL, "effort": EFFORT, "claude_bin": spec.claude_bin, "max_call_s": spec.max_call_s,
        "started_at": _now(), "manifest": prepared.manifest, "claude_version": prepared.claude_version,
        "check": prepared.check, "b": prepared.b,
        "auth": {"kind": "login"} if spec.token_file is None else {"kind": "token", "file": str(spec.token_file)},
        "copy": None if copy is None else {"project_id": copy.project_id, "digest": copy.digest,
                                           "tree": copy.tree.mark() | {"path": str(copy.tree.path)}},
        "vm_left": {"task": None, "commit": spec.kit.base, "at": _now()},
    }


async def start_series(machine: Machine, root: Path, spec: SeriesSpec, copy: CopyAtStart | None) -> Path:
    """Restore the variant's snapshot, check the VM, and record what the series starts from: the base, or the
    accepted result of another series it continues."""
    series_dir = root / spec.series_id
    _refuse_to_start(series_dir, spec)
    begun = _start_record(spec)
    snapshot = _snapshot(spec, copy)
    if copy is not None:
        await _copy_stands_at(copy.tree, begun[1]["commit"] if begun else spec.kit.base)
    prepared = await machine.prepare(snapshot, council=copy is not None)
    series_dir.mkdir(parents=True)
    record = _series_record(spec, snapshot, prepared, copy)
    if begun is not None:
        record |= {"start": _keep_start(series_dir, *begun), "position_every_task": True}
    _write(series_dir / "series.json", record)
    return series_dir


def _previous_accepted(series_dir: Path, series: dict[str, Any], ticket: str) -> str:
    """The commit a task builds on: the accepted result of the task before it, else the result the series continues,
    else the base."""
    if ticket not in series["tasks"]:
        msg = f"{ticket} is not a task of the series {series['id']} ({', '.join(series['tasks'])})"
        raise SeriesRefusedError(msg)
    previous = (series.get("start") or {}).get("commit") or series["base"]
    for earlier in series["tasks"][:series["tasks"].index(ticket)]:
        record = _load_run(series_dir / earlier)
        if record is None or "accepted" not in record:
            msg = f"{earlier} is not accepted: a task builds on the accepted result of the one before it"
            raise SeriesRefusedError(msg)
        previous = record["accepted"]["commit"]
    return previous


async def run_task(machine: Machine, series_dir: Path, ticket: str, polling: Polling) -> dict[str, Any]:
    """Give the agent the task's ticket in a new session, and follow the call to its end."""
    series = load_series(series_dir)
    previous = _previous_accepted(series_dir, series, ticket)
    task_dir = series_dir / ticket
    if (started := _load_run(task_dir)) is not None:
        _not_in_flight(started)
        msg = f"{ticket} is already started; go on with `series rework`, `series continue` or `series accept`"
        raise SeriesRefusedError(msg)
    if (tree := copy_tree_of(series)) is not None:
        await _copy_stands_at(tree, previous)
    positioned = await _put_back(machine, series_dir, series, previous)
    prompt = Kit.load(Path(series["kit"])).prompt(ticket)
    task_dir.mkdir(parents=True, exist_ok=True)
    (task_dir / "prompt-1.md").write_text(prompt, encoding="utf-8")
    record = {"series": series["id"], "variant": series["variant"], "ticket": ticket, "previous": previous,
              "prompt_sha256": hashlib.sha256(prompt.encode()).hexdigest(), "calls": []}
    if positioned is not None:
        record["positioned"] = positioned
    _left(series_dir, series, ticket, None)
    return await _call(machine, Step(series, task_dir, record), ("run", ""), polling)


def _agent_state_of(series_dir: Path, task: str) -> tuple[Path, str]:
    """The archive a task's agent state comes back from: the one `accept` saved, else its last transcripts."""
    if (saved := series_dir / task / "agent-state.tgz").is_file():
        return saved, AGENT_STATE
    record = _load_run(series_dir / task) or {"calls": [{"n": 1}]}
    return series_dir / task / f"transcripts-{record['calls'][-1]['n']}.tgz", TRANSCRIPTS


async def _put_back(machine: Machine, series_dir: Path, series: dict[str, Any],
                    previous: str) -> dict[str, Any] | None:
    """Give the task the VM the task before it left: when anything restored the VM since, and before every task of
    a series that continues another (`position_every_task`); None when the VM is left as it is."""
    if not series.get("position_every_task") and (series.get("vm_left") or {}).get("commit") == previous:
        return None
    await machine.prepare(series["snapshot"], council=bool(series.get("copy")))
    positioned: dict[str, Any] = {"snapshot": series["snapshot"], "commit": previous, "at": _now()}
    bundle, state = _builds_on(series_dir, series)
    if bundle is not None:
        await machine.load_bundle(bundle)
    await machine.position(previous)
    if state is not None:
        archive, kind, named = state
        await machine.restore_agent_state(archive, kind)
        positioned |= {"agent_state": named, "kind": kind}
        if kind == TRANSCRIPTS:
            positioned["note"] = TRANSCRIPTS_ONLY
    return positioned


def _builds_on(series_dir: Path, series: dict[str, Any]) -> tuple[Path | None, tuple[Path, str, str] | None]:
    """The bundle a task's VM is loaded from and the agent's state it gets back, named as the record names it: the
    last task this series accepted, else the result it continues (`start`), else none — the snapshot is the base."""
    done = [t for t in series["tasks"] if "accepted" in (_load_run(series_dir / t) or {})]
    if done:
        archive, kind = _agent_state_of(series_dir, done[-1])
        return series_dir / done[-1] / "accepted.bundle", (archive, kind, f"{done[-1]}/{archive.name}")
    if start := series.get("start"):
        return series_dir / start["bundle"], (series_dir / start["agent_state"], start["agent_state_kind"],
                                              start["agent_state"])
    return None, None


def _resume_text(record: dict[str, Any], how: Resume) -> str:
    """What a resumed call is given, refused when the task is not in a state for it."""
    stop = _stop_of(record["calls"][-1])
    if how.kind == CONTINUE:
        if not stop:
            msg = f"call {len(record['calls'])} of {record['ticket']} ended normally; there is nothing to continue"
            raise SeriesRefusedError(msg)
        return CONTINUE_TEXT
    if stop:
        msg = f"call {len(record['calls'])} of {record['ticket']} stopped ({stop}); `series continue` first"
        raise SeriesRefusedError(msg)
    if sum(c["kind"] == REWORK for c in record["calls"]) >= MAX_REWORKS:
        msg = f"{record['ticket']} has had its two reworks; the protocol allows no third"
        raise SeriesRefusedError(msg)
    if how.text is None:
        msg = "a rework is given the findings as text; name the file (--text)"
        raise SeriesRefusedError(msg)
    return how.text.read_text(encoding="utf-8")


async def resume_task(machine: Machine, series_dir: Path, ticket: str, how: Resume,
                      polling: Polling) -> dict[str, Any]:
    """The same agent again (`--resume` of the task's session): a rework, or going on after a stop."""
    series = load_series(series_dir)
    task_dir = series_dir / ticket
    record = _load_run(task_dir)
    if record is None or not record["calls"]:
        msg = f"{ticket} is not started; `series run` first"
        raise SeriesRefusedError(msg)
    if "accepted" in record:
        msg = f"{ticket} is accepted; its session is closed"
        raise SeriesRefusedError(msg)
    _not_in_flight(record)
    _vm_holds(series, ticket)
    session = next((c["session_id"] for c in reversed(record["calls"]) if c["session_id"]), "")
    if not session:
        msg = f"no call of {ticket} named its session; there is nothing to resume"
        raise SeriesRefusedError(msg)
    n = len(record["calls"]) + 1
    (task_dir / f"prompt-{n}.md").write_text(_resume_text(record, how), encoding="utf-8")
    return await _call(machine, Step(series, task_dir, record), (how.kind, session), polling)


def _follow_hint(call: AgentCall) -> str:
    return f"`python -m ai_council_eval.dev_bench series follow --id {call.series_id} --task {call.ticket}`"


def _not_in_flight(record: dict[str, Any]) -> None:
    """Refuse to move a task whose last call the VM took and nobody has recorded the end of."""
    if record["calls"] and (last := record["calls"][-1]).get("pending"):
        msg = (f"call {last['n']} of {record['ticket']} is in the VM and not on record yet; "
               f"`series follow --task {record['ticket']}` waits for it and records it")
        raise SeriesRefusedError(msg)


async def follow_task(machine: Machine, series_dir: Path, ticket: str, polling: Polling) -> dict[str, Any]:
    """Record a call the VM went on with after the host command following it was gone; it starts nothing."""
    series = load_series(series_dir)
    task_dir = series_dir / ticket
    record = _load_run(task_dir)
    if record is None or not record["calls"] or not record["calls"][-1].get("pending"):
        msg = f"no call of {ticket} is in the VM waiting to be recorded; there is nothing to follow"
        raise SeriesRefusedError(msg)
    step = Step(series, task_dir, record)
    pending = record["calls"][-1]
    return await _finish(machine, step, _agent_call(step, pending["n"], pending["resume"]), polling)


async def _wait(machine: Machine, call: AgentCall, polling: Polling) -> CallEnd:
    waited = 0.0
    while (end := await machine.call_end(call)) is None:
        if waited >= polling.wait_s:
            msg = (f"{call.unit} is still running after {polling.wait_s:.0f} s; the VM goes on with it and the "
                   f"record holds it as pending — {_follow_hint(call)} records it when it ends")
            raise SeriesStoppedError(msg)
        await polling.sleep(polling.poll_s)
        waited += polling.poll_s
    return end


def _sessions(lines: list[str]) -> list[str]:
    """The sessions the stream's `init` events open, in order. One call is one session: a second one means the
    VM restarted the call's service and a new agent began on what the first left (2026-10-30, series B:
    unattended-upgrades restarted it 27 minutes in)."""
    out: list[str] = []
    for line in lines:
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict) and event.get("type") == "system" and event.get("subtype") == "init":
            session = str(event.get("session_id") or "")
            if session and session not in out:
                out.append(session)
    return out


def _stop(reading: dict[str, Any], end: CallEnd, sessions: list[str]) -> str:
    """Why a call did not end as one must, or ''."""
    if len(sessions) > 1:
        return f"the call was restarted in the VM: {len(sessions)} sessions in one stream ({', '.join(sessions)})"
    if reading["limit"]:
        return f"the account's limit: {reading['limit']}"
    if not end.ok:
        return f"the VM ended the call: {end.result} (status {end.status})"
    if reading["is_error"] is not False:
        return f"the client ended the call with an error ({reading['result'] or 'no result event'})"
    return _subagents_stopped(reading["subagents"])


def _subagents_stopped(subagents: object) -> str:
    """The client's own count of the agent's subagents IT stopped (`subagent_stats.killed.system`) — not the agent
    (`parent`), not a person (`user`). `claude -p` stops background tasks a while after the agent's last turn
    (2026-11-03, series A, task 5: «Background tasks still running 10m after the last turn …; stopping them»), so
    work the agent had started for itself was cut by the client: a stop, and the task goes on by `continue`."""
    killed = subagents.get("killed") if isinstance(subagents, dict) else None
    n = killed.get("system") if isinstance(killed, dict) else None
    if isinstance(n, int) and not isinstance(n, bool) and n > 0:
        return f"the client stopped {n} of the agent's subagents before they reported (its call-N.err says why)"
    return ""


def _stop_of(call: dict[str, Any]) -> str:
    """Why a recorded call did not end as one must, or '' — read off what the record holds, so a call recorded
    before a rule was learnt is judged by that rule too."""
    return str(call.get("stop") or "") or _subagents_stopped(call.get("subagents"))


def _entry(kind: str, stream: Path, end: CallEnd, earlier: dict[str, Any] | None) -> dict[str, Any]:
    lines = stream.read_text(encoding="utf-8").splitlines()
    reading, sessions = parse_stream(lines), _sessions(lines)
    spend = reading["spend"] if isinstance(reading["spend"], dict) else {}
    keep = ("session_id", "model", "client", "result", "is_error", "num_turns", "tool_uses", "results",
            "denied", "subagents", "limit", "spend", "spend_unread")
    return {"kind": kind, **{k: reading.get(k) for k in keep}, "sessions": sessions,
            "own_spend": spend_between(earlier, spend), "unit": asdict(end), "stop": _stop(reading, end, sessions)}


def _stand_through(at_start: dict[str, Any], at_end: dict[str, Any]) -> dict[str, Any]:
    """The Council a call of B reached at its start and at its end, and the containers whose image changed between —
    None when either reading failed: unknown, not unmoved."""
    before, after = at_start.get("images"), at_end.get("images")
    moved = None if before is None or after is None else sorted(
        name for name in set(before) | set(after) if before.get(name) != after.get(name))
    return {"at_start": at_start, "at_end": at_end, "moved": moved}


def _agent_call(step: Step, n: int, resume: str) -> AgentCall:
    series = step.series
    return AgentCall(series["id"], step.record["ticket"], n, step.task_dir / f"prompt-{n}.md", resume,
                     series["claude_bin"], series["model"], series["effort"], series["max_call_s"], series["tree"])


async def _call(machine: Machine, step: Step, plan: tuple[str, str], polling: Polling) -> dict[str, Any]:
    """One call of the agent, start to record; a call that stopped stops the series after it is recorded."""
    kind, resume = plan
    call = _agent_call(step, len(step.record["calls"]) + 1, resume)
    await _put_materials(machine, step)
    stand = {"stand": {"at_start": await machine.stand()}} if step.series.get("copy") else {}
    started, load = _now(), os.getloadavg()[0]
    await machine.start_call(call)
    # On record the moment the VM took it: a call outlives the host command following it (hours, against a
    # session or a host that may not last), and a task whose call is pending can be followed, never started again.
    step.record["calls"].append({"kind": kind, "n": call.n, "resume": resume, "started": started, "load": [load],
                                 "pending": True} | stand)
    _write(step.task_dir / "run.json", step.record)
    return await _finish(machine, step, call, polling)


async def _put_materials(machine: Machine, step: Step) -> None:
    """The task's materials beside the tree before each of its calls — a restored VM has lost them — and the same
    files every time: the first call records their sha256, and a later call refuses files that changed since."""
    materials = Kit.load(Path(step.series["kit"])).materials(step.record["ticket"])
    shas = {material.vm_path: material.sha256() for material in materials}
    if (recorded := step.record.get("materials")) is not None and recorded != shas:
        msg = (f"the materials of {step.record['ticket']} changed since its first call ({recorded} → {shas}); "
               "every call of a task reads the same")
        raise SeriesRefusedError(msg)
    for material in materials:
        await machine.put_material(material.source, material.vm_path)
    if materials:
        step.record["materials"] = shas


async def _finish(machine: Machine, step: Step, call: AgentCall, polling: Polling) -> dict[str, Any]:
    """Wait for the pending call to end in the VM, take its stream and transcripts back, and record it."""
    task_dir, record = step.task_dir, step.record
    pending = record["calls"][-1]
    end = await _wait(machine, call, polling)
    await machine.fetch_stream(call, task_dir / f"call-{call.n}.ndjson")
    await machine.fetch_transcripts(task_dir / f"transcripts-{call.n}.tgz")
    earlier = record["calls"][-2]["spend"] if len(record["calls"]) > 1 else None
    entry = _entry(pending["kind"], task_dir / f"call-{call.n}.ndjson", end, earlier) | {
        "n": call.n, "started": pending["started"], "ended": _now(), "load": [*pending["load"], os.getloadavg()[0]]}
    if "stand" in pending:
        entry["stand"] = _stand_through(pending["stand"]["at_start"], await machine.stand())
    record["calls"][-1] = entry
    record["spend"] = entry["spend"]
    _write(task_dir / "run.json", record)
    if entry["stop"]:
        msg = (f"{record['ticket']} call {call.n} stopped: {entry['stop']}. Go on with `python -m ai_council_eval."
               f"dev_bench series continue --id {call.series_id} --task {record['ticket']}`")
        raise SeriesStoppedError(msg)
    return record


def changed_files(patch: str) -> list[str]:
    """The paths a `git diff` names, each once."""
    return sorted({line.split(" b/", 1)[1] for line in patch.splitlines() if line.startswith("diff --git a/")})


def _acceptable(series_dir: Path, ticket: str) -> dict[str, Any]:
    record = _load_run(series_dir / ticket)
    if record is None or not record["calls"]:
        msg = f"{ticket} is not started; there is nothing to accept"
        raise SeriesRefusedError(msg)
    if "accepted" in record:
        msg = f"{ticket} is already accepted at {record['accepted']['commit']}"
        raise SeriesRefusedError(msg)
    _not_in_flight(record)
    if stop := _stop_of(record["calls"][-1]):
        msg = f"the last call of {ticket} stopped ({stop}); `series continue` first"
        raise SeriesRefusedError(msg)
    return record


async def _move_council(record: dict[str, Any], task_dir: Path, head: str, advance: Advance) -> None:
    report = await advance(task_dir / "accepted.bundle", head)
    record["advance"] = report
    _write(task_dir / "run.json", record)
    if not report.get("known"):
        said = " ".join(str(part) for part in (report.get("status") or "no analysis", report.get("error")) if part)
        msg = f"Council did not take {head}: {said}; accept again — the commit stays, the analysis is asked again"
        raise SeriesStoppedError(msg)


async def accept_task(machine: Machine, series_dir: Path, ticket: str, advance: Advance | None) -> dict[str, Any]:
    """Commit what the agent left, bundle it, and in B have Council analyse it; then the next task may start."""
    series = load_series(series_dir)
    record = _acceptable(series_dir, ticket)
    _vm_holds(series, ticket)
    if series.get("copy") and advance is None:
        msg = "variant b accepts a result into Council's copy; name Council's addresses"
        raise SeriesRefusedError(msg)
    task_dir = series_dir / ticket
    head = await machine.commit(f"Task {ticket}: the accepted result of series {series['id']} ({series['variant']})")
    if head == record["previous"]:
        msg = f"{ticket} changed nothing: the tree is still at {head}; nothing to accept"
        raise SeriesRefusedError(msg)
    if (bundled := await machine.bundle(task_dir / "accepted.bundle")) != head:
        msg = f"the bundle ends at {bundled}, not at {head}"
        raise SeriesStoppedError(msg)
    patch = await machine.diff(record["previous"], head)
    (task_dir / "diff.patch").write_text(patch, encoding="utf-8")
    await machine.save_agent_state(task_dir / "agent-state.tgz")
    if advance is not None:
        await _move_council(record, task_dir, head, advance)
    record["accepted"] = {"previous": record["previous"], "commit": head, "files": changed_files(patch), "at": _now()}
    _write(task_dir / "run.json", record)
    _left(series_dir, series, ticket, head)
    return record
